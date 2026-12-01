import test from 'node:test';
import assert from 'node:assert/strict';
import { createMigrationWorkflow, safeFabricUrl } from '../src/migrationWorkflow.ts';

const credentials = { site: 'datadoghq.com', apiKey: 'fixture-api-secret', applicationKey: 'fixture-app-secret' };
const options = { databaseId: 'db', gaugeMappings: [{ sourceMetric: 'cpu', targetMetric: 'cpu' }], notificationEmail: 'pilot@example.com' };
const selection = [{ kind: 'dashboard', id: 'one' }];
const plan = { version: 1, hash: 'hash', items: [{ ...selection[0], name: 'Pilot', status: 'partial', issues: ['Manual review'], queries: ['OTELMetrics'] }], warnings: [] };
function fixture(previewPlan = plan) {
  const requests = [];
  const store = createMigrationWorkflow({
    connect: async () => {},
    invoke: async request => {
      requests.push(request);
      if (request.operation === 'targets') return { targets: [{ databaseId: 'db', name: 'Pilot' }] };
      if (request.operation === 'inventory') return { inventory: { items: [{ ...selection[0], name: 'Pilot' }], warnings: [] } };
      if (request.operation === 'preview') return { plan: previewPlan };
      return { plan: previewPlan, results: [{ ...selection[0], name: 'Pilot', status: 'created' }] };
    },
  });
  return { store, requests };
}
test('requires connection, inventory, valid target/selection and explicit review before apply', async () => {
  const { store, requests } = fixture();
  await store.inventory(credentials);
  assert.equal(requests.length, 0);
  await store.connect();
  await store.preview(credentials, selection, options);
  assert.equal(requests.length, 1);
  await store.inventory(credentials);
  await store.preview(credentials, selection, { ...options, databaseId: 'other' });
  assert.equal(requests.length, 2);
  await store.preview(credentials, selection, options);
  await store.apply(credentials, false, false);
  await store.apply(credentials, true, false);
  assert.equal(requests.length, 3);
  await store.apply(credentials, true, true);
  assert.equal(requests[3].operation, 'apply');
  assert.equal(requests[3].previewHash, 'hash');
  assert.equal(requests[3].confirmed, true);
  assert.equal(store.getSnapshot().results[0].status, 'created');
  assert.doesNotMatch(JSON.stringify(store.getSnapshot()), /fixture-.*-secret/);
});
test('changes invalidate preview; disconnect discards inventory and ignores late replies', async () => {
  const { store } = fixture();
  await store.connect();
  await store.inventory(credentials);
  await store.preview(credentials, selection, options);
  store.invalidate();
  await store.apply(credentials, true, true);
  assert.equal(store.getSnapshot().plan, null);
  store.disconnect();
  assert.deepEqual(store.getSnapshot().items, []);
  let resolve;
  const pending = createMigrationWorkflow({ connect: async () => {}, invoke: () => new Promise(r => { resolve = r; }) });
  const connect = pending.connect();
  await new Promise(r => setImmediate(r));
  pending.disconnect();
  resolve({ targets: [{ databaseId: 'db', name: 'Late' }] });
  await connect;
  assert.equal(pending.getSnapshot().connected, false);
  assert.deepEqual(pending.getSnapshot().targets, []);
});
test('transport errors never expose raw errors or credentials; failed apply retains preview for retry', async () => {
  let fail = false;
  const store = createMigrationWorkflow({ connect: async () => {}, invoke: async request => {
    if (fail) throw new Error(JSON.stringify(credentials));
    if (request.operation === 'targets') return { targets: [{ databaseId: 'db', name: 'Pilot' }] };
    if (request.operation === 'inventory') return { inventory: { items: [{ ...selection[0], name: 'Pilot' }], warnings: [] } };
    return { plan };
  } });
  await store.connect(); await store.inventory(credentials); await store.preview(credentials, selection, options);
  fail = true;
  await store.apply(credentials, true, true);
  assert.equal(store.getSnapshot().plan.hash, 'hash');
  assert.doesNotMatch(store.getSnapshot().error, /fixture|apiKey/);
  assert.match(store.getSnapshot().error, /retry|Retry/);
});
test('only Fabric HTTPS result links are navigable', () => {
  assert.equal(safeFabricUrl('https://app.fabric.microsoft.com/groups/one'), 'https://app.fabric.microsoft.com/groups/one');
  for (const url of ['javascript:alert(1)', 'https://evil.example', 'https://user:pass@app.fabric.microsoft.com']) assert.equal(safeFabricUrl(url), undefined);
});
test('unsupported-only plans and invalid selections never issue Apply or Preview requests', async () => {
  const { store, requests } = fixture({ ...plan, items: [{ ...plan.items[0], status: 'unsupported' }] });
  await store.connect(); await store.inventory(credentials);
  for (const invalid of [[], [...selection, ...selection], [{ kind: 'monitor', id: 'foreign' }], Array.from({ length: 11 }, (_, i) => ({ kind: 'dashboard', id: String(i) }))])
    await store.preview(credentials, invalid, options);
  assert.equal(requests.length, 2);
  await store.preview(credentials, selection, options);
  await store.apply(credentials, true, true);
  assert.equal(requests.length, 3);
  assert.deepEqual(store.getSnapshot().results, []);
});
test('partial failures remain individual results, never a blanket success', async () => {
  const items = [plan.items[0], { ...plan.items[0], id: 'two' }];
  const store = createMigrationWorkflow({
    connect: async () => {},
    invoke: async request => {
      if (request.operation === 'targets') return { targets: [{ databaseId: 'db', name: 'Pilot' }] };
      if (request.operation === 'inventory') return { inventory: { items, warnings: ['Inventory limited'] } };
      if (request.operation === 'preview') return { plan: { ...plan, items } };
      return { plan: { ...plan, items }, results: items.map((item, index) => ({ ...item, status: index ? 'failed' : 'exists' })) };
    },
  });
  await store.connect(); await store.inventory(credentials);
  await store.preview(credentials, items.map(({ kind, id }) => ({ kind, id })), options);
  await store.apply(credentials, true, true);
  assert.deepEqual(store.getSnapshot().results.map(r => r.status), ['exists', 'failed']);
});
test('incomplete server responses fail closed rather than inventing success', async () => {
  const store = createMigrationWorkflow({ connect: async () => {}, invoke: async () => ({}) });
  await store.connect();
  assert.equal(store.getSnapshot().connected, false);
  assert.match(store.getSnapshot().error, /could not be confirmed/);
});
test('changing source identity drops inventory and review without retaining keys', async () => {
  const { store } = fixture();
  await store.connect(); await store.inventory(credentials); await store.preview(credentials, selection, options);
  store.invalidate(true);
  assert.equal(store.getSnapshot().loaded, false);
  assert.equal(store.getSnapshot().plan, null);
  assert.deepEqual(store.getSnapshot().items, []);
  await store.apply(credentials, true, true);
  assert.deepEqual(store.getSnapshot().results, []);
});
