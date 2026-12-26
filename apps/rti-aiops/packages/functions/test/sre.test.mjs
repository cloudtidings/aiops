import assert from 'node:assert/strict';
import test from 'node:test';
import { SreAgentService, IN_FLIGHT_MS, investigationIdFor } from '../dist/rti-aiops/packages/functions/src/sre-service.js';
import { LedgerError } from '../dist/rti-aiops/packages/functions/src/sre-ledger.js';
import { GUIDS, NOW, SECRETS, clock, investigate, json, memoryLedger, network, secretReader, validContext } from './sre-harness.mjs';

function setup({ secrets = SECRETS, email = 'operator@fixture.test', handlers = {}, userId = 'user-a', workspaceId = GUIDS.workspace } = {}) {
  const time = clock();
  const ledger = memoryLedger(time);
  const net = network(handlers);
  let sequence = 0;
  const service = (overrides = {}) => new SreAgentService({
    readSecret: secretReader(secrets), userId, email, workspaceId, fabricToken: () => 'fabric-fixture-token-value',
    fetcher: net.fetcher, now: time.now, nonce: () => `nonce-${++sequence}`, ledger, ...overrides,
  });
  return { time, ledger, net, service, call: (raw, overrides) => service(overrides).handle(raw) };
}

const status = JSON.stringify({ operation: 'status' });
const triggerCalls = (net) => net.calls.filter((call) => call.url.includes('/httptriggers/'));

test('Data Agent lookup works without SRE setup and does not accept a workspace, prompt or item override', async () => {
  const request = JSON.stringify({ operation: 'dataAgentLink' });
  const item = { id: GUIDS.dataAgent, type: 'DataAgent', displayName: 'logs-agent', workspaceId: GUIDS.workspace };
  const run = setup({ secrets: { AIOPS_DATA_AGENT_NAME: item.displayName }, handlers: { fabric: () => json({ value: [item] }) } });
  assert.equal((await run.call(request, { userId: '' })).code, 'forbidden');
  for (const field of ['workspaceId', 'question', 'name']) {
    assert.equal((await run.call(JSON.stringify({ operation: 'dataAgentLink', [field]: 'other' }))).code, 'invalid_request');
  }
  const result = await run.call(request);
  assert.equal(result.link.url, `https://app.fabric.microsoft.com/groups/${GUIDS.workspace}/aiskills/${GUIDS.dataAgent}`);
  assert.deepEqual(run.net.calls.map(({ method, url }) => [method, url]), [
    ['GET', `https://api.fabric.microsoft.com/v1/workspaces/${GUIDS.workspace}/items?type=DataAgent`],
  ]);
  assert.equal((await setup({ secrets: {} }).call(request)).link.state, 'missing');
  assert.equal(run.ledger.appends.length, 0);
});

test('an unconfigured integration reports secret names only and never starts anything', async () => {
  const { call, net } = setup({ secrets: { SRE_TENANT_ID: SECRETS.SRE_TENANT_ID, SRE_TRIGGER_URL: 'http://not-allowed.example/x' } });
  const report = await call(status);
  assert.equal(report.ok, true);
  assert.equal(report.status.configured, false);
  assert.ok(report.status.missing.includes('SRE_CALLER_CLIENT_SECRET'));
  assert.ok(report.status.missing.includes('SRE_TRIGGER_URL'), 'an invalid value is reported by name');
  assert.doesNotMatch(JSON.stringify(report), /not-allowed|caller-secret/);
  const refused = await call(investigate());
  assert.deepEqual([refused.ok, refused.code], [false, 'not_configured']);
  assert.equal(net.calls.length, 0);
});

test('the trigger caller cannot also be the investigation ledger writer', async () => {
  const shared = 'abcdef01-2222-4333-8444-555555555555';
  const run = setup({ secrets: { ...SECRETS, SRE_CALLER_CLIENT_ID: shared, SRE_LEDGER_CLIENT_ID: shared.toUpperCase() } });
  const report = (await run.call(status)).status;
  assert.equal(report.configured, false);
  assert.deepEqual(report.missing, ['SRE_CALLER_CLIENT_ID', 'SRE_LEDGER_CLIENT_ID']);
  assert.equal((await run.call(investigate())).code, 'not_configured');
  assert.equal(run.net.calls.length, 0);
  assert.equal(run.ledger.appends.length, 0);
});

test('nothing is posted to a trigger whose Review mode has not been attested for that host and trigger', async () => {
  const { SRE_TRIGGER_REVIEW_VERIFIED: _omitted, ...without } = SECRETS;
  const cases = {
    missing: without,
    'another trigger': { ...SECRETS, SRE_TRIGGER_REVIEW_VERIFIED: 'review-verified:sre-fixture--abc123.eastus2.azuresre.ai:another-trigger' },
    'legacy id-only value': { ...SECRETS, SRE_TRIGGER_REVIEW_VERIFIED: 'review-verified:trigger-fixture' },
    'agent host changed, trigger id unchanged': { ...SECRETS, SRE_TRIGGER_URL: 'https://sre-other--def456.eastus2.azuresre.ai/api/v1/httptriggers/trigger/trigger-fixture' },
  };
  for (const [label, secrets] of Object.entries(cases)) {
    const run = setup({ secrets });
    const report = await run.call(status);
    assert.equal(report.status.configured, false, label);
    assert.deepEqual(report.status.missing, ['SRE_TRIGGER_REVIEW_VERIFIED'], label);
    assert.equal(report.status.agentHost, null, label);
    for (const raw of [investigate(), investigate(validContext(), 1), JSON.stringify({ operation: 'refresh', investigationId: 'f'.repeat(32) }),
      JSON.stringify({ operation: 'record', investigationId: 'f'.repeat(32), threadId: 'thread-1' })]) {
      const refused = await run.call(raw);
      assert.deepEqual([refused.ok, refused.code], [false, 'not_configured'], label);
    }
    assert.equal(run.net.calls.length, 0, `${label}: no trigger, token or thread call`);
    assert.equal(run.ledger.appends.length, 0, label);
  }
  const attested = setup();
  assert.equal((await attested.call(investigate())).ok, true, 'the matching host and trigger attestation does post');
  assert.equal(triggerCalls(attested.net).length, 1);
});

test('only configured operators can use the integration, and others learn nothing about it', async () => {
  const stranger = setup({ email: 'stranger@elsewhere.test' });
  const denied = await stranger.call(investigate());
  assert.deepEqual([denied.ok, denied.code], [false, 'forbidden']);
  const view = await stranger.call(status);
  assert.equal(view.status.operatorAllowed, false);
  assert.equal(view.status.agentHost, null);
  assert.equal(view.status.database, null);
  const anonymous = setup({ email: null });
  assert.equal((await anonymous.call(investigate())).code, 'forbidden');
  const byDomain = setup({ email: 'Someone@OPS.fixture.test' });
  assert.equal((await byDomain.call(investigate())).ok, true);
  const lookalike = setup({ email: 'someone@evilops.fixture.test' });
  assert.equal((await lookalike.call(investigate())).code, 'forbidden');
  assert.equal(triggerCalls(stranger.net).length + triggerCalls(anonymous.net).length + triggerCalls(lookalike.net).length, 0);
});

test('the context is validated against a strict allow list before anything is sent', async () => {
  const { call, net, ledger } = setup();
  const bad = [
    ['unknown field', { ...validContext(), ruleName: 'Checkout errors' }],
    ['url as service', validContext({ service: 'https://evil.example/x' })],
    ['double slash', validContext({ service: 'a//b' })],
    ['spaces in service', validContext({ service: 'checkout api' })],
    ['quote in service', validContext({ service: "x' | drop" })],
    ['non hex trace', validContext({ traceIds: ['not-a-trace-id'] })],
    ['too many traces', validContext({ traceIds: Array.from({ length: 6 }, (_, i) => String(i).repeat(32)) })],
    ['window too long', validContext({ windowStart: NOW - 3 * 86_400_000, windowEnd: NOW })],
    ['window in the future', validContext({ windowStart: NOW + 3_600_000, windowEnd: NOW + 7_200_000 })],
    ['window before the history', validContext({ windowStart: NOW - 9 * 86_400_000, windowEnd: NOW - 9 * 86_400_000 + 60_000 })],
    ['reversed window', validContext({ windowStart: NOW - 60_000, windowEnd: NOW - 120_000 })],
    ['unknown signal', validContext({ signal: 'cpu' })],
    ['fractional page', validContext({ pageId: 1.5 })],
    ['text rule id', validContext({ ruleId: '7' })],
  ];
  for (const [name, context] of bad) {
    const result = await call(investigate(context));
    assert.deepEqual([name, result.ok, result.code], [name, false, 'invalid_request']);
  }
  for (const raw of ['{', '[]', JSON.stringify({ operation: 'delete' }), JSON.stringify({ operation: 'refresh', investigationId: 'x' }), 'x'.repeat(5000), 42]) {
    assert.equal((await call(raw)).code, 'invalid_request');
  }
  assert.equal(net.calls.length, 0);
  assert.equal(ledger.appends.length, 0);
});

test('an accepted trigger is recorded as Accepted, not Completed, and sends only bounded context', async () => {
  const { call, net, ledger } = setup();
  const result = await call(investigate());
  assert.equal(result.ok, true);
  assert.equal(result.outcome, 'started');
  assert.equal(result.persisted, true);
  assert.equal(result.record.status, 'Accepted');
  assert.equal(result.threadId, 'thread-1');
  assert.equal(result.threadUrl, 'https://sre.azure.com/agents/fixture/threads/thread-1');
  assert.deepEqual(ledger.appends, ['Requested', 'Accepted']);
  assert.ok(ledger.rows.every((row) => row.triggerName === 'aiops-http-trigger'));

  const [trigger] = triggerCalls(net);
  assert.equal(triggerCalls(net).length, 1);
  assert.equal(trigger.method, 'POST');
  assert.equal(trigger.url, SECRETS.SRE_TRIGGER_URL);
  assert.match(trigger.headers.Authorization, /^Bearer token-for-https:\/\/management\.azure\.com\/\.default-/);
  const payload = JSON.parse(trigger.body);
  assert.equal(payload.mode, 'review-only');
  assert.deepEqual(payload.evidence.traceIds, ['a'.repeat(32), 'b'.repeat(32)]);
  assert.deepEqual(Object.keys(payload).sort(), ['attempt', 'evidence', 'investigationId', 'mode', 'note', 'page', 'schema', 'scope', 'sources']);
  assert.doesNotMatch(trigger.body, /secret|token|operator@|user-a|password/i);

  const logins = net.calls.filter((item) => item.url.includes('login.microsoftonline.com'));
  assert.deepEqual([...new Set(logins.map((item) => item.clientId))], [GUIDS.caller]);
  assert.ok(!JSON.stringify(result).includes('token-for'), 'tokens never leave the function');
});

test('a trigger name labels the attempt without changing its destination or relabeling later revisions', async () => {
  const run = setup({ secrets: { ...SECRETS, SRE_TRIGGER_NAME: 'existing-review' } });
  const started = await run.call(investigate());
  assert.equal(triggerCalls(run.net)[0].url, SECRETS.SRE_TRIGGER_URL);
  const refresh = JSON.stringify({ operation: 'refresh', investigationId: started.record.investigationId });
  const updated = await run.call(refresh, { readSecret: secretReader() });
  assert.equal(updated.record.status, 'Running');
  assert.deepEqual(run.ledger.rows.map((row) => row.triggerName), ['existing-review', 'existing-review', 'existing-review']);
  assert.doesNotMatch(JSON.stringify([started, updated]), /existing-review|trigger-fixture/);
});

test('requests for the same page never create a second thread', async () => {
  const { call, net } = setup();
  assert.equal((await call(investigate())).outcome, 'started');
  const again = await call(investigate(validContext({ windowEnd: NOW + 60_000 })));
  assert.equal(again.outcome, 'existing');
  assert.equal(again.record.threadId, 'thread-1');
  assert.equal(triggerCalls(net).length, 1);
  const other = await call(investigate(validContext({ pageId: 999 })));
  assert.equal(other.outcome, 'started');
  assert.equal(triggerCalls(net).length, 2);
});

test('an ambiguous outcome is never retried automatically and needs an explicit confirmation of that attempt', async () => {
  let mode = 'error';
  const { call, net, ledger } = setup({ handlers: { trigger: () => mode === 'error' ? json({}, 502) : json({ success: true, threadId: 'thread-2' }, 202) } });
  const first = await call(investigate());
  assert.deepEqual([first.outcome, first.persisted, first.record.status, first.record.detail], ['unconfirmed', true, 'Ambiguous', 'http_502']);
  assert.equal(triggerCalls(net).length, 1);

  mode = 'ok';
  const blind = await call(investigate());
  assert.deepEqual([blind.ok, blind.code, blind.record.attempt], [false, 'confirm_required', 1]);
  const wrong = await call(investigate(validContext(), 7));
  assert.equal(wrong.code, 'confirm_required');
  assert.equal(triggerCalls(net).length, 1, 'nothing was sent without confirmation');

  const confirmed = await call(investigate(validContext(), 1));
  assert.deepEqual([confirmed.outcome, confirmed.record.attempt, confirmed.record.status], ['started', 2, 'Accepted']);
  assert.equal(triggerCalls(net).length, 2);
  assert.equal(ledger.rows.filter((row) => row.status === 'Ambiguous').length, 1);
});

test('network timeouts and malformed acceptances are ambiguous, never retried', async () => {
  const timeout = setup({ handlers: { trigger: () => { throw Object.assign(new Error('aborted'), { name: 'TimeoutError' }); } } });
  const a = await timeout.call(investigate());
  assert.deepEqual([a.outcome, a.record.detail], ['unconfirmed', 'timeout']);
  assert.equal(triggerCalls(timeout.net).length, 1);

  for (const body of [{ success: true }, { success: true, threadId: '../escape' }, 'not json at all']) {
    const run = setup({ handlers: { trigger: () => body === 'not json at all' ? new Response('<html>', { status: 202 }) : json(body, 202) } });
    const result = await run.call(investigate());
    assert.deepEqual([result.outcome, result.record.status, result.record.detail], ['unconfirmed', 'Ambiguous', 'malformed_response']);
    assert.equal(triggerCalls(run.net).length, 1);
  }
  const unexpected = setup({ handlers: { trigger: () => json({}, 200) } });
  assert.equal((await unexpected.call(investigate())).record.status, 'Ambiguous');
});

test('definitive refusals are recorded as Rejected and may be retried explicitly', async () => {
  for (const status of [400, 401, 403, 404, 405, 415, 422, 429]) {
    const run = setup({ handlers: { trigger: () => json({ error: 'secret detail' }, status) } });
    const result = await run.call(investigate());
    assert.deepEqual([result.outcome, result.record.status, result.record.detail, result.threadId], ['rejected', 'Rejected', `http_${status}`, null]);
    assert.doesNotMatch(JSON.stringify(result), /secret detail/);
  }
  let fail = true;
  const run = setup({ handlers: { trigger: () => fail ? json({}, 403) : json({ success: true, threadId: 'thread-9' }, 202) } });
  assert.equal((await run.call(investigate())).outcome, 'rejected');
  fail = false;
  const retried = await run.call(investigate());
  assert.deepEqual([retried.outcome, retried.record.attempt], ['started', 2]);

  const refused = setup({ handlers: { trigger: () => json({ success: false, message: 'denied' }, 202) } });
  assert.equal((await refused.call(investigate())).record.detail, 'trigger_refused');
  const redirect = setup({ handlers: { trigger: () => new Response(null, { status: 307, headers: { Location: 'https://elsewhere.example/' } }) } });
  assert.equal((await redirect.call(investigate())).record.detail, 'redirect');
  const noToken = setup({ handlers: { token: () => json({ error: 'invalid_client' }, 401) } });
  const unsent = await noToken.call(investigate());
  assert.deepEqual([unsent.outcome, unsent.record.detail], ['rejected', 'caller_token']);
  assert.equal(triggerCalls(noToken.net).length, 0, 'no unauthenticated fallback');
});

test('a ledger write failure after acceptance is reported as unrecorded with the thread', async () => {
  const run = setup();
  run.ledger.appendError = (row) => row.status === 'Accepted';
  const result = await run.call(investigate());
  assert.deepEqual([result.outcome, result.persisted, result.record, result.threadId], ['started_unrecorded', false, null, 'thread-1']);
  assert.match(result.message, /Link thread/);
  assert.equal(triggerCalls(run.net).length, 1);
  assert.equal(run.ledger.appends.filter((item) => item === 'Accepted').length, 3, 'the idempotent write is retried');

  const stale = await run.call(investigate());
  assert.equal(stale.code, 'in_progress', 'the dangling Requested row blocks a blind second request');
  run.time.advance(IN_FLIGHT_MS + 1000);
  const afterwards = await run.call(investigate());
  assert.deepEqual([afterwards.code, triggerCalls(run.net).length], ['confirm_required', 1]);
});

test('the ledger fails closed: no ledger, no request', async () => {
  const unreadable = setup();
  unreadable.ledger.readError = new LedgerError('unavailable');
  assert.equal((await unreadable.call(investigate())).code, 'ledger_unavailable');
  const drift = setup();
  drift.ledger.readyError = new LedgerError('schema');
  assert.equal((await drift.call(investigate())).code, 'ledger_schema');
  const missing = setup();
  missing.ledger.readyError = new LedgerError('missing');
  const absent = await missing.call(investigate());
  assert.deepEqual([absent.code, /fabric\/sre-agent\.kql/.test(absent.message)], ['ledger_unavailable', true]);
  const writeDenied = setup();
  writeDenied.ledger.appendError = () => true;
  assert.equal((await writeDenied.call(investigate())).code, 'ledger_unavailable');
  for (const run of [unreadable, drift, missing, writeDenied]) assert.equal(triggerCalls(run.net).length, 0);
});

test('concurrent requests are resolved by the ledger so only one reaches the agent', async () => {
  const run = setup();
  run.ledger.raceRows = [{ nonce: 'someone-else', updatedAt: '2026-05-20T11:59:59.000Z' }, { nonce: 'nonce-1', updatedAt: '2026-05-20T12:00:01.000Z' }];
  const lost = await run.call(investigate());
  assert.deepEqual([lost.ok, lost.code], [false, 'in_progress']);
  assert.equal(triggerCalls(run.net).length, 0);

  const fresh = setup();
  assert.equal((await fresh.call(investigate())).outcome, 'started');
  const pending = setup();
  await pending.ledger.append({ ...(await seedRow(pending)), status: 'Requested', detail: null, threadId: null });
  assert.equal((await pending.call(investigate())).code, 'in_progress');
  pending.time.advance(IN_FLIGHT_MS + 5000);
  const stale = await pending.call(investigate());
  assert.deepEqual([stale.code, stale.record.attempt], ['confirm_required', 1]);
  assert.equal(triggerCalls(pending.net).length, 0);
});

async function seedRow(run, context = validContext()) {
  return {
    investigationId: investigationIdFor(SECRETS.SRE_TENANT_ID, 'https://sre-fixture--abc123.eastus2.azuresre.ai', context), attempt: 1,
    pageId: context.pageId, pageTriggeredAt: new Date(context.triggeredAt).toISOString(), service: context.service, ruleId: context.ruleId,
    signal: context.signal, level: context.level, windowStart: new Date(context.windowStart).toISOString(), windowEnd: new Date(context.windowEnd).toISOString(),
    traceIds: context.traceIds, requestedBy: 'someone', nonce: 'seed', agentHost: 'sre-fixture--abc123.eastus2.azuresre.ai', status: 'Requested', detail: null, threadId: null,
  };
}

test('the hourly budget stops requests before anything is sent', async () => {
  const run = setup({ secrets: { ...SECRETS, SRE_MAX_INVESTIGATIONS_PER_HOUR: '3' } });
  run.ledger.count = 3;
  const limited = await run.call(investigate());
  assert.deepEqual([limited.ok, limited.code], [false, 'rate_limited']);
  assert.match(limited.message, /3 investigations/);
  assert.equal(triggerCalls(run.net).length, 0);
  const invalid = setup({ secrets: { ...SECRETS, SRE_MAX_INVESTIGATIONS_PER_HOUR: '9999' } });
  assert.equal((await invalid.call(status)).status.configured, false);
});

async function accepted(run) {
  const result = await run.call(investigate());
  assert.equal(result.outcome, 'started');
  return result.record.investigationId;
}

test('refresh reads the thread with the data plane token and appends only real changes', async () => {
  let thread = { status: 'InProgress', title: 'ignored' };
  const run = setup({ handlers: { thread: () => json(thread) } });
  const id = await accepted(run);
  const refresh = JSON.stringify({ operation: 'refresh', investigationId: id });

  const running = await run.call(refresh);
  assert.deepEqual([running.record.status, running.observed.state, running.persisted], ['Running', 'running', true]);
  const read = run.net.calls.find((item) => item.url.includes('/api/v1/threads/'));
  assert.equal(read.url, 'https://sre-fixture--abc123.eastus2.azuresre.ai/api/v1/threads/thread-1');
  assert.match(read.headers.Authorization, /^Bearer token-for-https:\/\/azuresre\.dev\/\.default-/);

  const writes = run.ledger.rows.length;
  assert.equal((await run.call(refresh)).record.status, 'Running');
  assert.equal(run.ledger.rows.length, writes, 'an unchanged state appends nothing');

  thread = { status: 'Completed' };
  assert.equal((await run.call(refresh)).record.status, 'Completed');
  thread = { status: 'Failed' };
  assert.equal((await run.call(refresh)).record.status, 'Failed');
});

test('schema drift in the thread response is reported explicitly and never mistaken for completion', async () => {
  let thread = { phase: 'Done', result: { text: 'sensitive analysis' } };
  const run = setup({ handlers: { thread: () => json(thread) } });
  const id = await accepted(run);
  const refresh = JSON.stringify({ operation: 'refresh', investigationId: id });
  const drift = await run.call(refresh);
  assert.deepEqual([drift.record.status, drift.observed.state, drift.record.detail], ['Unrecognized', 'unrecognized', 'thread_state_unrecognized']);
  assert.deepEqual(drift.observed.fields, ['phase', 'result']);
  assert.doesNotMatch(JSON.stringify(drift), /sensitive analysis/);

  thread = { status: 'Completed' };
  assert.equal((await run.call(refresh)).record.status, 'Completed');
  thread = { phase: 'Done' };
  assert.equal((await run.call(refresh)).record.status, 'Completed', 'a terminal state is not downgraded by an unreadable response');
  thread = { status: 'Completed', state: 'Failed' };
  const conflicting = setup({ handlers: { thread: () => json(thread) } });
  const conflictId = await accepted(conflicting);
  assert.equal((await conflicting.call(JSON.stringify({ operation: 'refresh', investigationId: conflictId }))).observed.state, 'unrecognized');
});

test('refresh failures leave the ledger untouched and say why', async () => {
  for (const [status, reason] of [[404, 'not_found'], [401, 'unauthorized'], [403, 'unauthorized'], [503, 'http_error']]) {
    const run = setup({ handlers: { thread: () => json({}, status) } });
    const id = await accepted(run);
    const before = run.ledger.rows.length;
    const result = await run.call(JSON.stringify({ operation: 'refresh', investigationId: id }));
    assert.deepEqual([result.observed, result.record.status], [{ state: 'unavailable', reason }, 'Accepted']);
    assert.equal(run.ledger.rows.length, before);
  }
  const timeout = setup({ handlers: { thread: () => { throw Object.assign(new Error('x'), { name: 'TimeoutError' }); } } });
  const id = await accepted(timeout);
  assert.equal((await timeout.call(JSON.stringify({ operation: 'refresh', investigationId: id }))).observed.reason, 'timeout');
  const invalid = setup({ handlers: { thread: () => new Response('nope', { status: 200 }) } });
  const invalidId = await accepted(invalid);
  assert.equal((await invalid.call(JSON.stringify({ operation: 'refresh', investigationId: invalidId }))).observed.reason, 'invalid_response');
  const missing = await timeout.call(JSON.stringify({ operation: 'refresh', investigationId: 'f'.repeat(32) }));
  assert.deepEqual([missing.ok, missing.code], [false, 'not_found']);
  const failed = setup({ handlers: { thread: () => json({ status: 'Completed' }) } });
  const failedId = await accepted(failed);
  failed.ledger.appendError = (row) => row.status === 'Completed';
  const unrecorded = await failed.call(JSON.stringify({ operation: 'refresh', investigationId: failedId }));
  assert.deepEqual([unrecorded.observed.state, unrecorded.persisted, unrecorded.record.status], ['completed', false, 'Accepted']);
});

test('an unconfirmed request can be linked to a thread by the same operator only after the agent confirms it exists', async () => {
  let thread = () => json({ status: 'Running' });
  const run = setup({ handlers: { trigger: () => json({}, 500), thread: () => thread() } });
  const first = await run.call(investigate());
  const id = first.record.investigationId;
  const link = JSON.stringify({ operation: 'record', investigationId: id, threadId: 'thread-found' });

  const other = await run.call(link, { userId: 'user-b' });
  assert.deepEqual([other.ok, other.code], [false, 'forbidden']);
  thread = () => json({}, 404);
  const absent = await run.call(link);
  assert.deepEqual([absent.ok, absent.code], [false, 'agent_unavailable']);
  assert.equal(run.ledger.rows.at(-1).status, 'Ambiguous');

  thread = () => json({ status: 'Running' });
  const linked = await run.call(link);
  assert.deepEqual([linked.ok, linked.persisted, linked.record.status, linked.record.threadId, linked.record.detail], [true, true, 'Running', 'thread-found', 'operator_linked']);
  const twice = await run.call(JSON.stringify({ operation: 'record', investigationId: id, threadId: 'thread-other' }));
  assert.equal(twice.code, 'invalid_request');
  assert.equal((await run.call(investigate())).outcome, 'existing');
  assert.equal((await run.call(JSON.stringify({ operation: 'record', investigationId: 'e'.repeat(32), threadId: 'thread-x' }))).code, 'not_found');
});

test('status reports readiness, native agent links and every failure mode distinctly', async () => {
  const items = (type) => type === 'DataAgent' ? [{ id: GUIDS.dataAgent, displayName: 'aiops-dataagent', type }, { id: GUIDS.opsAgent, displayName: 'other', type }] : [];
  const run = setup({ handlers: { fabric: (call) => json({ value: items(new URL(call.url).searchParams.get('type')) }) } });
  const report = (await run.call(status)).status;
  assert.deepEqual([report.configured, report.operatorAllowed, report.ledger, report.callerCredential, report.canRefresh], [true, true, 'ready', true, true]);
  assert.equal(report.agentHost, 'sre-fixture--abc123.eastus2.azuresre.ai');
  assert.equal(report.database, 'AIops');
  assert.equal(report.dataAgent.url, `https://app.fabric.microsoft.com/groups/${GUIDS.workspace}/aiskills/${GUIDS.dataAgent}`);
  assert.deepEqual([report.operationsAgent.state, report.operationsAgent.url], ['missing', null]);
  assert.doesNotMatch(JSON.stringify(report), /httptriggers|trigger-fixture|secret/);

  const broken = setup({ handlers: { fabric: () => json({}, 500), token: () => json({}, 401) } });
  broken.ledger.readyError = new LedgerError('schema');
  const failing = (await broken.call(status)).status;
  assert.deepEqual([failing.ledger, failing.callerCredential, failing.canRefresh, failing.dataAgent.state], ['schema_mismatch', false, false, 'unavailable']);
  for (const [kind, state] of [['missing', 'missing'], ['unavailable', 'unavailable'], ['denied', 'unavailable']]) {
    const other = setup();
    other.ledger.readyError = new LedgerError(kind);
    assert.equal((await other.call(status)).status.ledger, state);
  }
  const duplicate = setup({ handlers: { fabric: () => json({ value: [{ id: GUIDS.dataAgent, displayName: 'aiops-dataagent', type: 'DataAgent' }, { id: GUIDS.opsAgent, displayName: 'aiops-dataagent', type: 'DataAgent' }] }) } });
  assert.equal((await duplicate.call(status)).status.dataAgent.state, 'unavailable', 'an ambiguous name never produces a link');
});

test('the installer check binds the active item and requires both caller tokens and a ready ledger without invoking the trigger', async () => {
  const appId = '77777777-7777-4777-8777-777777777777';
  const run = setup();
  const check = async (service, item = appId) => (await service.call(status, { appId: item })).status.setupCheck;
  // This fixture is also checked by the Python installer tests.
  assert.equal(await check(run), '1779278400-ec275dc259655897');
  assert.notEqual(await check(run, GUIDS.opsAgent), await check(run));
  assert.equal(await check(run, ''), undefined);
  assert.equal(await check(setup({ email: 'other@fixture.test' })), undefined);
  for (const missingScope of ['https://management.azure.com/.default', 'https://azuresre.dev/.default']) {
    const denied = setup({ handlers: { token: ({ scope }) => scope === missingScope
      ? json({}, 401) : json({ access_token: 'token-for-fixture-only', expires_in: 3600 }) } });
    assert.equal(await check(denied), undefined);
  }
  run.ledger.readyError = new LedgerError('missing');
  assert.equal(await check(run), undefined);
  assert.equal(triggerCalls(run.net).length, 0);
  assert.equal(run.ledger.appends.length, 0);
});

test('agent links require a complete listing, including continuation URI pages and the original type filter', async () => {
  const agent = { id: GUIDS.dataAgent, displayName: 'aiops-dataagent', type: 'DataAgent' };
  const run = setup({ handlers: { fabric: ({ url }) => {
    const { searchParams, origin, pathname } = new URL(url);
    if (searchParams.get('type') !== agent.type) return json({ value: [] });
    if (searchParams.get('continuationToken') === 'a+/=') return json({ value: [agent] });
    return json({ value: [], continuationUri: `${origin}${pathname}?continuationToken=a%2B%2F%3D` });
  } } });
  assert.equal((await run.call(status)).status.dataAgent.state, 'found');
  assert.equal(run.net.count('items?type=DataAgent'), 2);

  let page = 0;
  const truncated = setup({ handlers: { fabric: ({ url }) => url.includes('type=DataAgent')
    ? json({ value: page === 0 ? [agent] : [], continuationToken: `next-${++page}` }) : json({ value: [] }) } });
  const report = (await truncated.call(status)).status;
  assert.deepEqual([report.dataAgent.state, report.dataAgent.url], ['unavailable', null]);
  assert.equal(page, 10);

  for (const value of [[{ type: 'DataAgent' }], [{ ...agent, workspaceId: GUIDS.opsAgent }]]) {
    const invalid = setup({ handlers: { fabric: () => json({ value }) } });
    const { dataAgent } = (await invalid.call(status)).status;
    assert.deepEqual([dataAgent.state, dataAgent.url], ['unavailable', null]);
  }
});

test('unexpected failures are sanitized', async () => {
  const run = setup();
  run.ledger.ensureReady = async () => { throw new Error('boom token=abc123 secret'); };
  const result = await run.call(investigate());
  assert.deepEqual([result.ok, result.code], [false, 'ledger_unavailable']);
  const crash = setup({ secrets: SECRETS });
  crash.ledger.attempts = async () => { throw new TypeError('secret-leak'); };
  const outcome = await crash.call(investigate());
  assert.doesNotMatch(JSON.stringify(outcome), /secret-leak/);
  assert.equal(triggerCalls(crash.net).length, 0);
});
