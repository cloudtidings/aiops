import { createHash, randomBytes } from 'node:crypto';
import {
  SRE_CONTRACT_VERSION, THREAD_STATUSES,
  type AgentLink, type InvestigateOutcome, type InvestigationContext, type InvestigationRecord, type LedgerState,
  type LedgerStatus, type ObservedThread, type SreErrorCode, type SreResponse, type SreStatus,
} from './sre-contract.js';
import { DATA_PLANE_SCOPE, isOperator, loadSreConfig, threadUrl, type SecretSource, type SreConfig } from './sre-config.js';
import { buildTriggerPayload, parseRequest } from './sre-validate.js';
import { getThread, postTrigger, TokenProvider, type Fetcher } from './sre-agent-client.js';
import { KustoLedger, LedgerError, type Ledger, type LedgerRow } from './sre-ledger.js';

const FABRIC_API = 'https://api.fabric.microsoft.com/v1';
const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
/** A Requested row younger than this belongs to a request that is probably still running. */
export const IN_FLIGHT_MS = 2 * 60_000;
const PERSIST_ATTEMPTS = 3;

/** Everything the service needs from the Rayfin invocation, resolved by the function entry point. */
export interface SreEnv {
  readSecret: SecretSource;
  userId: string;
  email: string | undefined;
  workspaceId: string;
  fabricToken: () => string;
  fetcher?: Fetcher;
  now?: () => number;
  nonce?: () => string;
  ledger?: Ledger;
  callerTokens?: TokenProvider;
}

const sha = (value: string) => createHash('sha256').update(value).digest('hex');

export function investigationIdFor(tenantId: string, triggerOrigin: string, context: InvestigationContext): string {
  // The window is excluded so one page maps to one investigation while it stays open.
  return sha(['v1', tenantId, triggerOrigin, context.pageId, context.triggeredAt, context.service ?? '', context.ruleId, context.signal, context.level].join('|')).slice(0, 32);
}

export function requesterHash(tenantId: string, userId: string): string {
  return sha(`v1|${tenantId}|${userId}`).slice(0, 32);
}

function fail(code: SreErrorCode, message: string, extra: { missing?: string[]; record?: InvestigationRecord | null } = {}): SreResponse {
  return { ok: false, code, message, ...extra };
}

function toRecord(row: LedgerRow): InvestigationRecord {
  const { nonce: _nonce, agentHost: _agentHost, triggerName: _triggerName, ...record } = row;
  return record;
}

function ledgerFailure(error: unknown): SreResponse {
  if (error instanceof LedgerError) {
    if (error.kind === 'schema') return fail('ledger_schema', 'The SreAgentInvestigations table does not match the expected schema. Apply the reviewed fabric/sre-agent.kql, then retry.');
    if (error.kind === 'missing') return fail('ledger_unavailable', 'The SreAgentInvestigations table does not exist. Apply fabric/sre-agent.kql first.');
    if (error.kind === 'denied') return fail('ledger_unavailable', 'The ledger credential was denied by the Eventhouse. Check its Table Ingestor and Viewer grants.');
  }
  return fail('ledger_unavailable', 'The investigation ledger is unavailable. Nothing was sent to the SRE Agent.');
}

function ledgerState(error: unknown): LedgerState {
  if (!(error instanceof LedgerError)) return 'unavailable';
  return error.kind === 'schema' ? 'schema_mismatch' : error.kind === 'missing' ? 'missing' : 'unavailable';
}

function stateToStatus(observed: ObservedThread): { status: LedgerStatus; detail: string } | null {
  switch (observed.state) {
    case 'running': return { status: 'Running', detail: 'thread_running' };
    case 'completed': return { status: 'Completed', detail: 'thread_completed' };
    case 'failed': return { status: 'Failed', detail: 'thread_failed' };
    case 'unrecognized': return { status: 'Unrecognized', detail: 'thread_state_unrecognized' };
    default: return null;
  }
}

export class SreAgentService {
  private readonly now: () => number;
  private readonly fetcher: Fetcher;

  constructor(private readonly env: SreEnv) {
    this.now = env.now ?? Date.now;
    this.fetcher = env.fetcher ?? fetch;
  }

  async handle(raw: unknown): Promise<SreResponse> {
    try {
      const parsed = parseRequest(raw, this.now());
      if (!parsed.ok) return fail('invalid_request', `The request was rejected: ${parsed.reason}.`);
      const loaded = loadSreConfig(this.env.readSecret);
      const request = parsed.value;
      if (!loaded.ok) {
        if (request.operation === 'status') return { ok: true, operation: 'status', status: this.unconfigured(loaded.missing.concat(loaded.invalid)) };
        return fail('not_configured', 'The SRE Agent integration is not configured. Set the listed Rayfin secrets.', { missing: loaded.missing.concat(loaded.invalid) });
      }
      const { config } = loaded;
      if (!isOperator(config.operators, this.env.email)) {
        if (request.operation === 'status') return { ok: true, operation: 'status', status: this.denied() };
        return fail('forbidden', 'Your account is not allowed to start or refresh SRE Agent investigations.');
      }
      const ledger = this.env.ledger ?? new KustoLedger(config.kusto.uri, config.kusto.database, new TokenProvider(config.tenantId, config.ledger.clientId, config.ledger.clientSecret, this.fetcher, this.now), this.fetcher, this.now);
      const caller = this.env.callerTokens ?? new TokenProvider(config.tenantId, config.caller.clientId, config.caller.clientSecret, this.fetcher, this.now);
      switch (request.operation) {
        case 'status': return await this.status(config, ledger, caller);
        case 'investigate': return await this.investigate(config, ledger, caller, request.context, request.confirmAttempt);
        case 'refresh': return await this.refresh(config, ledger, caller, request.investigationId);
        case 'record': return await this.record(config, ledger, caller, request.investigationId, request.threadId);
      }
    } catch {
      return fail('internal', 'The SRE Agent request failed unexpectedly. Try again; nothing is retried automatically.');
    }
  }

  private baseStatus(): Omit<SreStatus, 'configured' | 'missing' | 'operatorAllowed' | 'agentHost' | 'database' | 'ledger' | 'callerCredential' | 'canRefresh' | 'threadLinkTemplate'> {
    const link = (name: string): AgentLink => ({ name, state: 'unavailable', url: null });
    return { contract: SRE_CONTRACT_VERSION, maxPerHour: 0, dataAgent: link('aiops-dataagent'), operationsAgent: link('aiops-opsagent') };
  }

  private unconfigured(missing: string[]): SreStatus {
    return { ...this.baseStatus(), configured: false, missing, operatorAllowed: false, agentHost: null, database: null, ledger: 'unconfigured', callerCredential: false, canRefresh: false, threadLinkTemplate: null };
  }

  private denied(): SreStatus {
    return { ...this.baseStatus(), configured: true, missing: [], operatorAllowed: false, agentHost: null, database: null, ledger: 'unconfigured', callerCredential: false, canRefresh: false, threadLinkTemplate: null };
  }

  private async status(config: SreConfig, ledger: Ledger, caller: TokenProvider): Promise<SreResponse> {
    let state: LedgerState = 'ready';
    try {
      await ledger.ensureReady();
    } catch (error) {
      state = ledgerState(error);
    }
    const reach = async (scope: string) => caller.token(scope).then(() => true, () => false);
    const [callerCredential, canRefresh, links] = await Promise.all([reach(config.caller.triggerScope), reach(DATA_PLANE_SCOPE), this.links(config)]);
    return {
      ok: true, operation: 'status',
      status: {
        contract: SRE_CONTRACT_VERSION, configured: true, missing: [], operatorAllowed: true, agentHost: config.trigger.host,
        database: config.kusto.database, ledger: state, callerCredential, canRefresh, threadLinkTemplate: config.threadLinkTemplate,
        maxPerHour: config.maxPerHour, dataAgent: links.dataAgent, operationsAgent: links.operationsAgent,
      },
    };
  }

  /** Native Fabric links come only from an item lookup in this app's own workspace. */
  private async links(config: SreConfig): Promise<{ dataAgent: AgentLink; operationsAgent: AgentLink }> {
    const lookup = async (name: string, type: 'DataAgent' | 'OperationsAgent', segment: string): Promise<AgentLink> => {
      try {
        if (!GUID.test(this.env.workspaceId)) return { name, state: 'unavailable', url: null };
        const token = this.env.fabricToken();
        const matches: string[] = [];
        let continuation: string | undefined;
        for (let page = 0; page < 10; page++) {
          const response = await this.fetcher(`${FABRIC_API}/workspaces/${this.env.workspaceId}/items?type=${type}${continuation ? `&continuationToken=${encodeURIComponent(continuation)}` : ''}`, {
            redirect: 'error', headers: { Authorization: `Bearer ${token}`, Accept: 'application/json' }, signal: AbortSignal.timeout(10_000),
          });
          if (!response.ok) return { name, state: 'unavailable', url: null };
          const body = await response.json() as { value?: { id?: string; displayName?: string; type?: string }[]; continuationToken?: string };
          if (!Array.isArray(body.value)) return { name, state: 'unavailable', url: null };
          for (const item of body.value) if (item.type === type && item.displayName === name && typeof item.id === 'string' && GUID.test(item.id)) matches.push(item.id);
          continuation = body.continuationToken;
          if (!continuation) break;
        }
        if (matches.length === 0) return { name, state: 'missing', url: null };
        if (matches.length > 1) return { name, state: 'unavailable', url: null };
        return { name, state: 'found', url: `https://app.fabric.microsoft.com/groups/${this.env.workspaceId}/${segment}/${matches[0]}` };
      } catch {
        return { name, state: 'unavailable', url: null };
      }
    };
    const [dataAgent, operationsAgent] = await Promise.all([
      lookup(config.dataAgentName, 'DataAgent', 'aiskills'),
      lookup(config.operationsAgentName, 'OperationsAgent', 'operationsagents'),
    ]);
    return { dataAgent, operationsAgent };
  }

  private async investigate(config: SreConfig, ledger: Ledger, caller: TokenProvider, context: InvestigationContext, confirmAttempt: number | undefined): Promise<SreResponse> {
    try {
      await ledger.ensureReady();
    } catch (error) {
      return ledgerFailure(error);
    }
    const id = investigationIdFor(config.tenantId, config.trigger.origin, context);
    let history: LedgerRow[];
    try {
      history = await ledger.attempts(id);
    } catch (error) {
      return ledgerFailure(error);
    }
    const withThread = [...history].reverse().find((row) => THREAD_STATUSES.includes(row.status) && row.threadId);
    if (withThread) {
      return { ok: true, operation: 'investigate', outcome: 'existing', persisted: true, record: toRecord(withThread), threadId: withThread.threadId, threadUrl: threadUrl(config.threadLinkTemplate, withThread.threadId!), message: 'An investigation for this page already exists. No new request was sent.' };
    }
    const latest = history.at(-1);
    let attempt = 1;
    if (latest) {
      attempt = latest.attempt + 1;
      if (latest.status === 'Requested' && this.now() - Date.parse(latest.updatedAt) < IN_FLIGHT_MS) {
        return fail('in_progress', 'A request for this page is already being sent. Wait a moment, then refresh.', { record: toRecord(latest) });
      }
      if ((latest.status === 'Requested' || latest.status === 'Ambiguous') && confirmAttempt !== latest.attempt) {
        return fail('confirm_required', 'An earlier request for this page may have started an investigation. Check the SRE Agent portal, then confirm to send a new request, or link the thread you found.', { record: toRecord(latest) });
      }
    }
    try {
      if (await ledger.countRequestedSince(this.now() - 3_600_000) >= config.maxPerHour) {
        return fail('rate_limited', `At most ${config.maxPerHour} investigations can be requested per hour.`);
      }
    } catch (error) {
      return ledgerFailure(error);
    }

    const nonce = (this.env.nonce ?? (() => randomBytes(12).toString('hex')))();
    const base: Omit<LedgerRow, 'status' | 'detail' | 'threadId' | 'updatedAt'> = {
      investigationId: id, attempt, pageId: context.pageId, pageTriggeredAt: new Date(context.triggeredAt).toISOString(),
      service: context.service, ruleId: context.ruleId, signal: context.signal, level: context.level,
      windowStart: new Date(context.windowStart).toISOString(), windowEnd: new Date(context.windowEnd).toISOString(),
      traceIds: context.traceIds, requestedBy: requesterHash(config.tenantId, this.env.userId), nonce,
      agentHost: config.trigger.host, triggerName: config.triggerName,
    };
    try {
      await ledger.append({ ...base, status: 'Requested', detail: null, threadId: null });
      const claims = await ledger.requestedRows(id, attempt);
      if (claims[0]?.nonce !== nonce) {
        return fail('in_progress', 'Another request for this page won the race. Refresh to see its result.');
      }
    } catch (error) {
      // Nothing was sent, and the Requested row (if written) becomes a stale marker that needs confirmation.
      return ledgerFailure(error);
    }

    const outcome = await postTrigger(config.trigger.url, () => caller.token(config.caller.triggerScope), buildTriggerPayload(id, attempt, context), this.fetcher);
    const result: { status: LedgerStatus; detail: string | null; threadId: string | null; outcome: InvestigateOutcome } = outcome.kind === 'accepted'
      ? { status: 'Accepted', detail: 'trigger_accepted', threadId: outcome.threadId, outcome: 'started' }
      : outcome.kind === 'ambiguous'
        ? { status: 'Ambiguous', detail: outcome.code, threadId: null, outcome: 'unconfirmed' }
        : { status: 'Rejected', detail: outcome.code, threadId: null, outcome: 'rejected' };

    const persisted = await this.persist(ledger, { ...base, status: result.status, detail: result.detail, threadId: result.threadId });
    const record: InvestigationRecord | null = persisted ? toRecord(persisted) : null;
    const url = result.threadId ? threadUrl(config.threadLinkTemplate, result.threadId) : null;
    const outcomeName: InvestigateOutcome = result.outcome === 'started' && !persisted ? 'started_unrecorded' : result.outcome;
    const messages: Record<InvestigateOutcome, string> = {
      started: 'The SRE Agent accepted the investigation in Review mode. Accepted is not completed; refresh to follow the thread.',
      started_unrecorded: 'The SRE Agent accepted the investigation, but recording it in the ledger failed. Keep the thread ID and use Link thread to repair the record.',
      existing: 'An investigation for this page already exists.',
      rejected: persisted ? 'The SRE Agent did not start an investigation, and no thread was created. You can try again.' : 'The SRE Agent did not start an investigation, and no thread was created. The refusal could not be recorded.',
      unconfirmed: persisted ? 'The outcome of the request is unknown, so a thread may exist. Check the SRE Agent portal before sending another request.' : 'The outcome of the request is unknown and could not be recorded. Check the SRE Agent portal before sending another request.',
    };
    return {
      ok: true, operation: 'investigate', outcome: outcomeName, persisted: persisted !== null, record,
      threadId: result.threadId, threadUrl: url, message: messages[outcomeName],
    };
  }

  /** Appends one snapshot (retrying the idempotent write) and confirms it by reading it back. */
  private async persist(ledger: Ledger, row: Omit<LedgerRow, 'updatedAt'>): Promise<LedgerRow | null> {
    for (let attempt = 0; attempt < PERSIST_ATTEMPTS; attempt++) {
      try {
        await ledger.append(row);
        const stored = (await ledger.attempts(row.investigationId)).find((item) => item.attempt === row.attempt);
        if (stored && stored.status === row.status && stored.threadId === row.threadId) return stored;
      } catch {
        // Retry: appending an identical snapshot again is harmless because readers keep the newest revision.
      }
    }
    return null;
  }

  private async load(ledger: Ledger, investigationId: string): Promise<LedgerRow[] | SreResponse> {
    try {
      await ledger.ensureReady();
      const rows = await ledger.attempts(investigationId);
      return rows.length ? rows : fail('not_found', 'No investigation with that ID exists.');
    } catch (error) {
      return ledgerFailure(error);
    }
  }

  private async refresh(config: SreConfig, ledger: Ledger, caller: TokenProvider, investigationId: string): Promise<SreResponse> {
    const rows = await this.load(ledger, investigationId);
    if (!Array.isArray(rows)) return rows;
    const row = [...rows].reverse().find((item) => THREAD_STATUSES.includes(item.status) && item.threadId);
    if (!row) return { ok: true, operation: 'refresh', record: toRecord(rows.at(-1)!), observed: { state: 'none' }, persisted: true, threadUrl: null };
    const observed = await getThread(config.trigger.origin, row.threadId!, () => caller.token(DATA_PLANE_SCOPE), this.fetcher);
    const next = stateToStatus(observed);
    const terminal = row.status === 'Completed' || row.status === 'Failed';
    const unchanged = !next || next.status === row.status || (terminal && next.status === 'Unrecognized');
    let record = row;
    let persisted = true;
    if (!unchanged) {
      const saved = await this.persist(ledger, { ...row, status: next.status, detail: next.detail });
      if (saved) record = saved;
      else persisted = false;
    }
    return { ok: true, operation: 'refresh', record: toRecord(record), observed, persisted, threadUrl: threadUrl(config.threadLinkTemplate, row.threadId!) };
  }

  private async record(config: SreConfig, ledger: Ledger, caller: TokenProvider, investigationId: string, threadId: string): Promise<SreResponse> {
    const rows = await this.load(ledger, investigationId);
    if (!Array.isArray(rows)) return rows;
    if (rows.some((row) => THREAD_STATUSES.includes(row.status) && row.threadId)) {
      return fail('invalid_request', 'This investigation already has a thread. Refresh it instead of linking another.');
    }
    const row = rows.at(-1)!;
    if (row.status !== 'Requested' && row.status !== 'Ambiguous') return fail('invalid_request', 'Only an unconfirmed request can be linked to a thread.', { record: toRecord(row) });
    if (row.requestedBy !== requesterHash(config.tenantId, this.env.userId)) return fail('forbidden', 'Only the operator who sent the request can link its thread.', { record: toRecord(row) });
    const observed = await getThread(config.trigger.origin, threadId, () => caller.token(DATA_PLANE_SCOPE), this.fetcher);
    const next = stateToStatus(observed);
    if (!next) return fail('agent_unavailable', 'The thread could not be read from the SRE Agent, so it was not linked. Check the thread ID and the caller reader role.');
    const saved = await this.persist(ledger, { ...row, status: next.status, detail: 'operator_linked', threadId });
    return { ok: true, operation: 'record', record: toRecord(saved ?? { ...row, status: next.status, detail: 'operator_linked', threadId }), persisted: saved !== null, threadUrl: threadUrl(config.threadLinkTemplate, threadId) };
  }
}
