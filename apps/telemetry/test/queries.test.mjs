import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createTelemetryQueries } from '../query-bundle.mjs';

const target = { uri: 'https://example.kusto.fabric.microsoft.com', database: 'observability' };

test('browser and server share bounded queries and bundle building', async () => {
  const calls = [];
  const { fetchBundle } = createTelemetryQueries(async (csl, actualTarget) => {
    assert.equal(actualTarget, target);
    calls.push(csl);
    return [];
  });
  const bundle = await fetchBundle({ target, minutes: '999; drop table OTELLogs', historyDays: 99 });
  assert.equal(calls.length, 4);
  assert.equal(calls.filter((csl) => csl.includes('ago(360m)')).length, 3);
  assert.match(calls[3], /ago\(7d\)/);
  assert.ok(calls.every((csl) => !csl.includes('drop table')));
  assert.ok(calls.every((csl) => !csl.includes('Aiops')));
  assert.equal(bundle.schemaVersion, 1);
  assert.equal(bundle.source, 'live');
  assert.deepEqual(bundle.logs, []);
  assert.deepEqual(bundle.requestInputs, { OTELTraces: [] });
});

const combined = { ...target, sources: 'combined' };
test('combined evidence and cached history preserve source, correlation and missing signals', async () => {
  const t = new Date().toISOString();
  const calls = [];
  const queries = createTelemetryQueries(async (csl) => {
    calls.push(csl);
    if (csl.startsWith('AiopsRequests(7d)')) return [{ t, service: 'shop', sources: ['AppRequests'],
      valid: 1, requests: 1, errors: 1, avgMs: 123, p50: 123, p95: 123, p99: 123 }];
    if (csl.includes('AiopsRequests(60m)')) return [{
      source: 'AppRequests', service: 'shop', name: 'request', traceId: 't', spanId: 's', parentId: 'outside',
      spanKind: 'SPAN_KIND_SERVER', status: 'STATUS_CODE_ERROR', startTime: t, durationMs: 123,
    }];
    if (csl.startsWith('AiopsLogs(60m)')) return ['AppTraces', 'ContainerLogV2'].map((source) =>
      ({ source, service: 'shop', ts: t, traceId: 't', spanId: 's', severity: 'ERROR', body: 'failed' }));
    return [];
  });
  const history = await queries.fetchHistory({ target: combined });
  const bundle = await queries.fetchBundle({ target: combined, history });
  assert.equal(calls.length, 4);
  assert.equal(bundle.history.points[0].p95, 123);
  assert.deepEqual(bundle.history.points[0].sources, ['AppRequests']);
  assert.equal(bundle.traces[0].source, 'AppRequests');
  assert.equal(bundle.spans.t[0].logCount, 2);
  assert.deepEqual(bundle.logs.map((log) => log.source), ['AppTraces', 'ContainerLogV2']);
  assert.notEqual(bundle.logs[0].id, bundle.logs[1].id);
  assert.equal(bundle.logs[0].durationMs, 123);
  assert.equal(bundle.observations.metrics, 'no-data');
});

test('combined empty, incomplete and failed queries have distinct outcomes', async () => {
  const empty = await createTelemetryQueries(async () => []).fetchBundle({ target: combined });
  assert.ok(Object.values(empty.observations).every((state) => state === 'no-data'));
  assert.deepEqual(empty.requestInputs, { OTELTraces: [], AppRequests: [] });
  assert.deepEqual(empty.history.points, []);
  const invalid = createTelemetryQueries(async (csl) => csl.includes('AiopsRequests') ? [{ requests: 1, valid: 0 }] : []);
  await assert.rejects(invalid.fetchHistory({ target: combined }), /Incomplete combined/);
  await assert.rejects(invalid.fetchBundle({ target: combined, history: empty.history }), /Incomplete combined/);
  const failed = createTelemetryQueries(async (csl) => {
    if (csl.startsWith('AiopsLogs')) throw new Error('Mirror unavailable');
    return [];
  });
  await assert.rejects(failed.fetchBundle({ target: combined }), /Mirror unavailable/);
});

test('request inputs split a shared service by table before trace sampling without changing monitor buckets', async () => {
  const t = '2026-11-04T08:00:00.000Z';
  const later = '2026-11-04T08:00:05.000Z';
  const span = { source: 'OTELTraces', service: 'shop', startTime: t, traceId: 't', spanId: 'root',
    spanKind: 'SPAN_KIND_SERVER', status: 'STATUS_CODE_OK', durationMs: 50 };
  const queries = createTelemetryQueries(async (csl) => csl.includes('AiopsRequests(60m)') ? [
    span,
    { ...span, spanId: 'child', parentId: 'root', spanKind: 'SPAN_KIND_CLIENT', durationMs: 3000 },
    { ...span, source: 'AppRequests', spanId: 'other', parentId: 'root', durationMs: 150, status: 'STATUS_CODE_ERROR' },
    { ...span, source: 'AppRequests', startTime: later, traceId: '', spanId: '', durationMs: 20 },
  ] : []);
  const bundle = await queries.fetchBundle({ target: combined, limits: { traces: 0, errorTraces: 0, slowTraces: 0 } });
  assert.deepEqual(bundle.traces, []);
  assert.deepEqual(bundle.requestInputs, {
    OTELTraces: [{ t, service: 'shop', requests: 1, errors: 0, p95: 50 }],
    AppRequests: [{ t: later, service: 'shop', requests: 2, errors: 1, p95: 150 }],
  });
  assert.deepEqual(bundle.servicePoints.map(({ requests, errors }) => [requests, errors]), [[3, 1]]);
});

test('cached history avoids the multi-day query on refresh', async () => {
  const history = { from: '2026-11-18T00:00:00Z', to: '2026-11-25T00:00:00Z', bucketMinutes: 5, points: [] };
  const calls = [];
  const { fetchBundle } = createTelemetryQueries(async (csl) => {
    calls.push(csl);
    return [];
  });
  const bundle = await fetchBundle({ target, history: Promise.resolve(history) });
  assert.equal(calls.length, 3);
  assert.equal(bundle.history, history);
});

test('query failures are not presented as an empty successful bundle', async () => {
  const { fetchBundle } = createTelemetryQueries(async () => { throw new Error('Access denied'); });
  await assert.rejects(fetchBundle({ target }), /Access denied/);
});
