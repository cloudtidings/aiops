import assert from 'node:assert/strict';
import test from 'node:test';
import { loadServerRequests, serverRequestsKql, summarizeRequests } from '../src/lib/analytics.ts';

const asOf = '2026-12-03T00:00:00Z';
const row = {
  service: 'gateway', t: '2026-12-02T23:00:00Z', asOf, requests: 4, errors: 1,
  synthetic: 3, totalMs: 100, p95: 52, invalid: 0,
};

test('Analytics weights individual server spans, retains measured percentiles and reports synthetic traffic', async () => {
  const { records } = await loadServerRequests({ query: async (kql) => {
    assert.match(kql, /StartTime >= ago\(7d\).*SpanKind == 'SPAN_KIND_SERVER'/);
    return [row, { ...row, service: 'checkout', t: asOf, requests: 1, errors: 0, synthetic: 1, totalMs: 200, p95: 200 }];
  } }, '7d');
  assert.deepEqual(summarizeRequests(records), {
    requests: 5, errors: 1, synthetic: 4, meanMs: 60, latest: Date.parse(asOf), asOf,
  });
  assert.deepEqual(records.map(({ p95 }) => p95), [52, 200]);
});

test('empty results, unavailable queries and invalid or partial aggregates stay distinct', async () => {
  assert.equal(summarizeRequests((await loadServerRequests({ query: async () => [] }, '24h')).records), null);
  await assert.rejects(loadServerRequests({ query: async () => { throw new Error('Access denied'); } }, '30d'), /Access denied/);
  for (const patch of [{ errors: 5 }, { synthetic: -1 }, { t: '2026-11-30T00:00:00Z' }, { invalid: 1 },
    { p95: null }, { totalMs: NaN }, { requests: 0 }]) {
    await assert.rejects(loadServerRequests({ query: async () => [{ ...row, ...patch }] }, '24h'), /invalid server span/);
  }
  await assert.rejects(loadServerRequests({ query: async () => [row, row] }, '24h'), /invalid server span/);
  await assert.rejects(loadServerRequests({ query: async () => Array(1001).fill(row) }, '30d'), /Too many services/);
  // @ts-expect-error Untrusted range strings must also be rejected at runtime.
  assert.throws(() => serverRequestsKql('1h'), /supported Analytics time range/);
});
