import assert from 'node:assert/strict';
import test from 'node:test';
import { isOperator, loadSreConfig, parseOperators, parseTriggerUrl, reviewAttestation, threadUrl } from '../dist/rti-aiops/packages/functions/src/sre-config.js';
import { TokenProvider, observeThread, postTrigger, getThread } from '../dist/rti-aiops/packages/functions/src/sre-agent-client.js';
import { KustoLedger, LEDGER_COLUMNS, LedgerError, appendCommand, kqlString, parseResult, rowToLedger } from '../dist/rti-aiops/packages/functions/src/sre-ledger.js';
import { runSreAgent, readSecret } from '../dist/rti-aiops/packages/functions/src/sre-function.js';
import { buildTriggerPayload, validateContext } from '../dist/rti-aiops/packages/functions/src/sre-validate.js';
import { GUIDS, NOW, SECRETS, clock, json, network, secretReader, validContext } from './sre-harness.mjs';

test('configuration accepts only the exact trigger, operator and Eventhouse shapes', () => {
  assert.equal(loadSreConfig(secretReader()).ok, true);
  const bad = {
    SRE_TRIGGER_URL: [
      'http://sre.eastus2.azuresre.ai/api/v1/httptriggers/trigger/x', 'https://evil.example/api/v1/httptriggers/trigger/x',
      'https://sre.eastus2.azuresre.ai/api/v1/httptriggers/trigger/x?code=1', 'https://user:pw@sre.eastus2.azuresre.ai/api/v1/httptriggers/trigger/x',
      'https://sre.eastus2.azuresre.ai/api/v1/threads/x', 'https://sre.eastus2.azuresre.ai.evil.example/api/v1/httptriggers/trigger/x',
      'https://sre.eastus2.azuresre.ai:8443/api/v1/httptriggers/trigger/x', 'not a url',
    ],
    AIOPS_KQL_QUERY_URI: ['http://x.kusto.fabric.microsoft.com', 'https://x.kusto.windows.net', 'https://x.kusto.fabric.microsoft.com/other',
      'https://x.kusto.fabric.microsoft.com.evil.example', 'https://INGEST-cluster.z0.kusto.fabric.microsoft.com'],
    SRE_OPERATORS: ['', 'not-an-email', 'a@b', '*'],
    SRE_TRIGGER_NAME: [SECRETS.SRE_TRIGGER_URL, "invalid'name", 'x'.repeat(129)],
    SRE_TRIGGER_TOKEN_SCOPE: ['https://graph.microsoft.com/.default'],
    SRE_THREAD_LINK_TEMPLATE: ['https://evil.example/{threadId}', 'https://sre.azure.com/threads', 'http://sre.azure.com/{threadId}', 'https://sre.azure.com/{threadId}/{threadId}'],
    SRE_TENANT_ID: ['tenant-name'], AIOPS_KQL_DATABASE: ["x'; drop", ''],
  };
  for (const [name, values] of Object.entries(bad)) {
    for (const value of values) {
      const result = loadSreConfig(secretReader({ ...SECRETS, [name]: value }));
      assert.equal(result.ok, false, `${name}=${value}`);
      assert.ok([...result.missing, ...result.invalid].includes(name));
    }
  }
  assert.equal(parseTriggerUrl('https://a-b.eastus2.sre.azure.com/api/v1/httptriggers/trigger/t_1').host, 'a-b.eastus2.sre.azure.com');
  const accepted = loadSreConfig(secretReader({ ...SECRETS, SRE_TRIGGER_TOKEN_SCOPE: '59f0a04a-b322-4310-adc9-39ac41e9631e/.default' }));
  assert.equal(accepted.config.caller.triggerScope, '59f0a04a-b322-4310-adc9-39ac41e9631e/.default');
  assert.equal(loadSreConfig(secretReader()).config.caller.triggerScope, 'https://management.azure.com/.default');
  assert.equal(loadSreConfig(secretReader()).config.maxPerHour, 20);
});

test('the trigger is unusable until a person attests that this exact trigger on this agent host is in Review mode', () => {
  const host = 'sre-fixture--abc123.eastus2.azuresre.ai';
  const { SRE_TRIGGER_REVIEW_VERIFIED: _omitted, ...withoutAttestation } = SECRETS;
  const missing = loadSreConfig(secretReader(withoutAttestation));
  assert.deepEqual([missing.ok, missing.missing], [false, ['SRE_TRIGGER_REVIEW_VERIFIED']]);
  for (const value of ['', 'review-verified:trigger-fixture', 'review-verified:other-trigger', 'review-verified:', `review-verified:${host}:`,
    `review-verified:${host}:other-trigger`, `review-verified:other.eastus2.azuresre.ai:trigger-fixture`, `review-verified:${host.toUpperCase()}:trigger-fixture`,
    `review-verified:trigger-fixture:${host}`, `review-verified:${host}:trigger-fixture `, `review-verified:${host}:TRIGGER-FIXTURE`, `review-verified:${host}:443:trigger-fixture`,
    `review-verified:https://${host}:trigger-fixture`, `review-verified:${host}`, `${host}:trigger-fixture`, `REVIEW-VERIFIED:${host}:trigger-fixture`, 'verified']) {
    const result = loadSreConfig(secretReader({ ...SECRETS, SRE_TRIGGER_REVIEW_VERIFIED: value }));
    assert.equal(result.ok, false, value);
    assert.ok([...result.missing, ...result.invalid].includes('SRE_TRIGGER_REVIEW_VERIFIED'), value);
  }
  const otherHost = loadSreConfig(secretReader({ ...SECRETS, SRE_TRIGGER_URL: 'https://sre-other--def456.eastus2.azuresre.ai/api/v1/httptriggers/trigger/trigger-fixture' }));
  assert.equal(otherHost.ok, false, 'the same trigger id on another agent host is a different trigger');
  assert.deepEqual(otherHost.invalid, ['SRE_TRIGGER_REVIEW_VERIFIED']);
  const moved = loadSreConfig(secretReader({ ...SECRETS, SRE_TRIGGER_URL: `https://${host}/api/v1/httptriggers/trigger/replacement-trigger` }));
  assert.equal(moved.ok, false, 'a record for one trigger never covers another');
  assert.deepEqual(moved.invalid, ['SRE_TRIGGER_REVIEW_VERIFIED']);
  assert.equal(loadSreConfig(secretReader({ ...SECRETS, SRE_TRIGGER_URL: 'not a url' })).invalid.includes('SRE_TRIGGER_REVIEW_VERIFIED'), false, 'only the URL is blamed when it is unusable');
  const normalized = loadSreConfig(secretReader({ ...SECRETS, SRE_TRIGGER_URL: `https://${host.toUpperCase()}:443/api/v1/httptriggers/trigger/trigger-fixture` }));
  assert.equal(normalized.ok, true, 'the host is compared after the URL is validated and normalized');
  assert.equal(reviewAttestation(parseTriggerUrl(SECRETS.SRE_TRIGGER_URL)), SECRETS.SRE_TRIGGER_REVIEW_VERIFIED);
  assert.equal(SECRETS.SRE_TRIGGER_REVIEW_VERIFIED, `review-verified:${host}:trigger-fixture`);
});

test('operator matching is exact and case insensitive', () => {
  const rules = parseOperators('One@Example.test; @team.example.test, two@example.test');
  assert.deepEqual([isOperator(rules, 'one@example.test'), isOperator(rules, 'ANYONE@TEAM.EXAMPLE.TEST'), isOperator(rules, 'x@sub.team.example.test')], [true, true, false]);
  assert.deepEqual([isOperator(rules, undefined), isOperator(rules, ''), isOperator(rules, 'one@example.test.evil'), isOperator(rules, 'a@b@team.example.test')], [false, false, false, false]);
  assert.equal(threadUrl('https://sre.azure.com/t/{threadId}', 'a/b'), 'https://sre.azure.com/t/a%2Fb');
  assert.equal(threadUrl(null, 'x'), null);
});

test('missing or throwing secrets read as unset without leaking the error', () => {
  const secrets = new Proxy({ SET: '  value  ' }, { get: (target, key) => { if (key in target) return target[key]; throw new Error('No value available for secret'); } });
  assert.equal(readSecret(secrets, 'SET'), 'value');
  assert.equal(readSecret(secrets, 'UNSET'), undefined);
  assert.equal(readSecret({ BLANK: '   ' }, 'BLANK'), undefined);
});

test('contexts are normalised and bounded', () => {
  const now = NOW;
  const result = validateContext(validContext({ traceIds: ['b'.repeat(32), 'a'.repeat(32), 'a'.repeat(32)], service: null }), now);
  assert.equal(result.ok, true);
  assert.deepEqual(result.value.traceIds, ['a'.repeat(32), 'b'.repeat(32)]);
  const payload = buildTriggerPayload('0'.repeat(32), 2, result.value);
  assert.equal(payload.scope.service, null);
  assert.equal(payload.attempt, 2);
  assert.equal(validateContext(validContext({ windowStart: now - 86_400_000 - 2, windowEnd: now - 1 }), now).ok, false);
  assert.equal(validateContext(null, now).ok, false);
});

test('token provider caches per scope, refreshes before expiry and hides failures', async () => {
  const time = clock();
  const net = network({ token: (call) => json({ access_token: `tok-${call.scope}-${net.calls.length}-0123456789`, expires_in: 3600 }) });
  const tokens = new TokenProvider(GUIDS.tenant, GUIDS.caller, 'client-secret-value', net.fetcher, time.now);
  const first = await tokens.token('scope-a/.default');
  assert.equal(await tokens.token('scope-a/.default'), first);
  assert.notEqual(await tokens.token('scope-b/.default'), first);
  assert.equal(net.calls.length, 2);
  assert.match(net.calls[0].url, new RegExp(`^https://login.microsoftonline.com/${GUIDS.tenant}/oauth2/v2.0/token$`));
  const form = new URLSearchParams(net.calls[0].body);
  assert.deepEqual([form.get('grant_type'), form.get('client_id')], ['client_credentials', GUIDS.caller]);
  time.advance(3600_000 - 4 * 60_000);
  assert.notEqual(await tokens.token('scope-a/.default'), first, 'refreshed five minutes early');

  for (const handler of [() => json({ error: 'invalid_client', error_description: 'client-secret-value' }, 401), () => json({ access_token: 'short' }), () => { throw new Error('offline'); }]) {
    const failing = new TokenProvider(GUIDS.tenant, GUIDS.caller, 'client-secret-value', network({ token: handler }).fetcher, time.now);
    await assert.rejects(failing.token('x/.default'), (error) => error.code === 'token_unavailable' && !/client-secret-value/.test(error.message));
  }
});

test('thread states are only trusted when explicit', () => {
  const cases = [
    [{ status: 'Succeeded' }, 'completed'], [{ state: 'cancelled' }, 'failed'], [{ status: 'AwaitingApproval' }, 'running'],
    [{ isCompleted: true }, 'completed'], [{ status: 'Running', isFailed: true }, 'unrecognized'], [{}, 'unrecognized'], [{ status: 7 }, 'unrecognized'],
  ];
  for (const [body, state] of cases) assert.equal(observeThread(body).state, state, JSON.stringify(body));
  assert.deepEqual(observeThread([]), { state: 'unavailable', reason: 'invalid_response' });
  assert.deepEqual(observeThread({ 'bad key!': 1, ok_key: 2 }).fields, ['ok_key']);
});

test('trigger and thread calls send credentials only to the validated host and refuse unsafe IDs', async () => {
  const net = network();
  const url = SECRETS.SRE_TRIGGER_URL;
  const outcome = await postTrigger(url, async () => 'bearer-fixture-token-value', { a: 1 }, net.fetcher);
  assert.deepEqual(outcome, { kind: 'accepted', threadId: 'thread-1' });
  assert.equal(net.calls[0].url, url);
  assert.equal(await getThread('https://host.azuresre.ai', '../x', async () => 't', net.fetcher).then((value) => value.state), 'unavailable');
  assert.equal(net.calls.length, 1, 'an unsafe thread ID is rejected before any request');
  const throwing = await postTrigger(url, async () => { throw new Error('no token'); }, {}, net.fetcher);
  assert.deepEqual(throwing, { kind: 'not_sent', code: 'caller_token' });
});

test('ledger values are escaped by allow list, so KQL injection is impossible', () => {
  for (const bad of ["x' | drop", 'back\\slash', 'line\nbreak', '"quote"', 'a'.repeat(300), '`tick`', '{brace}', '(paren)']) {
    assert.throws(() => kqlString(bad), /Unsafe/, bad);
  }
  assert.equal(kqlString('Ab-1_2.3:4/5@x+y=z'), "'Ab-1_2.3:4/5@x+y=z'");
  const row = {
    investigationId: 'a'.repeat(32), attempt: 2, pageId: 5, pageTriggeredAt: '2026-05-20T11:50:00.000Z', service: 'checkout', ruleId: 7,
    signal: 'error_rate', level: 'alert', windowStart: '2026-05-20T10:50:00.000Z', windowEnd: '2026-05-20T11:55:00.000Z', traceIds: ['c'.repeat(32)],
    threadId: 'thread-1', status: 'Accepted', detail: 'trigger_accepted', triggerName: 'existing-review', requestedBy: 'f'.repeat(32), nonce: 'n1', agentHost: 'h.azuresre.ai',
  };
  const command = appendCommand(row);
  assert.match(command, /^\.append SreAgentInvestigations <\| print /);
  assert.ok(command.endsWith(` | project ${LEDGER_COLUMNS.map(([name]) => name).join(', ')}`));
  assert.match(command, /UpdatedAt=now\(\)/);
  assert.match(command, /Trigger='existing-review'/);
  assert.match(command, /TraceIds=dynamic\(\["c{32}"\]\)/);
  assert.throws(() => appendCommand({ ...row, service: "x'y" }), /Unsafe/);
  assert.throws(() => appendCommand({ ...row, traceIds: ['nope'] }), /Unsafe/);
  assert.throws(() => appendCommand({ ...row, pageTriggeredAt: 'now()); drop' }), /Unsafe/);
  assert.throws(() => appendCommand({ ...row, attempt: 1.5 }), /Unsafe/);
  assert.match(appendCommand({ ...row, service: null, threadId: null, detail: null }), /Service='', RuleId/);
});

const storedRow = (extra = {}) => ({
  InvestigationId: 'a'.repeat(32), Attempt: 1, PageId: 5, PageTriggeredAt: '2026-05-20T11:50:00Z', Service: 'checkout', RuleId: 7,
  Signal: 'error_rate', Level: 'alert', WindowStart: '2026-05-20T10:50:00Z', WindowEnd: '2026-05-20T11:55:00Z', TraceIds: ['c'.repeat(32)],
  ThreadId: '', Status: 'Requested', Detail: '', Trigger: 'rti-aiops-page', RequestedBy: 'f'.repeat(32), AgentHost: 'h', ContractVersion: 'v1', Nonce: 'n', UpdatedAt: '2026-05-20T11:56:00.1234567Z', ...extra,
});

test('stored rows are strictly validated and drift is reported as a schema error', () => {
  assert.equal(rowToLedger(storedRow()).service, 'checkout');
  assert.match(appendCommand(rowToLedger(storedRow())), /Trigger='rti-aiops-page'/, 'keep the original name on legacy attempts');
  assert.throws(() => rowToLedger(storedRow({ Trigger: SECRETS.SRE_TRIGGER_URL })), (error) => error.kind === 'schema');
  assert.deepEqual(rowToLedger(storedRow({ TraceIds: JSON.stringify(['c'.repeat(32)]) })).traceIds, ['c'.repeat(32)]);
  assert.equal(rowToLedger(storedRow({ Service: '' })).service, null);
  for (const extra of [{ Status: 'Done' }, { Signal: 'cpu' }, { InvestigationId: 'short' }, { ThreadId: '../x' }, { Detail: 'Free Text!' }, { TraceIds: 'x' }, { UpdatedAt: 'yesterday' }, { Attempt: 0 }, { Level: null }]) {
    assert.throws(() => rowToLedger(storedRow(extra)), (error) => error instanceof LedgerError && error.kind === 'schema', JSON.stringify(extra));
  }
});

test('partial or malformed Kusto results fail closed', () => {
  const ok = { Tables: [{ TableName: 'PrimaryResult', Columns: [{ ColumnName: 'A' }], Rows: [[1]] }] };
  assert.deepEqual(parseResult(ok), [{ A: 1 }]);
  for (const body of [null, {}, { error: {} }, { ...ok, HasErrors: true }, { ...ok, Exceptions: ['x'] }, { Tables: [{ Columns: [{ ColumnName: 'A' }], Rows: [[1, 2]] }] }, { Tables: [{ Rows: [] }] }]) {
    assert.throws(() => parseResult(body), (error) => error instanceof LedgerError && error.kind === 'unavailable');
  }
});

function kustoNet(respond) {
  const net = network({
    fabric: () => json({}),
  });
  const calls = net.calls;
  const fetcher = async (url, init) => {
    if (String(url).includes('/v1/rest/')) {
      calls.push({ url: String(url), method: init.method, headers: init.headers, body: init.body, kusto: JSON.parse(init.body) });
      return respond(calls.at(-1));
    }
    return net.fetcher(url, init);
  };
  return { calls, fetcher };
}

const table = (columns, rows) => json({ Tables: [{ TableName: 'PrimaryResult', Columns: columns.map((ColumnName) => ({ ColumnName })), Rows: rows }] });

test('the Kusto ledger uses its own credential, read-only queries and an exact schema check', async () => {
  const time = clock();
  const expected = LEDGER_COLUMNS.map(([name, type], index) => [name, type, index]);
  let schema = expected;
  const kusto = kustoNet((call) => {
    if (call.kusto.csl.includes('getschema')) return table(['ColumnName', 'ColumnType', 'ColumnOrdinal'], schema);
    if (call.url.endsWith('/mgmt')) return table(['ExtentId'], [['e1']]);
    if (call.kusto.csl.includes('summarize Count=count()')) return table(['Count'], [[4]]);
    return table(Object.keys(storedRow()), [Object.values(storedRow())]);
  });
  const tokens = new TokenProvider(GUIDS.tenant, GUIDS.ledger, 'ledger-secret-value', kusto.fetcher, time.now);
  const ledger = new KustoLedger(SECRETS.AIOPS_KQL_QUERY_URI, 'AIops', tokens, kusto.fetcher, time.now);

  await ledger.ensureReady();
  const attempts = await ledger.attempts('a'.repeat(32));
  assert.equal(attempts.length, 1);
  assert.equal(await ledger.countRequestedSince(NOW - 3_600_000), 4);
  await ledger.append({ ...attempts[0] });

  const queries = kusto.calls.filter((call) => call.url.endsWith('/query'));
  assert.ok(queries.length >= 3 && queries.every((call) => call.kusto.properties.Options.request_readonly === true && call.kusto.db === 'AIops'));
  const management = kusto.calls.find((call) => call.url.endsWith('/mgmt'));
  assert.match(management.kusto.csl, /^\.append SreAgentInvestigations/);
  assert.ok(kusto.calls.filter((call) => call.url.includes('/v1/rest/')).every((call) => call.url.startsWith(SECRETS.AIOPS_KQL_QUERY_URI) && /^Bearer token-for-https:\/\/kusto\.kusto\.windows\.net\/\.default-/.test(call.headers.Authorization)));
  const login = kusto.calls.find((call) => call.url.includes('login.microsoftonline.com'));
  assert.equal(login.clientId, GUIDS.ledger);

  schema = [...expected.slice(0, 5), ['Extra', 'string', 5], ...expected.slice(5)];
  const drifted = new KustoLedger(SECRETS.AIOPS_KQL_QUERY_URI, 'AIops', tokens, kusto.fetcher, time.now);
  await assert.rejects(drifted.ensureReady(), (error) => error.kind === 'schema');
  schema = expected.map(([name, type, index]) => [name, name === 'Attempt' ? 'long' : type, index]);
  await assert.rejects(new KustoLedger(SECRETS.AIOPS_KQL_QUERY_URI, 'AIops', tokens, kusto.fetcher, time.now).ensureReady(), (error) => error.kind === 'schema');
  schema = [];
  await assert.rejects(new KustoLedger(SECRETS.AIOPS_KQL_QUERY_URI, 'AIops', tokens, kusto.fetcher, time.now).ensureReady(), (error) => error.kind === 'schema', 'an empty schema is not ready');
});

test('Kusto errors are classified without exposing their text', async () => {
  const time = clock();
  for (const [response, kind] of [
    [() => json({ error: { code: 'BadRequest_EntityNotFound', message: 'Failed to resolve table SreAgentInvestigations' } }, 400), 'missing'],
    [() => json({ error: 'nope' }, 403), 'denied'], [() => json({}, 401), 'denied'], [() => json({ error: 'busy' }, 503), 'unavailable'], [() => json({ error: 'syntax' }, 400), 'unavailable'],
    [() => { throw new Error('down'); }, 'unavailable'], [() => new Response('not json', { status: 200 }), 'unavailable'],
  ]) {
    const kusto = kustoNet(response);
    const tokens = new TokenProvider(GUIDS.tenant, GUIDS.ledger, 'ledger-secret-value', kusto.fetcher, time.now);
    await assert.rejects(new KustoLedger(SECRETS.AIOPS_KQL_QUERY_URI, 'AIops', tokens, kusto.fetcher, time.now).attempts('a'.repeat(32)), (error) => error.kind === kind && !/SreAgentInvestigations|nope|busy/.test(error.message));
  }
});

test('the function entry point authorizes from the session claims and returns JSON', async () => {
  const net = network();
  const ctx = (email, secrets = SECRETS) => ({
    baseUrl: `https://fixture.pbidedicated.windows.net/workspaces/${GUIDS.workspace}/appbackends/${GUIDS.dataAgent}`,
    user: { id: 'user-a' }, Tokens: { Fabric: 'fabric-token-fixture' }, Secrets: secrets,
    getClaims: () => { if (email === 'throw') throw new Error('no claims'); return { email }; },
  });
  const status = { operation: 'status' };
  const allowed = JSON.parse(await runSreAgent(ctx('operator@fixture.test'), JSON.stringify(status), { fetcher: net.fetcher, ledger: { ensureReady: async () => {} } }));
  assert.deepEqual([allowed.ok, allowed.status.operatorAllowed, allowed.status.ledger], [true, true, 'ready']);
  const claimless = JSON.parse(await runSreAgent(ctx('throw'), JSON.stringify({ operation: 'refresh', investigationId: 'a'.repeat(32) }), { fetcher: net.fetcher }));
  assert.equal(claimless.code, 'forbidden');
  const empty = JSON.parse(await runSreAgent(ctx('operator@fixture.test', new Proxy({}, { get: () => { throw new Error('No value available for secret'); } })), JSON.stringify(status), { fetcher: net.fetcher }));
  assert.equal(empty.status.configured, false);
  assert.equal(empty.status.missing.length, 10);
  assert.doesNotMatch(await runSreAgent(ctx('operator@fixture.test'), '{', { fetcher: net.fetcher }), /fabric-token-fixture/);
});
