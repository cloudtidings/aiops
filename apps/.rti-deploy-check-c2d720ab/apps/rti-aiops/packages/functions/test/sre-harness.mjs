import { LedgerError } from '../dist/rti-aiops/packages/functions/src/sre-ledger.js';

export const GUIDS = {
  tenant: '11111111-1111-4111-8111-111111111111',
  caller: '22222222-2222-4222-8222-222222222222',
  ledger: '33333333-3333-4333-8333-333333333333',
  workspace: '44444444-4444-4444-8444-444444444444',
  dataAgent: '55555555-5555-4555-8555-555555555555',
  opsAgent: '66666666-6666-4666-8666-666666666666',
};

export const SECRETS = {
  SRE_TENANT_ID: GUIDS.tenant,
  SRE_CALLER_CLIENT_ID: GUIDS.caller,
  SRE_CALLER_CLIENT_SECRET: 'caller-secret-fixture-value',
  SRE_TRIGGER_URL: 'https://sre-fixture--abc123.eastus2.azuresre.ai/api/v1/httptriggers/trigger/trigger-fixture',
  SRE_TRIGGER_REVIEW_VERIFIED: 'review-verified:sre-fixture--abc123.eastus2.azuresre.ai:trigger-fixture',
  SRE_OPERATORS: 'operator@fixture.test, @ops.fixture.test',
  SRE_LEDGER_CLIENT_ID: GUIDS.ledger,
  SRE_LEDGER_CLIENT_SECRET: 'ledger-secret-fixture-value',
  AIOPS_KQL_QUERY_URI: 'https://fixture-eventhouse.z0.kusto.fabric.microsoft.com',
  AIOPS_KQL_DATABASE: 'AIops',
  SRE_THREAD_LINK_TEMPLATE: 'https://sre.azure.com/agents/fixture/threads/{threadId}',
};

export const NOW = Date.parse('2026-05-20T12:00:00.000Z');

export function secretReader(values = SECRETS) {
  return (name) => values[name];
}

export function validContext(overrides = {}) {
  return {
    pageId: 123456, triggeredAt: NOW - 10 * 60_000, service: 'checkout', ruleId: 7, signal: 'error_rate', level: 'alert',
    windowStart: NOW - 70 * 60_000, windowEnd: NOW - 5 * 60_000, traceIds: ['a'.repeat(32), 'b'.repeat(32)],
    ...overrides,
  };
}

export const investigate = (context = validContext(), confirmAttempt) =>
  JSON.stringify({ operation: 'investigate', context, ...(confirmAttempt === undefined ? {} : { confirmAttempt }) });

export function clock(start = NOW) {
  let value = start;
  return { now: () => value, advance(ms) { value += ms; } };
}

export function json(body, status = 200, headers = {}) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } });
}

/** Append-only in-memory ledger with the same newest-revision semantics as the Kusto implementation. */
export function memoryLedger(time) {
  const ledger = {
    rows: [],
    appends: [],
    readError: null,
    readyError: null,
    appendError: null,
    raceRows: null,
    count: null,
    async ensureReady() {
      if (ledger.readyError) throw ledger.readyError;
    },
    async attempts(id) {
      if (ledger.readError) throw ledger.readError;
      const latest = new Map();
      for (const row of ledger.rows) if (row.investigationId === id) latest.set(row.attempt, row);
      return [...latest.entries()].sort(([a], [b]) => a - b).map(([, row]) => ({ ...row }));
    },
    async requestedRows(id, attempt) {
      if (ledger.raceRows) return ledger.raceRows;
      return ledger.rows.filter((row) => row.investigationId === id && row.attempt === attempt && row.status === 'Requested')
        .map((row) => ({ nonce: row.nonce, updatedAt: row.updatedAt })).sort((a, b) => a.updatedAt.localeCompare(b.updatedAt) || a.nonce.localeCompare(b.nonce));
    },
    async countRequestedSince() {
      return ledger.count ?? ledger.rows.filter((row) => row.status === 'Requested').length;
    },
    async append(row) {
      ledger.appends.push(row.status);
      if (ledger.appendError?.(row)) throw new LedgerError('unavailable');
      time.advance(1000);
      ledger.rows.push({ ...row, updatedAt: new Date(time.now()).toISOString() });
    },
  };
  return ledger;
}

/**
 * Scriptable network. Every call is recorded; secrets and tokens are only ever
 * visible in `calls`, so tests can prove they never reach a response.
 */
export function network(handlers = {}) {
  const calls = [];
  const fetcher = async (url, init = {}) => {
    const target = String(url);
    const call = { url: target, method: init.method ?? 'GET', headers: init.headers ?? {}, body: init.body === undefined ? undefined : String(init.body) };
    calls.push(call);
    if (target.startsWith('https://login.microsoftonline.com/')) {
      const form = new URLSearchParams(call.body);
      call.scope = form.get('scope');
      call.clientId = form.get('client_id');
      return handlers.token ? handlers.token(call) : json({ access_token: `token-for-${call.scope}-${call.clientId}-padding`, expires_in: 3600 });
    }
    if (target.includes('/api/v1/httptriggers/trigger/')) return handlers.trigger ? handlers.trigger(call) : json({ message: 'ok', threadId: 'thread-1', success: true }, 202);
    if (target.includes('/api/v1/threads/')) return handlers.thread ? handlers.thread(call) : json({ status: 'Running' });
    if (target.startsWith('https://api.fabric.microsoft.com/v1/workspaces/')) return handlers.fabric ? handlers.fabric(call) : json({ value: [] });
    throw new Error(`Unexpected request ${target}`);
  };
  return { calls, fetcher, count: (needle) => calls.filter((call) => call.url.includes(needle)).length };
}
