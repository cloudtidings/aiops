import assert from 'node:assert/strict';
import test from 'node:test';
import { convert, metricQuery } from '../dist/migration-advisor/packages/functions/src/convert.js';
import { appCoordinates, MigrationService } from '../dist/migration-advisor/packages/functions/src/migration.js';

const workspaceId = '11111111-1111-4111-8111-111111111111';
const appId = '22222222-2222-4222-8222-222222222222';
const databaseId = '33333333-3333-4333-8333-333333333333';
const operationId = '55555555-5555-4555-8555-555555555555';
const credentials = { site: 'datadoghq.com', apiKey: 'a'.repeat(32), applicationKey: 'b'.repeat(40) };
const options = { databaseId, gaugeMappings: [{ sourceMetric: 'demo.gauge', targetMetric: 'demo.request.duration' }], notificationEmail: 'operator@contoso.com' };
const target = { workspaceId, databaseId, name: 'observability', queryUri: 'https://test.kusto.fabric.microsoft.com' };
const dashboard = { id: 'abc-123', title: 'Gauge pilot', widgets: [{ definition: { type: 'timeseries', title: 'Duration', requests: [{ q: 'avg:demo.gauge{service:gateway,env:aks} by {service}' }] } }] };
const monitor = { id: 42, name: 'Gauge threshold', type: 'metric alert', query: 'avg(last_5m):avg:demo.gauge{service:gateway} > 2', options: { thresholds: { critical: 2 }, notify_no_data: false } };
const request = { operation: 'preview', credentials, selection: [{ kind: 'dashboard', id: dashboard.id }], options };
const json = (body, status = 200, headers = {}) => new Response(JSON.stringify(body), { status, headers });
const decoded = item => JSON.parse(Buffer.from(item.body.definition.parts[0].payload, 'base64').toString());
function harness(settings = {}) {
  const calls = [], items = [];
  const definitions = { [dashboard.id]: structuredClone(dashboard), [monitor.id]: structuredClone(monitor) };
  const fetcher = async (input, init) => {
    const url = new URL(input);
    calls.push({ url, ...init });
    assert.equal(init.redirect, 'error');
    if (url.hostname.startsWith('api.') && url.hostname !== 'api.fabric.microsoft.com') {
      assert.equal(init.method, 'GET', 'source must be read only');
      assert.equal(init.headers['DD-API-KEY'], credentials.apiKey);
      assert.equal(init.headers.Authorization, undefined);
      if (settings.datadogThrows) throw new Error(credentials.apiKey);
      if (settings.oversized) return new Response(' '.repeat(4_000_001));
      if (settings.datadogStatus) return json({ error: credentials.apiKey }, settings.datadogStatus);
      if (url.pathname === '/api/v1/dashboard') return json({ dashboards: settings.dashboardPages?.[url.searchParams.get('start')] ?? [dashboard] });
      if (url.pathname === '/api/v1/monitor') return json(settings.monitorPages?.[url.searchParams.get('page')] ?? [monitor]);
      return json(definitions[url.pathname.split('/').at(-1)]);
    }
    assert.equal(url.origin, 'https://api.fabric.microsoft.com');
    assert.equal(init.headers.Authorization, 'Bearer fixture-fabric-token');
    assert.equal(init.headers['DD-API-KEY'], undefined);
    if (url.pathname.endsWith('/items')) return json({ value: url.searchParams.get('type') === 'KQLDatabase' ? [{ id: databaseId, displayName: 'observability', type: 'KQLDatabase' }] : items });
    if (url.pathname.endsWith(`/kqlDatabases/${databaseId}`)) return json({ properties: { queryServiceUri: settings.queryUri ?? target.queryUri } });
    if (init.method === 'POST') {
      const body = JSON.parse(init.body);
      const item = { ...body, id: `44444444-4444-4444-8444-${String(items.length + 1).padStart(12, '0')}` };
      items.push(item);
      return settings.async ? new Response(null, { status: 202, headers: { Location: settings.location ?? `https://api.fabric.microsoft.com/v1/operations/${operationId}` } }) : json(item, 201);
    }
    if (url.pathname === `/v1/operations/${operationId}`) return json({ status: settings.operationStatus ?? 'Succeeded' });
    if (url.pathname.endsWith(`/operations/${operationId}/result`)) return json(items.at(-1));
    throw new Error(`Unexpected fixture request ${url.pathname}`);
  };
  return { calls, items, definitions, service: new MigrationService(workspaceId, appId, 'fixture-fabric-token', fetcher, async () => {}) };
}
async function apply(h, extra = {}) {
  const preview = await h.service.handle(request);
  return h.service.handle({ ...request, operation: 'apply', confirmed: true, acceptPartial: true, previewHash: preview.plan.hash, ...extra });
}

test('gauge conversion uses only explicitly mapped names and supported exact resource tags', () => {
  const query = metricQuery('max:demo.gauge{service:gateway,env:aks,version:1.0}', options.gaugeMappings, 'Timestamp > ago(5m)', true);
  assert.match(query, /MetricName == "demo.request.duration" and MetricType =~ "Gauge"/);
  assert.match(query, /deployment.environment.name/);
  assert.match(query, /max\(MetricValue\) by Timestamp=bin/);
  for (const expression of ['sum:demo.gauge{*}', 'avg:demo.gauge{service:web*}', 'avg:demo.gauge{*}.as_rate()', 'avg:demo.gauge{team:dev}', 'avg:demo.gauge{*} + 1', 'avg:other{*}']) {
    assert.throws(() => metricQuery(expression, options.gaugeMappings, 'Timestamp > ago(5m)', false));
  }
});

test('native dashboard references valid queries, database and duration parameters; omitted widgets are explicit', () => {
  const source = structuredClone(dashboard);
  source.widgets.push({ definition: { type: 'log_stream' } });
  const item = convert({ kind: 'dashboard', id: source.id, definition: source }, options, target);
  assert.equal(item.status, 'partial');
  assert.match(item.issues.join(' '), /Widget 2/);
  const definition = decoded(item);
  assert.equal(definition.tiles.length, 1);
  assert.equal(definition.tiles[0].queryRef.queryId, definition.queries[0].id);
  assert.equal(definition.dataSources[0].databaseArtifactId, databaseId);
  assert.equal(definition.parameters[0].beginVariableName, '_startTime');
  source.template_variables = [{ name: 'env' }];
  assert.equal(convert({ kind: 'dashboard', id: source.id, definition: source }, options, target).status, 'unsupported');
});

test('threshold comparator remains exact and every native Activator rule is stopped', () => {
  for (const operator of ['>', '>=', '<', '<=']) {
    const source = { ...monitor, query: monitor.query.replace(' > ', ` ${operator} `) };
    const item = convert({ kind: 'monitor', id: '42', definition: source }, options, target);
    assert.equal(item.status, 'partial');
    assert.ok(item.queries[0].includes(`iff(Value ${operator} 2, 1.0, 0.0)`));
    const entities = decoded(item);
    const rules = entities.filter(entity => entity.payload.definition?.type === 'Rule');
    assert.equal(rules.length, 1);
    assert.equal(rules[0].payload.definition.settings.shouldRun, false);
    assert.match(rules[0].payload.definition.instance, /operator@contoso.com/);
    assert.equal(entities.find(entity => entity.type === 'kqlSource-v1').payload.eventhouseItem.itemId, databaseId);
  }
});

test('unsupported monitor semantics and missing recipients never generate an executable item', () => {
  for (const definition of [
    { ...monitor, type: 'log alert' },
    { ...monitor, options: { notify_no_data: true } },
    { ...monitor, options: { timeout_h: 1 } },
    { ...monitor, options: { on_missing_data: 'resolve' } },
    { ...monitor, options: { thresholds: { critical: 2, warning: 1 } } },
    { ...monitor, options: { thresholds: { critical: 3 } } },
    { ...monitor, query: 'avg(last_5m):max:demo.gauge{*} > 2' },
    { ...monitor, query: 'avg(last_5m):avg:demo.gauge{*} by {service} > 2' },
  ]) {
    const item = convert({ kind: 'monitor', id: '42', definition }, options, target);
    assert.equal(item.status, 'unsupported');
    assert.equal(item.body, undefined);
  }
  assert.equal(convert({ kind: 'monitor', id: '42', definition: monitor }, { ...options, notificationEmail: '' }, target).status, 'unsupported');
});

test('inventory paginates both read-only APIs and makes its cap explicit', async () => {
  const hundred = Array.from({ length: 100 }, (_, index) => ({ id: String(index), title: `Dashboard ${index}`, name: `Monitor ${index}`, type: 'metric alert' }));
  const h = harness({ dashboardPages: { 0: hundred, 100: hundred }, monitorPages: { 0: hundred, 1: [] } });
  const result = await h.service.handle({ operation: 'inventory', credentials });
  assert.equal(result.inventory.items.length, 300);
  assert.match(result.inventory.warnings.join(' '), /capped at 200/);
  assert.ok(h.calls.some(call => call.url.searchParams.get('start') === '100'));
  assert.ok(h.calls.some(call => call.url.searchParams.get('page') === '1'));
});

test('only approved sites and local workspace databases are reachable; remote errors never echo keys', async () => {
  const h = harness();
  await assert.rejects(h.service.handle({ operation: 'inventory', credentials: { ...credentials, site: 'attacker.invalid' } }), /supported Datadog site/);
  assert.equal(h.calls.length, 0);
  await assert.rejects(h.service.handle({ ...request, options: { ...options, databaseId: appId } }), /not in this app workspace/);
  assert.equal(h.calls.filter(call => call.method === 'POST').length, 0);
  const failed = harness({ datadogStatus: 403 });
  await assert.rejects(failed.service.handle({ operation: 'inventory', credentials }), error => !error.message.includes(credentials.apiKey) && /Datadog rejected/.test(error.message));
  await assert.rejects(harness({ datadogThrows: true }).service.handle(request), error => !error.message.includes(credentials.apiKey) && /could not be reached/.test(error.message));
  await assert.rejects(harness({ oversized: true }).service.handle(request), /too large/);
  for (const queryUri of ['http://test.kusto.fabric.microsoft.com', 'https://test.kusto.fabric.microsoft.com.attacker.invalid', 'https://a:b@test.kusto.fabric.microsoft.com']) {
    await assert.rejects(harness({ queryUri }).service.handle(request), /trusted Fabric query endpoint/);
  }
});

test('preview is read-only and apply requires unchanged source, confirmation and partial acceptance', async () => {
  const h = harness();
  const preview = await h.service.handle(request);
  assert.equal(h.calls.filter(call => call.method === 'POST').length, 0);
  assert.ok(!JSON.stringify(preview).includes(credentials.apiKey));
  const base = { ...request, operation: 'apply', confirmed: true, acceptPartial: true, previewHash: preview.plan.hash };
  await assert.rejects(h.service.handle({ ...base, confirmed: false }), /not confirmed/);
  await assert.rejects(h.service.handle({ ...base, acceptPartial: false }), /Explicitly accept/);
  h.definitions[dashboard.id].widgets[0].definition.requests[0].q = 'max:demo.gauge{*}';
  await assert.rejects(h.service.handle(base), /preview changed/);
  assert.equal(h.items.length, 0);
});

test('volatile monitor status and generated initial time axes do not invalidate a stable source preview', async () => {
  const h = harness(), input = { ...request, selection: [{ kind: 'monitor', id: '42' }] };
  const first = await h.service.handle(input);
  h.definitions[42].overall_state = 'Alert';
  const second = await h.service.handle(input);
  assert.equal(first.plan.hash, second.plan.hash);
  const result = await h.service.handle({ ...input, operation: 'apply', confirmed: true, acceptPartial: true, previewHash: first.plan.hash });
  assert.equal(result.results[0].status, 'created');
  const posted = JSON.parse(h.calls.find(call => call.method === 'POST').body);
  assert.equal(posted.type, undefined, 'typed Fabric APIs receive only their documented create shape');
  assert.equal(posted.definition.parts[0].path, 'ReflexEntities.json');
});

test('same-plan retries reuse new native items; changed conversions cannot overwrite an existing migration', async () => {
  const h = harness();
  assert.equal((await apply(h)).results[0].status, 'created');
  assert.equal((await apply(h)).results[0].status, 'exists');
  assert.equal(h.items.length, 1);
  h.definitions[dashboard.id].title = 'Changed title';
  const conflict = await apply(h);
  assert.equal(conflict.results[0].status, 'failed');
  assert.match(conflict.results[0].error, /never overwritten/);
  assert.equal(h.items.length, 1);
});

test('asynchronous creates are followed only on the trusted Fabric origin, with failures reported', async () => {
  const h = harness({ async: true });
  assert.equal((await apply(h)).results[0].status, 'created');
  assert.ok(h.calls.some(call => call.url.pathname.endsWith('/result')));
  const hostile = harness({ async: true, location: `https://attacker.invalid/v1/operations/${operationId}` });
  assert.match((await apply(hostile)).results[0].error, /unexpected operation reference/);
  assert.ok(hostile.calls.every(call => call.url.hostname !== 'attacker.invalid'));
  assert.match((await apply(harness({ async: true, operationStatus: 'Failed' }))).results[0].error, /could not create/);
});

test('workspace coordinates cannot be supplied by an arbitrary URL', () => {
  assert.deepEqual(appCoordinates(`https://cluster.pbidedicated.windows.net/workspaces/${workspaceId}/appbackends/${appId}`), { workspaceId, appId });
  assert.throws(() => appCoordinates(`https://attacker.invalid/workspaces/${workspaceId}/appbackends/${appId}`));
});
