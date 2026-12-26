import { ROSTER_PRINCIPAL_KQL, USER_ID, type RosterClient } from './roster.ts';
import type { Page, PageEvent, Urgency } from './types.ts';

const SCHEMAS = {
  OnCallPages: 'PageId: long, Title: string, TeamId: string, Service: string, Urgency: string, MonitorId: long, TriggeredAt: datetime, Description: string, CreatedBy: string, AlertStatus: string, PolicyId: string, RequestId: string',
  OnCallPageEvents: 'PageId: long, Timestamp: datetime, Kind: string, Actor: string, Users: dynamic, Step: int, Detail: string, TeamId: string, Until: datetime, IncidentId: string, Revision: long, RequestId: string',
};
export const PAGE_TABLES_KQL = Object.entries(SCHEMAS).map(([name, columns]) => `.create-merge table ${name} (${columns})`).join('\n');
const LIMIT = 10_000;
const TEAM = /^[a-z][a-z0-9-]{0,62}$/;
const REQUEST = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const INCIDENT = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;
export const SNOOZE_MINUTES = [15, 30, 60, 120];
export type PageTable = keyof typeof SCHEMAS;
type Row = Record<string, unknown>;
type StoredPage = Page & { requests: string[] };
type Action =
  | { kind: 'acknowledged' | 'resolved' }
  | { kind: 'commented'; text: string }
  | { kind: 'incident_declared'; incidentId: string; text: string }
  | { kind: 'snoozed'; minutes: number }
  | { kind: 'reassigned'; text: string; target: 'team' | 'user'; id: string };

export type PageWrite =
  | { kind: 'triggered'; title: string; text: string; teamId: string; urgency: Urgency; service?: string }
  | ({ page: Page } & Action);

function checkId(id: number) {
  if (!Number.isSafeInteger(id) || id <= 0) throw new Error('Invalid page number.');
  return id;
}

export async function checkPageWriteAccess(command: RosterClient['command'], table: PageTable) {
  if (!Object.hasOwn(SCHEMAS, table)) throw new Error('Unknown page table.');
  const roles = await command(`.show table ${table} principal roles
| project Role=replace_string(Role, current_database(), '<current>')
| take 32`);
  const allowed = new Set([
    'admin', 'ingestor', 'alldatabasesadmin', 'all databases admin',
    ...['table', `table ${table.toLowerCase()}`, 'database', 'database <current>']
      .flatMap((prefix) => [`${prefix} admin`, `${prefix} ingestor`]),
  ]);
  if (!roles.some(({ Role }) => typeof Role === 'string' && allowed.has(Role.toLowerCase()))) {
    throw new Error(`Read only. Ask the database owner for Table Ingestor on ${table} to save changes.`);
  }
}

// Creation is one atomic page append, not two writes that could leave a partial timeline.
export function pagesQuery(id?: number) {
  return `let pages = materialize(OnCallPages
    | where TriggeredAt between (ago(30d) .. now())${id === undefined ? '' : ` and PageId == ${checkId(id)}`});
union
    (OnCallPages | getschema | project SchemaTable='OnCallPages', ColumnName, ColumnType, ColumnOrdinal),
    (OnCallPageEvents | getschema | project SchemaTable='OnCallPageEvents', ColumnName, ColumnType, ColumnOrdinal),
    (pages | project PageId, Title, TeamId, Service, Urgency, MonitorId, Timestamp=TriggeredAt, Detail=Description,
        Actor=CreatedBy, AlertStatus, PolicyId, RequestId, Kind='triggered', Revision=long(0)),
    (OnCallPageEvents | where Timestamp between (ago(30d) .. now()) and PageId in (pages | project PageId)
        | project PageId, Timestamp, Kind, Actor, Users, Detail, TeamId, Until, IncidentId, Revision, RequestId)
| take ${LIMIT + 1}`;
}

function invalid(): never {
  throw new Error('OnCallPages or OnCallPageEvents contains an invalid or conflicting record. Check the page history before saving.');
}

function timestamp(value: unknown) {
  if (typeof value !== 'string' || !Number.isFinite(Date.parse(value))) invalid();
  return Date.parse(value);
}

function text(value: unknown, max: number, required = false): value is string {
  return typeof value === 'string' && value.length <= max && !value.includes('\0') && (!required || !!value.trim());
}

function newPage(row: Row, event: PageEvent): StoredPage {
  const { PageId, Title, TeamId, Service, Urgency, MonitorId, AlertStatus, PolicyId } = row;
  if (typeof PageId !== 'number' || !text(Title, 200, true) || !text(TeamId, 63) || !TEAM.test(TeamId)
    || !text(Service, 128) || !text(PolicyId, 128) || (Urgency !== 'high' && Urgency !== 'low')
    || (MonitorId !== null && (typeof MonitorId !== 'number' || !Number.isSafeInteger(MonitorId) || MonitorId < 0))
    || (AlertStatus !== '' && AlertStatus !== 'warn' && AlertStatus !== 'alert' && AlertStatus !== 'no_data')
    || (MonitorId === null) !== (AlertStatus === '') || (MonitorId === null && !USER_ID.test(event.actorId ?? ''))) invalid();
  return {
    id: checkId(PageId), source: MonitorId === null ? 'manual' : 'monitor', title: Title, description: event.text,
    teamId: TeamId, urgency: Urgency, service: Service || null, monitorId: MonitorId, alertStatus: AlertStatus || null,
    policyId: PolicyId || null, triggeredAt: event.at, status: 'triggered', acknowledgedAt: null, acknowledgedBy: null,
    resolvedAt: null, resolvedBy: null, resolution: null, responderIds: [], snoozedUntil: null, incidentId: null,
    value: null, currentStep: null, nextEscalationAt: null, heldUntil: null, ruleId: null, events: [], requests: [],
  };
}

function allowed(page: Page, kind: Action['kind']) {
  if (kind === 'commented') return true;
  if (kind === 'incident_declared') return !page.incidentId;
  if (kind === 'acknowledged' || kind === 'snoozed') return page.status === 'triggered';
  return page.status !== 'resolved';
}

function applyEvent(page: StoredPage, row: Row, at: number, actorId: string, detail: string): PageEvent {
  const kind = row.Kind;
  if (kind !== 'acknowledged' && kind !== 'resolved' && kind !== 'snoozed' && kind !== 'reassigned'
    && kind !== 'commented' && kind !== 'incident_declared') invalid();
  if (!USER_ID.test(actorId) || !allowed(page, kind) || at < page.events[page.events.length - 1].at) invalid();
  const event: PageEvent = { at, actorId, kind, text: detail };
  switch (kind) {
    case 'acknowledged':
      page.status = 'acknowledged';
      page.acknowledgedAt = at;
      page.acknowledgedBy = actorId;
      page.snoozedUntil = null;
      break;
    case 'resolved':
      page.status = 'resolved';
      page.resolvedAt = at;
      page.resolvedBy = actorId;
      page.resolution = 'manual';
      page.snoozedUntil = null;
      event.reason = 'user';
      break;
    case 'reassigned': {
      const { TeamId, Users } = row;
      if (!Array.isArray(Users) || typeof TeamId !== 'string') invalid();
      if (TeamId) {
        if (!TEAM.test(TeamId) || Users.length || TeamId === page.teamId) invalid();
        page.teamId = event.teamId = TeamId;
        page.responderIds = [];
      } else {
        if (Users.length !== 1 || typeof Users[0] !== 'string' || !USER_ID.test(Users[0]) || page.responderIds.includes(Users[0])) invalid();
        page.responderIds = event.userIds = [Users[0]];
      }
      page.status = 'triggered';
      page.acknowledgedAt = page.acknowledgedBy = page.snoozedUntil = null;
      break;
    }
    case 'snoozed':
      event.until = timestamp(row.Until);
      if (event.until <= at) invalid();
      page.snoozedUntil = event.until;
      break;
    case 'incident_declared':
      if (typeof row.IncidentId !== 'string' || !INCIDENT.test(row.IncidentId)) invalid();
      page.incidentId = row.IncidentId;
      break;
    case 'commented':
      if (!detail.trim()) invalid();
  }
  return event;
}

export function parsePages(rows: Row[]): StoredPage[] {
  if (rows.length > LIMIT) throw new Error('The 30-day page history exceeds the read limit. No partial counts are shown.');
  // .append matches columns by position, not by name. Check even when both tables are empty.
  for (const [name, schema] of Object.entries(SCHEMAS)) {
    const actual = rows.filter((row) => row.SchemaTable === name)
      .sort((a, b) => Number(a.ColumnOrdinal) - Number(b.ColumnOrdinal))
      .map((row) => `${row.ColumnName}: ${row.ColumnType}`).join(', ');
    if (schema !== actual) throw new Error(`${name} does not match fabric/oncall.kql. Check column order and types.`);
  }
  const pages = new Map<number, StoredPage>();
  const records = rows.filter((row) => !row.SchemaTable).sort((a, b) => Number(a.Revision) - Number(b.Revision));
  for (const row of records) {
    const { PageId, Revision, Kind, Actor, Detail, RequestId } = row;
    if (typeof PageId !== 'number' || !text(Actor, 128, true) || !text(Detail, 4000)
      || typeof RequestId !== 'string' || !REQUEST.test(RequestId)) invalid();
    const at = timestamp(row.Timestamp);
    let page = pages.get(PageId);
    if (Revision !== (page?.events.length ?? 0) || page?.requests.includes(RequestId)) invalid();
    if (!page) {
      if (Kind !== 'triggered') invalid();
      const event: PageEvent = { kind: Kind, at, actorId: Actor, text: Detail };
      page = newPage(row, event);
      event.teamId = page.teamId;
      page.events.push(event);
      pages.set(PageId, page);
    } else {
      page.events.push(applyEvent(page, row, at, Actor, Detail));
    }
    page.requests.push(RequestId);
  }
  return [...pages.values()].sort((a, b) => b.triggeredAt - a.triggeredAt || b.id - a.id);
}

export async function loadPages(client: RosterClient, id?: number) {
  let rows: Row[];
  try {
    rows = await client.query(pagesQuery(id));
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Eventhouse did not return a result.';
    throw new Error(`Cannot read OnCallPages and OnCallPageEvents. Check fabric/oncall.kql and database read access. ${message}`);
  }
  return { initialized: true, records: parsePages(rows) };
}

function appendCommand(change: PageWrite, actor: string, id: number, revision: number, requestId: string) {
  const create = change.kind === 'triggered';
  const team = create ? change.teamId : change.kind === 'reassigned' && change.target === 'team' ? change.id : '';
  const user = change.kind === 'reassigned' && change.target === 'user' ? change.id : '';
  const detail = 'text' in change ? change.text : '';
  const incident = change.kind === 'incident_declared' ? change.incidentId : '';
  if ((create || change.kind === 'reassigned') && !(team ? TEAM.test(team) : USER_ID.test(user))) throw new Error('Choose a saved team or roster member.');
  if (change.kind === 'reassigned' && (team === change.page.teamId || change.page.responderIds.includes(user))) throw new Error('Choose a different team or person.');
  if (create && (!text(change.title, 200, true) || !['high', 'low'].includes(change.urgency))) throw new Error('Enter a title of up to 200 characters and select urgency.');
  if (create && change.service !== undefined && !text(change.service, 128, true)) throw new Error('Choose a valid service of up to 128 characters.');
  if (!text(detail, 4000, change.kind === 'commented')) throw new Error('Enter valid text of up to 4,000 characters.');
  if (change.kind === 'incident_declared' && !INCIDENT.test(incident)) throw new Error('Enter an existing incident ID (up to 100 letters, digits, dots, hyphens or underscores).');
  if (change.kind === 'snoozed' && !SNOOZE_MINUTES.includes(change.minutes)) throw new Error('Select a valid snooze duration.');
  const literal = JSON.stringify;
  const table = create ? 'OnCallPages' : 'OnCallPageEvents';
  // Competing writers for one revision share an ingest tag. A request ID identifies the winner on readback.
  const tag = `page-${id}-${revision}`;
  const guard = `toscalar(OnCallPages | where PageId == ${id} | count) == ${create ? 0 : 1}
    and toscalar(OnCallPageEvents | where PageId == ${id} | count) == ${Math.max(0, revision - 1)}`;
  const columns = create
    ? `Title=${literal(change.title)}, TeamId=${literal(team)}, Service=${literal(change.service ?? '')}, Urgency=${literal(change.urgency)},
    MonitorId=long(null), TriggeredAt=now(), Description=${literal(detail)}, CreatedBy=UserId, AlertStatus="", PolicyId=""`
    : `Timestamp=now(), Kind=${literal(change.kind)}, Actor=UserId, Users=dynamic(${literal(user ? [user] : [])}),
    Step=int(null), Detail=${literal(detail)}, TeamId=${literal(team)}, Until=${change.kind === 'snoozed' ? `now() + ${change.minutes}m` : 'datetime(null)'},
    IncidentId=${literal(incident)}, Revision=long(${revision})`;
  return `.append ${table} with (tags='["ingest-by:${tag}"]', ingestIfNotExists='["${tag}"]') <|
${ROSTER_PRINCIPAL_KQL}
| where Type =~ "aaduser" and UserId == ${literal(actor)} and UserId in (OnCallRoster | project UserId)
| where ${guard}${team ? `\n| where ${literal(team)} in (OnCallTeams | project TeamId)` : ''}${user ? `\n| where ${literal(user)} in (OnCallRoster | project UserId)` : ''}
| project PageId=long(${id}), ${columns}, RequestId=${literal(requestId)}`;
}

function confirmed(page: StoredPage | undefined, revision: number, requestId: string, actor: string, change: PageWrite) {
  if (!page?.requests.includes(requestId)) return false;
  const event = page.events[revision];
  if (page.requests[revision] !== requestId || event.kind !== change.kind || event.actorId !== actor
    || event.text !== ('text' in change ? change.text : '')
    || (change.kind === 'triggered' && (page.source !== 'manual' || page.title !== change.title || page.urgency !== change.urgency
      || event.teamId !== change.teamId || page.service !== (change.service ?? null)))
    || (change.kind === 'reassigned' && (change.target === 'team' ? event.teamId : event.userIds?.[0]) !== change.id)
    || (change.kind === 'incident_declared' && page.incidentId !== change.incidentId)
    || (change.kind === 'snoozed' && event.until !== event.at + change.minutes * 60_000)) {
    throw new Error('This request ID already belongs to a different page action. Refresh and review the timeline.');
  }
  return true;
}

export async function savePage(client: RosterClient, actor: string, change: PageWrite, requestId: string): Promise<number> {
  if (!USER_ID.test(actor) || !REQUEST.test(requestId)) throw new Error('Sign in with your registered Entra identity before saving a page.');
  const create = change.kind === 'triggered';
  const id = checkId(create ? parseInt(requestId.replaceAll('-', '').slice(0, 13), 16) : change.page.id);
  const revision = create ? 0 : change.page.events.length;
  const read = async () => (await loadPages(client, id)).records.find((page) => page.id === id);
  const current = await read();
  if (confirmed(current, revision, requestId, actor, change)) return id;
  if (create ? current : !current || current.triggeredAt !== change.page.triggeredAt || current.events.length !== revision || !allowed(current, change.kind)) {
    throw new Error('This page changed, is outside the 30-day window, or no longer accepts this action. Refresh and review it.');
  }
  const command = appendCommand(change, actor, id, revision, requestId);
  let failure = '';
  try {
    await client.command(command);
  } catch (error) {
    // A timeout can happen after commit. Never send another append without checking the request ID.
    failure = error instanceof Error ? error.message : 'The append request failed.';
  }
  let saved: StoredPage | undefined;
  try {
    saved = await read();
  } catch (error) {
    throw new Error(`Could not confirm page #${id}. Refresh before retrying. ${error instanceof Error ? error.message : failure}`);
  }
  if (!confirmed(saved, revision, requestId, actor, change)) {
    if (saved?.requests[revision]) throw new Error('Another writer changed this page. Refresh and review it before trying again.');
    throw new Error(`Eventhouse has not confirmed page #${id}. Refresh before retrying. ${failure || 'Check the signed-in user, target and table permissions.'}`);
  }
  return id;
}
