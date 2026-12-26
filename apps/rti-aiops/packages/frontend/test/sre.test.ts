import assert from 'node:assert/strict';
import { test } from 'node:test';
import { buildInvestigationContext } from '../src/lib/sreContext.ts';
import { agentSetupCommand, gateOf, readinessChecks } from '../src/lib/sreGate.ts';
import { ledgerQuery, parseLedgerRows } from '../src/lib/sreLedger.ts';
import { describeResponse, detailText, newest, STATUS_LABEL } from '../src/lib/sreNotice.ts';
import { effectiveRecords, safeThreadLink, validateContext } from '../../functions/src/sre-contract.ts';

const NOW = Date.parse('2026-05-20T12:00:00.000Z');
const MINUTE = 60_000;
const page = (overrides = {}) => ({
  id: 123456, source: 'monitor', monitorId: 7, alertStatus: 'alert', service: 'checkout', triggeredAt: NOW - 20 * MINUTE, resolvedAt: null,
  title: 'Checkout error rate is high, call me on +1 555 0100', description: 'Free text with a secret=abc and https://evil.example',
  ...overrides,
});
const monitor = (overrides = {}) => ({ id: 7, signal: 'error_rate', windowMinutes: 10, name: 'Checkout errors', message: 'Rule message text', ...overrides });
const ids = ['A'.repeat(32), 'b'.repeat(32), 'b'.repeat(32), 'not-a-trace', 'c'.repeat(31), ...Array.from({ length: 6 }, (_, index) => String(index).repeat(32))];

test('the page context carries only ids, enums, a window and trace IDs', () => {
  const result = buildInvestigationContext(page(), monitor(), ids, NOW);
  assert.equal(result.ok, true);
  const { context } = result;
  assert.deepEqual(Object.keys(context).sort(), ['level', 'pageId', 'ruleId', 'service', 'signal', 'traceIds', 'triggeredAt', 'windowEnd', 'windowStart']);
  assert.deepEqual([context.pageId, context.ruleId, context.signal, context.level, context.service], [123456, 7, 'error_rate', 'alert', 'checkout']);
  assert.equal(context.windowStart, NOW - 30 * MINUTE);
  assert.equal(context.windowEnd, NOW, 'an open page is investigated up to now');
  assert.equal(context.traceIds.length, 5);
  assert.ok(context.traceIds.every((id) => /^[0-9a-f]{32}$/.test(id)));
  assert.ok(context.traceIds.includes('a'.repeat(32)), 'trace IDs are lowercased');
  assert.doesNotMatch(JSON.stringify(context), /Checkout|secret|evil|555|Rule message/);
  assert.equal(validateContext(context, NOW).ok, true, 'the server accepts what the UI builds');
});

test('a resolved page stops the window at resolution and never exceeds a day', () => {
  const resolved = buildInvestigationContext(page({ resolvedAt: NOW - 5 * MINUTE }), monitor(), [], NOW);
  assert.equal(resolved.ok && resolved.context.windowEnd, NOW - 5 * MINUTE);
  const long = buildInvestigationContext(page({ triggeredAt: NOW - 2 * 86_400_000 + MINUTE }), monitor({ windowMinutes: 15 }), [], NOW);
  assert.equal(long.ok && long.context.windowEnd - long.context.windowStart <= 86_400_000, true);
});

test('pages that cannot be described safely are not investigable, with a reason', () => {
  const reasons = [
    buildInvestigationContext(page({ source: 'manual' }), monitor(), [], NOW),
    buildInvestigationContext(page(), undefined, [], NOW),
    buildInvestigationContext(page(), monitor({ id: 8 }), [], NOW),
    buildInvestigationContext(page({ alertStatus: null }), monitor(), [], NOW),
    buildInvestigationContext(page({ triggeredAt: NOW - 9 * 86_400_000 }), monitor(), [], NOW),
    buildInvestigationContext(page({ service: 'https://evil.example/x' }), monitor(), [], NOW),
  ];
  for (const result of reasons) {
    assert.equal(result.ok, false);
    assert.ok(result.reason.length > 10);
  }
  assert.match(reasons[4].reason, /seven-day/);
});

test('ledger queries are built from numbers only', () => {
  const all = ledgerQuery();
  assert.match(all, /^SreAgentInvestigations \| where UpdatedAt > ago\(30d\) \| summarize arg_max\(UpdatedAt, \*\) by InvestigationId, Attempt/);
  assert.match(all, /take 200 \| project InvestigationId, Attempt, PageId/);
  const one = ledgerQuery({ pageId: 5, triggeredAt: NOW });
  assert.match(one, /PageId == 5 and PageTriggeredAt == datetime\(2026-05-20T12:00:00\.000Z\)/);
  for (const filter of [{ pageId: 1.5, triggeredAt: NOW }, { pageId: Number.NaN, triggeredAt: NOW }, { pageId: 1, triggeredAt: Number.POSITIVE_INFINITY }]) {
    assert.throws(() => ledgerQuery(filter), /Invalid ledger filter/);
  }
});

const row = (overrides = {}) => ({
  InvestigationId: 'a'.repeat(32), Attempt: 1, PageId: 5, PageTriggeredAt: '2026-05-20T11:40:00.000Z', Service: 'checkout', RuleId: 7,
  Signal: 'error_rate', Level: 'alert', WindowStart: '2026-05-20T11:10:00.000Z', WindowEnd: '2026-05-20T12:00:00.000Z', TraceIds: ['c'.repeat(32)],
  ThreadId: '', Status: 'Requested', Detail: '', Trigger: 'rti-aiops-page', RequestedBy: 'f'.repeat(32), AgentHost: 'h', ContractVersion: 'v1', Nonce: 'n',
  UpdatedAt: '2026-05-20T11:56:00.000Z', ...overrides,
});

test('stored rows are validated, and drift hides everything instead of showing partial data', () => {
  const [record] = parseLedgerRows([row({ ThreadId: 'thread-1', Status: 'Accepted', Detail: 'trigger_accepted' })]);
  assert.deepEqual([record.status, record.threadId, record.detail, record.service], ['Accepted', 'thread-1', 'trigger_accepted', 'checkout']);
  assert.equal(parseLedgerRows([]).length, 0);
  assert.equal(parseLedgerRows([row(), row({ Status: 'Done' })]), null);
  assert.equal(parseLedgerRows([row({ Signal: 'cpu' })]), null);
  assert.equal(parseLedgerRows([row({ ThreadId: '<script>' })]), null);
  assert.equal(parseLedgerRows([row({ TraceIds: 'not json' })]), null);
  assert.equal(parseLedgerRows([row({ UpdatedAt: 'yesterday' })]), null);
});

test('one record per investigation: a thread beats a newer attempt without one', () => {
  const rows = parseLedgerRows([
    row({ Attempt: 1, Status: 'Accepted', ThreadId: 'thread-1', UpdatedAt: '2026-05-20T11:50:00.000Z' }),
    row({ Attempt: 2, Status: 'Rejected', Detail: 'http_403', UpdatedAt: '2026-05-20T11:59:00.000Z' }),
    row({ InvestigationId: 'b'.repeat(32), Attempt: 1, Status: 'Ambiguous', Detail: 'timeout', UpdatedAt: '2026-05-20T11:58:00.000Z' }),
    row({ InvestigationId: 'b'.repeat(32), Attempt: 2, Status: 'Rejected', Detail: 'http_400', UpdatedAt: '2026-05-20T11:57:00.000Z' }),
  ]);
  assert.deepEqual(rows.map((item) => [item.investigationId[0], item.attempt, item.status]), [['b', 2, 'Rejected'], ['a', 1, 'Accepted']]);
  assert.deepEqual(effectiveRecords([]), []);
});

test('wording keeps accepted, completed, failed and unrecorded apart', () => {
  const record = parseLedgerRows([row({ ThreadId: 'thread-1', Status: 'Accepted' })])[0];
  assert.equal(STATUS_LABEL.Accepted.label, 'Accepted, not complete');
  assert.match(STATUS_LABEL.Accepted.hint, /does not mean finished/);
  assert.notEqual(STATUS_LABEL.Completed.label, STATUS_LABEL.Accepted.label);
  assert.equal(STATUS_LABEL.Failed.tone, 'danger');

  const started = describeResponse({ ok: true, operation: 'investigate', outcome: 'started', persisted: true, record, threadId: 'thread-1', threadUrl: 'https://sre.azure.com/t/thread-1', message: 'Accepted is not completed.' });
  assert.deepEqual([started.tone, started.threadUrl], ['success', 'https://sre.azure.com/t/thread-1']);
  const unrecorded = describeResponse({ ok: true, operation: 'investigate', outcome: 'started_unrecorded', persisted: false, record: null, threadId: 'thread-1', threadUrl: null, message: 'Ledger write failed.' });
  assert.deepEqual([unrecorded.tone, unrecorded.record], ['warning', null]);
  const confirm = describeResponse({ ok: false, code: 'confirm_required', message: 'Check the portal.', record });
  assert.deepEqual([confirm.tone, confirm.confirm === record], ['warning', true]);
  assert.equal(describeResponse({ ok: false, code: 'forbidden', message: 'No.' }).tone, 'danger');

  const drift = describeResponse({ ok: true, operation: 'refresh', record, observed: { state: 'unrecognized', fields: ['phase'] }, persisted: true, threadUrl: null });
  assert.match(drift.text, /phase/);
  assert.equal(drift.tone, 'warning');
  const gone = describeResponse({ ok: true, operation: 'refresh', record, observed: { state: 'unavailable', reason: 'not_found' }, persisted: true, threadUrl: null });
  assert.match(gone.text, /unchanged/);
  const unsaved = describeResponse({ ok: true, operation: 'refresh', record, observed: { state: 'completed' }, persisted: false, threadUrl: null });
  assert.match(unsaved.text, /could not be saved/);
  assert.equal(describeResponse({ ok: true, operation: 'refresh', record, observed: { state: 'completed' }, persisted: true, threadUrl: null }).tone, 'success');

  assert.equal(detailText('http_502'), 'The SRE Agent answered HTTP 502');
  assert.equal(detailText('anything_else'), 'Unrecognized detail code');
  assert.equal(detailText(null), null);
});

test('the newest view of an investigation wins', () => {
  const [older] = parseLedgerRows([row({ UpdatedAt: '2026-05-20T11:00:00.000Z' })]);
  const [later] = parseLedgerRows([row({ UpdatedAt: '2026-05-20T11:30:00.000Z', Status: 'Rejected' })]);
  assert.equal(newest(older, later), later);
  assert.equal(newest(later, older), later);
  assert.equal(newest(null, older), older);
  assert.equal(newest(undefined, null), null);
});

const status = (overrides = {}) => ({
  contract: 'v1', configured: true, missing: [], operatorAllowed: true, agentHost: 'h.azuresre.ai', database: 'AIops', ledger: 'ready', canRefresh: true,
  callerCredential: true, threadLinkTemplate: null, maxPerHour: 20, dataAgent: { name: 'd', state: 'found', url: null }, operationsAgent: { name: 'o', state: 'missing', url: null },
  ...overrides,
});

test('masked setup targets only validated deployment IDs and selected agent names, with review for URL changes', () => {
  const tenant = '11111111-1111-4111-8111-111111111111';
  const workspace = '22222222-2222-4222-8222-222222222222';
  const item = '33333333-3333-4333-8333-333333333333';
  const command = agentSetupCommand(['SRE_TRIGGER_URL', 'SRE_OPERATORS', 'SRE_OPERATORS'], tenant, workspace, item);
  assert.equal(command, `python scripts\\configure-aiops-agents.py --tenant-id ${tenant} --workspace-id ${workspace} --item-id ${item} --settings SRE_TRIGGER_URL SRE_TRIGGER_REVIEW_VERIFIED SRE_OPERATORS --apply`);
  assert.equal(agentSetupCommand(['SRE_OPERATORS'], tenant, workspace, ''), null);
  for (const names of [[], ['SRE_OPERATORS;echo'], ['AIOPS_MIRROR_REFRESH_OPERATORS']]) {
    assert.equal(agentSetupCommand(names, tenant, workspace, item), null);
  }
});

test('incomplete settings and denied operators do not report checks the function skipped', () => {
  const skipped = { operatorAllowed: false, callerCredential: false, canRefresh: false, ledger: 'unconfigured', agentHost: null, database: null, maxPerHour: 0 };
  const incomplete = readinessChecks(status({ ...skipped, configured: false, missing: ['SRE_TRIGGER_URL'] }));
  const denied = readinessChecks(status(skipped));
  const check = (checks, label) => checks.find((item) => item.label === label);
  assert.equal(check(incomplete, 'Rayfin secrets').ok, false);
  assert.equal(check(incomplete, 'Operator access').ok, null);
  assert.equal(check(denied, 'Operator access').ok, false);
  assert.match(check(denied, 'Operator access').detail, /not on the operator list/i);
  for (const checks of [incomplete, denied]) {
    for (const label of ['Caller credential', 'Thread API token', 'Investigation ledger', 'Agent host', 'Hourly budget']) {
      assert.equal(check(checks, label).ok, null);
      assert.match(check(checks, label).detail, /not checked/i);
    }
    assert.doesNotMatch(JSON.stringify(checks), /is on the operator list|can obtain|can read thread|0 investigations/i);
  }
});

test('token checks distinguish failed acquisition from success without claiming a thread read', () => {
  const checks = readinessChecks(status({ callerCredential: false }));
  const caller = checks.find((item) => item.label === 'Caller credential');
  const thread = checks.find((item) => item.label === 'Thread API token');
  assert.equal(caller.ok, false);
  assert.match(caller.detail, /could not obtain/i);
  assert.equal(thread.ok, true);
  assert.match(thread.detail, /token obtained/i);
  assert.doesNotMatch(thread.detail, /read thread/i);
  const failed = readinessChecks(status({ canRefresh: false })).find((item) => item.label === 'Thread API token');
  assert.equal(failed.ok, false);
  assert.match(failed.detail, /could not obtain/i);
});

test('the gate reports the first thing an operator can fix, with no unauthenticated fallback', () => {
  const base = { configured: true, connected: true, status: status(), error: null };
  assert.equal(gateOf({ ...base, configured: false }).kind, 'unavailable');
  assert.equal(gateOf({ ...base, connected: false }).kind, 'signin');
  assert.equal(gateOf({ ...base, status: null }).kind, 'loading');
  assert.deepEqual(gateOf({ ...base, status: null, error: 'down' }), { kind: 'error', message: 'down' });
  const unconfigured = gateOf({ ...base, status: status({ configured: false, missing: ['SRE_TRIGGER_URL'] }) });
  assert.deepEqual([unconfigured.kind, unconfigured.missing], ['unconfigured', ['SRE_TRIGGER_URL']]);
  const unverified = gateOf({ ...base, status: status({ configured: false, missing: ['SRE_TRIGGER_REVIEW_VERIFIED'] }) });
  assert.equal(unverified.kind, 'unconfigured');
  assert.match(unverified.message, /Review mode/);
  assert.equal(gateOf({ ...base, status: status({ operatorAllowed: false }) }).kind, 'forbidden');
  for (const ledger of ['missing', 'schema_mismatch', 'unavailable', 'unconfigured']) assert.equal(gateOf({ ...base, status: status({ ledger }) }).kind, 'ledger');
  assert.equal(gateOf(base).kind, 'ready');
});

test('thread links are built only from trusted https hosts', () => {
  assert.equal(safeThreadLink('https://sre.azure.com/agents/x/threads/{threadId}', 'thread-1'), 'https://sre.azure.com/agents/x/threads/thread-1');
  assert.equal(safeThreadLink('https://a.eastus2.azuresre.ai/t/{threadId}', 'thread-1'), 'https://a.eastus2.azuresre.ai/t/thread-1');
  for (const template of [null, 'https://evil.example/{threadId}', 'http://sre.azure.com/{threadId}', 'https://sre.azure.com/none', 'https://sre.azure.com.evil.example/{threadId}', 'javascript:alert({threadId})', 'https://u:p@sre.azure.com/{threadId}']) {
    assert.equal(safeThreadLink(template, 'thread-1'), null, String(template));
  }
  assert.equal(safeThreadLink('https://sre.azure.com/{threadId}', '../x'), null);
});
