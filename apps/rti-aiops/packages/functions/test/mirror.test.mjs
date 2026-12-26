import assert from 'node:assert/strict';
import { test } from 'node:test';
import { runMirror } from '../dist/rti-aiops/packages/functions/src/mirror.js';
import { GUIDS, json } from './sre-harness.mjs';

const workspaceId = GUIDS.workspace;
const catalogId = '77777777-7777-4777-8777-777777777777';
const operation = '88888888-8888-4888-8888-888888888888';
const root = `https://api.fabric.microsoft.com/v1/workspaces/${workspaceId}/mirroredCatalogs`;
const item = `${root}/${catalogId}`;
const poll = `https://api.fabric.microsoft.com/v1/operations/${operation}`;
const catalog = {
  type: 'MirroredCatalog', workspaceId, id: catalogId, displayName: 'Monitor',
  properties: { sourceType: 'AzureMonitorMirroredCatalog', connectionId: 'not-for-the-browser' },
};
const ctx = {
  baseUrl: `https://cluster.pbidedicated.windows.net/v1/workspaces/${workspaceId}/appbackends/${GUIDS.caller}/`,
  user: { id: 'fixture' }, Tokens: { Fabric: 'fixture-token' },
  Secrets: { AIOPS_MIRROR_REFRESH_OPERATORS: 'operator@fixture.test' },
  getClaims: () => ({ sub: 'fixture', role: 'Authenticated', email: 'Operator@fixture.test' }),
};

async function invoke(input, replies = [], overrides = {}) {
  const calls = [];
  const delays = [];
  const request = JSON.stringify({ workspaceId, catalogId, ...input });
  const result = await runMirror({ ...ctx, ...overrides }, request, async (url, init) => {
    calls.push({ url, ...init });
    return replies.shift();
  }, async (ms) => { delays.push(ms); });
  for (const call of calls) {
    assert.equal(call.headers.Authorization, 'Bearer fixture-token');
    assert.equal(call.headers['x-ms-fabric-skill'], 'azmon-mirroredcatalogs-operations-cli');
    assert.equal(call.redirect, 'error');
  }
  assert.doesNotMatch(JSON.stringify(result), /fixture-token|not-for-the-browser|operator@fixture/i);
  return { result, calls: calls.map(({ method, url }) => `${method} ${url}`), delays };
}

test('discovery lists only Azure Monitor catalog item IDs, and reads work without refresh permission', async () => {
  const other = { ...catalog, properties: { sourceType: 'DremioIcebergCatalog' } };
  const { calls, result } = await invoke({ action: 'catalogs', catalogId: '' }, [
    json({ value: [other], continuationToken: 'a+/=' }), json({ value: [catalog] }),
  ], { Secrets: {} });
  assert.deepEqual(calls, [`GET ${root}`, `GET ${root}?continuationToken=a%2B%2F%3D`]);
  assert.deepEqual(result.catalogs, [{ id: catalogId, displayName: 'Monitor' }]);
  assert.match(result.refreshIssue, /AIOPS_MIRROR_REFRESH_OPERATORS/);

  const status = { status: 'Running', lastSyncDateTime: '2026-03-19T02:12:58.5404355Z' };
  const read = await invoke({ action: 'status' }, [json(catalog), json(status)], { Secrets: {} });
  assert.deepEqual(read.calls, [`GET ${item}`, `GET ${item}/mirroringStatus`]);
  assert.deepEqual(read.result, { action: 'status', status });
});

test('table status follows all pages and retains failed and not-yet-synced tables without raw errors', async () => {
  const url = `${item}/tablesMirroringStatus`;
  const first = { name: 'Syslog', schemaName: 'dbo', status: 'Stopped', lastSyncDateTime: null };
  const failed = { name: 'Custom_CL', schemaName: 'dbo', status: 'Failed', error: { errorCode: 'InvalidInput', message: 'not-for-the-browser' } };
  const { result, calls } = await invoke({ action: 'tables' }, [
    json(catalog), json({ value: [first], continuationUri: `${url}?continuationToken=n%2B1` }),
    json({ value: [failed], continuationToken: null }),
  ]);
  assert.deepEqual(calls, [`GET ${item}`, `GET ${url}`, `GET ${url}?continuationToken=n%2B1`]);
  assert.deepEqual(result.tables, [
    { ...first, lastUpdateDateTime: null },
    { schemaName: 'dbo', name: 'Custom_CL', status: 'Failed', lastSyncDateTime: null, lastUpdateDateTime: null, errorCode: 'InvalidInput' },
  ]);
  const unsafe = await invoke({ action: 'tables' }, [
    json(catalog), json({ value: [first], continuationUri: 'https://elsewhere.invalid/next' }),
  ]);
  assert.equal(unsafe.result.action, 'error');
  assert.deepEqual(unsafe.calls, [`GET ${item}`, `GET ${url}`]);
});

test('server requires a signed-in operator, explicit confirmation and the app workspace before refreshing', async () => {
  const refresh = { action: 'refresh', confirmed: true };
  for (const [request, overrides] of [
    [{ ...refresh, confirmed: 'true' }], [{ ...refresh, workspaceId: GUIDS.tenant }],
    [{ ...refresh, catalogId: `${catalogId}/other` }], [{ ...refresh, action: 'delete' }],
    [refresh, { user: { id: '' } }], [refresh, { Secrets: {} }], [refresh, { Secrets: { AIOPS_MIRROR_REFRESH_OPERATORS: '*' } }],
    [refresh, { getClaims: () => ({ ...ctx.getClaims(), email: 'viewer@fixture.test' }) }],
  ]) {
    const { result, calls } = await invoke(request, [], overrides);
    assert.equal(result.action, 'error');
    assert.deepEqual(calls, []);
  }
  for (const wrongItem of [{ ...catalog, workspaceId: GUIDS.tenant }, { ...catalog, id: GUIDS.caller }, { ...catalog, properties: { sourceType: 'Other' } }]) {
    const { calls, result } = await invoke(refresh, [json(wrongItem)]);
    assert.deepEqual(calls, [`GET ${item}`]);
    assert.equal(result.action, 'error');
  }
});

test('authenticated refresh is opt-in, checks the platform role and subject, and still requires confirmation', async () => {
  const policy = {
    Secrets: { AIOPS_MIRROR_REFRESH_OPERATORS: 'authenticated' },
    getClaims: () => ({ sub: 'fixture', role: 'Authenticated' }),
  };
  const request = { action: 'refresh', confirmed: true };
  const allowed = await invoke(request, [json(catalog), new Response(null, { status: 200 })], policy);
  assert.deepEqual(allowed.result, { action: 'refresh', state: 'completed' });
  const discovery = await invoke({ action: 'catalogs', catalogId: '' }, [json({ value: [catalog] })], policy);
  assert.equal(discovery.result.refreshIssue, null);
  for (const claims of [{}, { sub: 'fixture', role: 'Anonymous' }, { sub: 'other', role: 'Authenticated' }]) {
    const denied = await invoke({ ...request, role: 'Authenticated' }, [], { ...policy, getClaims: () => claims });
    assert.equal(denied.result.action, 'error');
    assert.deepEqual(denied.calls, []);
  }
  assert.deepEqual((await invoke({ action: 'refresh' }, [], policy)).calls, []);
});

test('refresh accepts empty 200 and polls a 202 using Retry-After without posting twice', async () => {
  const request = { action: 'refresh', confirmed: true };
  const calls = [`GET ${item}`, `POST ${item}/refreshCatalogMetadata`];
  const immediate = await invoke(request, [json(catalog), new Response(null, { status: 200 })]);
  assert.deepEqual(immediate.calls, calls);
  assert.deepEqual(immediate.result, { action: 'refresh', state: 'completed' });
  const asyncRefresh = await invoke(request, [
    json(catalog), new Response(null, { status: 202, headers: { Location: poll, 'Retry-After': '7' } }),
    json({ status: 'Running' }, 200, { 'Retry-After': '3' }), json({ status: 'Succeeded' }),
  ]);
  assert.deepEqual(asyncRefresh.calls, [...calls, `GET ${poll}`, `GET ${poll}`]);
  assert.deepEqual(asyncRefresh.delays, [7000, 3000]);
  assert.deepEqual(asyncRefresh.result, immediate.result);
});

test('unconfirmed or failed refreshes never look completed and HTTP errors keep only safe diagnostics', async () => {
  const request = { action: 'refresh', confirmed: true };
  const pending = await invoke(request, [json(catalog), new Response(null, { status: 202, headers: { Location: 'https://elsewhere.invalid/' } })]);
  assert.deepEqual(pending.calls, [`GET ${item}`, `POST ${item}/refreshCatalogMetadata`]);
  assert.deepEqual(pending.result, { action: 'refresh', state: 'pending' });
  const lost = await invoke(request, [
    json(catalog), new Response(null, { status: 202, headers: { Location: poll } }),
    json({ errorCode: 'NotFound', message: 'not-for-the-browser' }, 404),
  ]);
  assert.deepEqual(lost.calls, [...pending.calls, `GET ${poll}`]);
  assert.deepEqual(lost.result, pending.result);
  const failure = await invoke(request, [
    json(catalog), new Response(null, { status: 202, headers: { 'x-ms-operation-id': operation } }),
    json({ status: 'Failed', error: { errorCode: 'InvalidInput', message: 'not-for-the-browser' } }),
  ]);
  assert.equal(failure.result.action, 'error');
  assert.match(failure.result.message, /InvalidInput/);
  const missing = await invoke({ action: 'status' }, [json({ errorCode: 'ItemNotFound', message: 'not-for-the-browser' }, 404)]);
  assert.match(missing.result.message, /404.*ItemNotFound.*item ID/);
});
