import { buildSeed } from './seed.ts';
import type { EscalationPolicy, NotificationRule, OnCallSeed, Schedule, Team, User } from './types.ts';

type Row = Record<string, unknown>;
const GUID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}';
export const USER_ID = new RegExp(`^${GUID}:${GUID}$`, 'i');
const PRINCIPAL = `let principal = current_principal_details();
let userId = strcat(tolower(tostring(principal.Authority)), ":", tolower(tostring(principal.ObjectId)));`;
const NAME = 'replace_regex(tostring(principal.DisplayName), @" \\(upn: .+\\)$", "")';

export const ROSTER_PRINCIPAL_KQL = `${PRINCIPAL}
print UserId = userId, Name = ${NAME}, Email = tostring(principal.UserPrincipalName), Type = tostring(principal.Type)`;

export const ROSTER_QUERY_KQL = `OnCallRoster
| where UserId matches regex @"(?i)^${GUID}:${GUID}$"
| summarize arg_max(UpdatedAt, *) by UserId
| project UserId, Name, Email, TimeZone, Teams, Preferences
| order by Name asc`;

export function rosterRegistrationKql(timezone: string): string {
  new Intl.DateTimeFormat('en', { timeZone: timezone });
  return `.append OnCallRoster <|
${PRINCIPAL}
let previous = OnCallRoster | where UserId == userId | top 1 by UpdatedAt desc;
print UserId = userId, Name = ${NAME}, Email = tostring(principal.UserPrincipalName),
TimeZone = coalesce(toscalar(previous | project TimeZone), ${JSON.stringify(timezone)}),
Teams = coalesce(toscalar(previous | project Teams), dynamic([])),
Preferences = coalesce(toscalar(previous | project Preferences), dynamic({"high":[{"delayMinutes":0,"channel":"email"}],"low":[{"delayMinutes":0,"channel":"email"}]})),
UpdatedAt = now()
| where tostring(principal.Type) =~ "aaduser"
| project UserId, Name, Email, TimeZone, Teams, Preferences, UpdatedAt`;
}

function text(value: unknown, field: string): string {
  if (typeof value !== 'string' || !value.trim()) throw new Error(`OnCallRoster has an invalid ${field}. Ask your Fabric administrator to repair the row.`);
  return value;
}

function rules(value: unknown): NotificationRule[] {
  if (!Array.isArray(value) || !value.every((rule) => rule && typeof rule === 'object'
    && Number.isFinite(rule.delayMinutes) && rule.delayMinutes >= 0
    && ['push', 'sms', 'voice', 'email', 'chat'].includes(rule.channel))) {
    throw new Error('OnCallRoster contains invalid notification preferences.');
  }
  return value;
}

export function rosterUser(row: Row): User {
  const id = text(row.UserId, 'UserId');
  if (!USER_ID.test(id)) throw new Error('OnCallRoster requires tenant and object IDs from a signed-in Entra user.');
  const name = text(row.Name, 'Name');
  const email = text(row.Email, 'Email');
  const timezone = text(row.TimeZone, 'TimeZone');
  new Intl.DateTimeFormat('en', { timeZone: timezone });
  if (!Array.isArray(row.Teams) || !row.Teams.every((team): team is string => typeof team === 'string')) throw new Error('OnCallRoster contains invalid team memberships.');
  const preferences = row.Preferences;
  if (!preferences || typeof preferences !== 'object' || !('high' in preferences) || !('low' in preferences)) throw new Error('OnCallRoster contains invalid notification preferences.');
  return {
    id, name, email, timezone, initials: name.split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase(),
    phone: '', title: 'Microsoft Entra user', color: '#117865', teamIds: row.Teams,
    preferences: { high: rules(preferences.high), low: rules(preferences.low) },
  };
}

export interface Roster {
  users: User[];
  currentUserId: string;
}

export interface RosterClient {
  query: (kql: string) => Promise<Row[]>;
  command: (kql: string) => Promise<Row[]>;
}

export async function registerRoster(client: RosterClient, timezone: string): Promise<Roster> {
  const [principal] = await client.query(ROSTER_PRINCIPAL_KQL);
  if (!principal || typeof principal.Type !== 'string' || principal.Type.toLowerCase() !== 'aaduser'
    || typeof principal.UserId !== 'string' || !USER_ID.test(principal.UserId)) {
    throw new Error('Sign in to Eventhouse with a Microsoft Entra user account to register your profile.');
  }
  await client.command(rosterRegistrationKql(timezone));
  const users = (await client.query(ROSTER_QUERY_KQL)).map(rosterUser);
  const me = users.find((user) => user.id === principal.UserId);
  if (!me || me.email !== principal.Email || me.name !== principal.Name) throw new Error('Fabric has not confirmed your roster registration. Refresh to retry.');
  return { users, currentUserId: me.id };
}

export function rosterAssignments(roster: Roster, teams: Team[], schedules?: Schedule[]) {
  if (!roster.users.some((user) => user.id === roster.currentUserId)) throw new Error('The signed-in user is missing from OnCallRoster.');
  return {
    currentUserId: roster.currentUserId,
    users: roster.users.map((user) => ({
      ...user, teamIds: teams.filter((team) => team.memberIds.includes(user.id)).map((team) => team.id),
    })),
    teams: teams.map((team) => schedules ? { ...team, scheduleIds: schedules.filter((schedule) => schedule.teamId === team.id).map((schedule) => schedule.id) } : team),
  };
}

/** Never infer operational assignments from a fictional person's position in the seed. */
export function buildRosterSeed(now: number, roster: Roster, teams?: Team[], policies?: EscalationPolicy[], schedules?: Schedule[]): OnCallSeed {
  const seed = buildSeed(now);
  const assignments = rosterAssignments(roster, teams ?? seed.teams.map((team) => ({
    ...team, memberIds: roster.users.filter((user) => user.teamIds.includes(team.id)).map((user) => user.id), adminIds: [],
  })), schedules);
  const ids = new Set(roster.users.map((user) => user.id));
  return {
    ...seed, ...assignments, users: teams ? assignments.users : roster.users,
    schedules: schedules ?? seed.schedules.filter((schedule) => !teams || teams.some((team) => team.id === schedule.teamId)).map((schedule) => ({
      ...schedule, layers: schedule.layers.map((layer) => ({ ...layer, memberIds: layer.memberIds.filter((id) => ids.has(id)) })),
      overrides: schedule.overrides.filter((override) => ids.has(override.userId)),
    })),
    policies: policies ?? seed.policies.map((policy) => ({
      ...policy, steps: policy.steps.map((step) => ({ ...step, targets: step.targets.filter((target) => target.kind !== 'user' || ids.has(target.id)) })),
    })),
  };
}
