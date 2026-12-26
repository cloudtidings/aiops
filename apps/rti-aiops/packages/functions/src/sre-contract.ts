/**
 * Wire contract between the RTI AIOps frontend and the `sreAgent` function.
 *
 * IMPORTANT: this file is compiled by the frontend as well. It must not import
 * Node.js packages and must stay free of runtime dependencies.
 */

export const SRE_CONTRACT_VERSION = 'v1';

/** Hard bounds applied on the server and mirrored by the UI. */
export const SRE_LIMITS = {
  maxTraceIds: 5,
  maxServiceLength: 128,
  /** Longest investigated window. */
  maxWindowMs: 24 * 60 * 60 * 1000,
  /** Oldest window start accepted, matching the on-call history. */
  maxLookbackMs: 7 * 24 * 60 * 60 * 1000,
  /** Tolerated clock skew for a window that ends in the future. */
  maxFutureMs: 5 * 60 * 1000,
} as const;

export const SRE_SIGNALS = ['error_rate', 'p95_latency', 'request_rate', 'no_data'] as const;
export const SRE_LEVELS = ['warn', 'alert', 'no_data'] as const;
export type SreSignal = (typeof SRE_SIGNALS)[number];
export type SreLevel = (typeof SRE_LEVELS)[number];

/**
 * Ledger statuses, newest revision wins.
 *
 * - `Requested`: intent recorded, trigger outcome not known yet.
 * - `Accepted`: the trigger answered 202 with success and a thread ID. This is
 *   not completion.
 * - `Rejected`: the trigger definitively refused the request; no thread exists.
 * - `Ambiguous`: the request may or may not have started a thread.
 * - `Running`, `Completed`, `Failed`: observed from the agent thread.
 * - `Unrecognized`: the thread is readable but its state is not understood.
 */
export const LEDGER_STATUSES = ['Requested', 'Accepted', 'Rejected', 'Ambiguous', 'Running', 'Completed', 'Failed', 'Unrecognized'] as const;
export type LedgerStatus = (typeof LEDGER_STATUSES)[number];

/** Statuses that prove a thread exists, so a new trigger must never be sent. */
export const THREAD_STATUSES: readonly LedgerStatus[] = ['Accepted', 'Running', 'Completed', 'Failed', 'Unrecognized'];

/** Bounded page context. Nothing here is free text, a URL, a token or personal data. */
export interface InvestigationContext {
  pageId: number;
  /** Epoch milliseconds when the page was triggered. */
  triggeredAt: number;
  service: string | null;
  ruleId: number;
  signal: SreSignal;
  level: SreLevel;
  /** Epoch milliseconds. */
  windowStart: number;
  windowEnd: number;
  traceIds: string[];
}

export type SreRequest =
  | { operation: 'dataAgentLink' }
  | { operation: 'status' }
  | { operation: 'investigate'; context: InvestigationContext; /** Attempt number the operator confirmed may already have a thread. */ confirmAttempt?: number }
  | { operation: 'refresh'; investigationId: string }
  | { operation: 'record'; investigationId: string; threadId: string };

export interface InvestigationRecord {
  investigationId: string;
  attempt: number;
  pageId: number;
  pageTriggeredAt: string;
  service: string | null;
  ruleId: number;
  signal: SreSignal;
  level: SreLevel;
  windowStart: string;
  windowEnd: string;
  traceIds: string[];
  threadId: string | null;
  status: LedgerStatus;
  /** Machine-readable code from a closed vocabulary, never raw agent or HTTP text. */
  detail: string | null;
  /** Salted hash of the requesting operator, so the ledger holds no account identifier. */
  requestedBy: string;
  updatedAt: string;
}

export type SreErrorCode =
  | 'not_configured'
  | 'forbidden'
  | 'invalid_request'
  | 'ledger_unavailable'
  | 'ledger_schema'
  | 'in_progress'
  | 'confirm_required'
  | 'rate_limited'
  | 'not_found'
  | 'agent_unavailable'
  | 'internal';

export type AgentLinkState = 'found' | 'missing' | 'unavailable';
export interface AgentLink {
  name: string;
  state: AgentLinkState;
  /** Built only from a Fabric item lookup in this app's workspace. */
  url: string | null;
}

export type LedgerState = 'ready' | 'missing' | 'schema_mismatch' | 'unavailable' | 'unconfigured';

export interface SreStatus {
  contract: typeof SRE_CONTRACT_VERSION;
  configured: boolean;
  /** Names of secrets that are not set. Never values. */
  missing: string[];
  operatorAllowed: boolean;
  /** Agent host only, never the trigger path. */
  agentHost: string | null;
  database: string | null;
  ledger: LedgerState;
  /** The caller obtained the separate data-plane token; no thread was read by this check. */
  canRefresh: boolean;
  /** The caller credential can obtain the trigger token. */
  callerCredential: boolean;
  /** Short-lived installer comparison code, only after all runtime checks pass. Not a credential. */
  setupCheck?: string;
  /** Portal thread link with one {threadId} placeholder, already validated by the function. */
  threadLinkTemplate: string | null;
  maxPerHour: number;
  dataAgent: AgentLink;
  operationsAgent: AgentLink;
}

export type InvestigateOutcome =
  /** Accepted by the agent and persisted. */
  | 'started'
  /** Accepted by the agent, but the ledger write failed. */
  | 'started_unrecorded'
  /** An investigation with a thread already exists for this page. */
  | 'existing'
  | 'rejected'
  /** The trigger outcome is unknown. Do not retry without confirmation. */
  | 'unconfirmed';

export type SreResponse =
  | { ok: true; operation: 'dataAgentLink'; link: AgentLink }
  | { ok: true; operation: 'status'; status: SreStatus }
  | {
    ok: true; operation: 'investigate'; outcome: InvestigateOutcome; persisted: boolean;
    record: InvestigationRecord | null; threadId: string | null; threadUrl: string | null; message: string;
  }
  | { ok: true; operation: 'refresh'; record: InvestigationRecord; observed: ObservedThread; persisted: boolean; threadUrl: string | null }
  | { ok: true; operation: 'record'; record: InvestigationRecord; persisted: boolean; threadUrl: string | null }
  | { ok: false; code: SreErrorCode; message: string; missing?: string[]; record?: InvestigationRecord | null };

export type ObservedThread =
  | { state: 'running' | 'completed' | 'failed' }
  | { state: 'unrecognized'; /** Top-level field names only, to diagnose API drift. */ fields: string[] }
  | { state: 'unavailable'; reason: 'not_found' | 'unauthorized' | 'timeout' | 'http_error' | 'invalid_response' }
  | { state: 'none' };

export type Validation<T> = { ok: true; value: T } | { ok: false; reason: string };

const SERVICE = /^(?=.{1,128}$)[A-Za-z0-9][A-Za-z0-9._-]*(?:\/[A-Za-z0-9][A-Za-z0-9._-]*)*$/;
const TRACE_ID = /^[0-9a-f]{32}$/;
const INVESTIGATION_ID = /^[0-9a-f]{32}$/;
const THREAD_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
export const DETAIL_CODE = /^[a-z0-9][a-z0-9_:.-]{0,63}$/;

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function onlyKeys(value: Record<string, unknown>, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key));
}

function epoch(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > Date.UTC(2020, 0, 1) ? value : null;
}

export function validateInvestigationId(value: unknown): value is string {
  return typeof value === 'string' && INVESTIGATION_ID.test(value);
}

export function validateThreadId(value: unknown): value is string {
  return typeof value === 'string' && THREAD_ID.test(value);
}

/**
 * Strict, allow-list validation shared by the function (authoritative) and the
 * UI (early feedback). Nothing here accepts free text, URLs or rule names, so
 * none of it can reach the agent.
 */
export function validateContext(input: unknown, now: number): Validation<InvestigationContext> {
  const fail = (reason: string): { ok: false; reason: string } => ({ ok: false, reason });
  if (!isRecord(input)) return fail('context must be an object');
  const keys = ['pageId', 'triggeredAt', 'service', 'ruleId', 'signal', 'level', 'windowStart', 'windowEnd', 'traceIds'];
  if (!onlyKeys(input, keys)) return fail('context has unexpected fields');

  const { pageId, ruleId, signal, level, service } = input;
  if (typeof pageId !== 'number' || !Number.isSafeInteger(pageId) || pageId < 0) return fail('pageId is invalid');
  if (typeof ruleId !== 'number' || !Number.isSafeInteger(ruleId) || ruleId < 0) return fail('ruleId is invalid');
  if (!(SRE_SIGNALS as readonly unknown[]).includes(signal)) return fail('signal is invalid');
  if (!(SRE_LEVELS as readonly unknown[]).includes(level)) return fail('level is invalid');
  if (service !== null && (typeof service !== 'string' || !SERVICE.test(service))) return fail('service is invalid');

  const triggeredAt = epoch(input.triggeredAt);
  const windowStart = epoch(input.windowStart);
  const windowEnd = epoch(input.windowEnd);
  if (triggeredAt === null || windowStart === null || windowEnd === null) return fail('timestamps are invalid');
  if (windowEnd <= windowStart || windowEnd - windowStart > SRE_LIMITS.maxWindowMs) return fail('window is out of range');
  if (windowStart < now - SRE_LIMITS.maxLookbackMs || windowEnd > now + SRE_LIMITS.maxFutureMs) return fail('window is outside the supported history');
  if (triggeredAt > now + SRE_LIMITS.maxFutureMs || triggeredAt < now - SRE_LIMITS.maxLookbackMs) return fail('triggeredAt is outside the supported history');

  const { traceIds } = input;
  if (!Array.isArray(traceIds) || traceIds.length > SRE_LIMITS.maxTraceIds) return fail('traceIds is invalid');
  const seen = new Set<string>();
  for (const id of traceIds) {
    if (typeof id !== 'string' || !TRACE_ID.test(id)) return fail('traceIds contains an invalid ID');
    seen.add(id);
  }

  return {
    ok: true,
    value: {
      pageId, triggeredAt, service: service as string | null, ruleId,
      signal: signal as SreSignal, level: level as SreLevel,
      windowStart, windowEnd, traceIds: [...seen].sort(),
    },
  };
}
const ISO_TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$/;

/**
 * Validates one stored ledger revision as returned by Eventhouse. Returns null
 * for anything unexpected, which callers report as schema drift instead of
 * rendering partially trusted data.
 */
export function parseLedgerRecord(row: Record<string, unknown>): InvestigationRecord | null {
  const text = (value: unknown) => (typeof value === 'string' ? value : '');
  let traces: unknown = row.TraceIds;
  if (typeof traces === 'string') {
    try {
      traces = JSON.parse(traces);
    } catch {
      traces = null;
    }
  }
  const status = text(row.Status);
  const signal = text(row.Signal);
  const level = text(row.Level);
  const detail = text(row.Detail);
  const threadId = text(row.ThreadId);
  const attempt = Number(row.Attempt);
  const pageId = Number(row.PageId);
  const ruleId = Number(row.RuleId);
  const timestamps = [row.PageTriggeredAt, row.WindowStart, row.WindowEnd, row.UpdatedAt];
  const valid = validateInvestigationId(row.InvestigationId) && Number.isInteger(attempt) && attempt >= 1 && Number.isSafeInteger(pageId) && Number.isSafeInteger(ruleId)
    && (LEDGER_STATUSES as readonly string[]).includes(status) && (SRE_SIGNALS as readonly string[]).includes(signal) && (SRE_LEVELS as readonly string[]).includes(level)
    && (threadId === '' || validateThreadId(threadId)) && (detail === '' || DETAIL_CODE.test(detail))
    && Array.isArray(traces) && traces.length <= SRE_LIMITS.maxTraceIds && traces.every((id) => typeof id === 'string' && TRACE_ID.test(id))
    && timestamps.every((value) => typeof value === 'string' && ISO_TIMESTAMP.test(value));
  if (!valid) return null;
  return {
    investigationId: row.InvestigationId as string, attempt, pageId, pageTriggeredAt: row.PageTriggeredAt as string,
    service: text(row.Service) || null, ruleId, signal: signal as SreSignal, level: level as SreLevel,
    windowStart: row.WindowStart as string, windowEnd: row.WindowEnd as string, traceIds: traces as string[],
    threadId: threadId || null, status: status as LedgerStatus, detail: detail || null, requestedBy: text(row.RequestedBy),
    updatedAt: row.UpdatedAt as string,
  };
}

/**
 * One record per investigation for display: the newest attempt that has a
 * thread, otherwise the newest attempt. Input rows are the latest revision of
 * each attempt.
 */
export function effectiveRecords(rows: readonly InvestigationRecord[]): InvestigationRecord[] {
  const byId = new Map<string, InvestigationRecord>();
  for (const row of rows) {
    const current = byId.get(row.investigationId);
    const rank = (item: InvestigationRecord) => (THREAD_STATUSES.includes(item.status) && item.threadId ? 1 : 0);
    if (!current || rank(row) > rank(current) || (rank(row) === rank(current) && row.attempt > current.attempt)) byId.set(row.investigationId, row);
  }
  return [...byId.values()].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
}

/** Ordered exactly like `fabric/sre-agent.kql`. `.append` requires this order. */
export const LEDGER_COLUMNS = [
  ['InvestigationId', 'string'], ['Attempt', 'int'], ['PageId', 'long'], ['PageTriggeredAt', 'datetime'],
  ['Service', 'string'], ['RuleId', 'long'], ['Signal', 'string'], ['Level', 'string'],
  ['WindowStart', 'datetime'], ['WindowEnd', 'datetime'], ['TraceIds', 'dynamic'], ['ThreadId', 'string'],
  ['Status', 'string'], ['Detail', 'string'], ['Trigger', 'string'], ['RequestedBy', 'string'],
  ['AgentHost', 'string'], ['ContractVersion', 'string'], ['Nonce', 'string'], ['UpdatedAt', 'datetime'],
] as const;

/** Builds a thread link from a validated template, re-checking the scheme and host so a bad value can never become a link. */
export function safeThreadLink(template: string | null, threadId: string): string | null {
  if (!template || !THREAD_ID.test(threadId) || template.split('{threadId}').length !== 2) return null;
  try {
    const url = new URL(template.replace('{threadId}', encodeURIComponent(threadId)));
    const host = url.hostname.toLowerCase();
    const trusted = host === 'sre.azure.com' || host.endsWith('.sre.azure.com') || host.endsWith('.azuresre.ai');
    return url.protocol === 'https:' && trusted && !url.username && !url.password ? url.toString() : null;
  } catch {
    return null;
  }
}