import { LEDGER_COLUMNS, SRE_CONTRACT_VERSION, parseLedgerRecord, type InvestigationRecord } from './sre-contract.js';

export { LEDGER_COLUMNS };
import type { Fetcher, TokenProvider } from './sre-agent-client.js';
import { ITEM_NAME, KUSTO_SCOPE } from './sre-config.js';

export const LEDGER_TABLE = 'SreAgentInvestigations';

const COLUMN_NAMES = LEDGER_COLUMNS.map(([name]) => name);

export type LedgerFailure = 'missing' | 'schema' | 'denied' | 'unavailable';

export class LedgerError extends Error {
  constructor(readonly kind: LedgerFailure) {
    super(`Eventhouse ledger ${kind}.`);
    this.name = 'LedgerError';
  }
}

/** One append-only revision. Includes the fields the UI never needs. */
export interface LedgerRow extends InvestigationRecord {
  nonce: string;
  agentHost: string;
  triggerName: string;
}

export interface Ledger {
  /** Rejects with LedgerError unless the table exists with exactly the expected schema. */
  ensureReady(): Promise<void>;
  /** Latest revision of every attempt, oldest attempt first. */
  attempts(investigationId: string): Promise<LedgerRow[]>;
  /** Requested rows of one attempt in deterministic order, to resolve a race. */
  requestedRows(investigationId: string, attempt: number): Promise<{ nonce: string; updatedAt: string }[]>;
  countRequestedSince(sinceMs: number): Promise<number>;
  append(row: Omit<LedgerRow, 'updatedAt'>): Promise<void>;
}

/** Strings reach KQL only after this allow-list; quotes, backslashes and control characters are impossible. */
export function kqlString(value: string): string {
  if (!/^[A-Za-z0-9 ._:/@+=#-]{0,256}$/.test(value)) throw new Error('Unsafe ledger value.');
  return `'${value}'`;
}

function kqlDatetime(iso: string): string {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,7})?Z$/.test(iso)) throw new Error('Unsafe ledger timestamp.');
  return `datetime(${iso})`;
}

function kqlTraceIds(ids: string[]): string {
  if (ids.length > 5 || ids.some((id) => !/^[0-9a-f]{32}$/.test(id))) throw new Error('Unsafe ledger trace IDs.');
  return `dynamic([${ids.map((id) => `"${id}"`).join(',')}])`;
}

export function appendCommand(row: Omit<LedgerRow, 'updatedAt'>): string {
  const int = (value: number) => {
    if (!Number.isSafeInteger(value)) throw new Error('Unsafe ledger number.');
    return String(value);
  };
  const fields = [
    `InvestigationId=${kqlString(row.investigationId)}`, `Attempt=toint(${int(row.attempt)})`, `PageId=tolong(${int(row.pageId)})`,
    `PageTriggeredAt=${kqlDatetime(row.pageTriggeredAt)}`, `Service=${kqlString(row.service ?? '')}`, `RuleId=tolong(${int(row.ruleId)})`,
    `Signal=${kqlString(row.signal)}`, `Level=${kqlString(row.level)}`, `WindowStart=${kqlDatetime(row.windowStart)}`,
    `WindowEnd=${kqlDatetime(row.windowEnd)}`, `TraceIds=${kqlTraceIds(row.traceIds)}`, `ThreadId=${kqlString(row.threadId ?? '')}`,
    `Status=${kqlString(row.status)}`, `Detail=${kqlString(row.detail ?? '')}`, `Trigger=${kqlString(row.triggerName)}`,
    `RequestedBy=${kqlString(row.requestedBy)}`, `AgentHost=${kqlString(row.agentHost)}`, `ContractVersion=${kqlString(SRE_CONTRACT_VERSION)}`,
    `Nonce=${kqlString(row.nonce)}`, 'UpdatedAt=now()',
  ];
  return `.append ${LEDGER_TABLE} <| print ${fields.join(', ')} | project ${COLUMN_NAMES.join(', ')}`;
}

type V1Table = { TableName?: string; Columns?: { ColumnName?: string }[]; Rows?: unknown[][] };

/** Fail closed on partial or malformed v1 results, then return the primary table. */
export function parseResult(body: unknown): Record<string, unknown>[] {
  const result = body as { error?: unknown; Exceptions?: unknown[]; HasErrors?: boolean; OneApiErrors?: unknown[]; Tables?: V1Table[] } | null;
  if (!result || result.error || result.HasErrors || result.Exceptions?.length || result.OneApiErrors?.length || !Array.isArray(result.Tables)) {
    throw new LedgerError('unavailable');
  }
  const table = result.Tables.find((item) => item.TableName === 'PrimaryResult') ?? result.Tables[0];
  if (!table || !Array.isArray(table.Columns) || !Array.isArray(table.Rows)) throw new LedgerError('unavailable');
  const names = table.Columns.map((column) => column.ColumnName);
  if (table.Rows.some((row) => !Array.isArray(row) || row.length !== names.length)) throw new LedgerError('unavailable');
  return table.Rows.map((row) => Object.fromEntries(names.map((name, index) => [name as string, row[index]])));
}

const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$/;

/** Strictly validates one stored revision; anything unexpected is schema drift. */
export function rowToLedger(row: Record<string, unknown>): LedgerRow {
  const record = parseLedgerRecord(row);
  if (!record || typeof row.Trigger !== 'string' || !ITEM_NAME.test(row.Trigger)) throw new LedgerError('schema');
  return {
    ...record, triggerName: row.Trigger,
    nonce: typeof row.Nonce === 'string' ? row.Nonce : '', agentHost: typeof row.AgentHost === 'string' ? row.AgentHost : '',
  };
}
/**
 * Eventhouse access with a dedicated Entra application, not the signed-in user:
 * Fabric tokens are not accepted by the Kusto endpoint. The application needs
 * Table Ingestor on the ledger table and Viewer on the database, nothing else.
 */
export class KustoLedger implements Ledger {
  private ready = 0;

  constructor(
    private readonly uri: string,
    private readonly database: string,
    private readonly tokens: TokenProvider,
    private readonly fetcher: Fetcher = fetch,
    private readonly now: () => number = Date.now,
  ) {}

  private async run(kind: 'query' | 'mgmt', csl: string): Promise<Record<string, unknown>[]> {
    let response: Response;
    try {
      response = await this.fetcher(`${this.uri}/v1/rest/${kind}`, {
        method: 'POST', redirect: 'error',
        headers: { Authorization: `Bearer ${await this.tokens.token(KUSTO_SCOPE)}`, 'Content-Type': 'application/json; charset=utf-8', Accept: 'application/json' },
        body: JSON.stringify({ db: this.database, csl, properties: { Options: kind === 'query' ? { request_readonly: true, servertimeout: '00:00:20' } : {} } }),
        signal: AbortSignal.timeout(25_000),
      });
    } catch {
      throw new LedgerError('unavailable');
    }
    if (response.status === 401 || response.status === 403) throw new LedgerError('denied');
    if (!response.ok) {
      const detail = await response.text().catch(() => '');
      throw new LedgerError(response.status === 400 && /EntityNotFound|SEM0100|Failed to resolve table/i.test(detail) ? 'missing' : 'unavailable');
    }
    return parseResult(await response.json().catch(() => null));
  }

  async ensureReady(): Promise<void> {
    if (this.ready > this.now()) return;
    const rows = await this.run('query', `${LEDGER_TABLE} | getschema | project ColumnName, ColumnType, ColumnOrdinal | order by ColumnOrdinal asc`);
    const actual = rows.map((row) => `${row.ColumnName}:${row.ColumnType}`);
    const expected = LEDGER_COLUMNS.map(([name, type]) => `${name}:${type}`);
    if (actual.length !== expected.length || actual.some((value, index) => value !== expected[index])) throw new LedgerError('schema');
    this.ready = this.now() + 60_000;
  }

  async attempts(investigationId: string): Promise<LedgerRow[]> {
    const rows = await this.run('query', `${LEDGER_TABLE} | where InvestigationId == ${kqlString(investigationId)} | summarize arg_max(UpdatedAt, *) by InvestigationId, Attempt | order by Attempt asc | take 50 | project ${COLUMN_NAMES.join(', ')}`);
    return rows.map(rowToLedger);
  }

  async requestedRows(investigationId: string, attempt: number): Promise<{ nonce: string; updatedAt: string }[]> {
    const rows = await this.run('query', `${LEDGER_TABLE} | where InvestigationId == ${kqlString(investigationId)} and Attempt == ${Number(attempt) | 0} and Status == 'Requested' | order by UpdatedAt asc, Nonce asc | take 5 | project Nonce, UpdatedAt`);
    return rows.map((row) => {
      if (typeof row.Nonce !== 'string' || typeof row.UpdatedAt !== 'string' || !ISO.test(row.UpdatedAt)) throw new LedgerError('schema');
      return { nonce: row.Nonce, updatedAt: row.UpdatedAt };
    });
  }

  async countRequestedSince(sinceMs: number): Promise<number> {
    const seconds = Math.max(1, Math.min(7 * 86_400, Math.round((this.now() - sinceMs) / 1000)));
    const rows = await this.run('query', `${LEDGER_TABLE} | where Status == 'Requested' and UpdatedAt > ago(${seconds}s) | summarize Count=count()`);
    const count = Number(rows[0]?.Count);
    if (!Number.isInteger(count) || count < 0) throw new LedgerError('schema');
    return count;
  }

  async append(row: Omit<LedgerRow, 'updatedAt'>): Promise<void> {
    await this.run('mgmt', appendCommand(row));
  }
}
