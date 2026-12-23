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
test('combined queries return OpenTelemetry evidence before any mirror is registered', async () => {
  const t = new Date().toISOString();
  const queries = createTelemetryQueries(async (csl) => {
    if (csl.startsWith('AiopsRequests(7d)')) return [{ t, service: 'api', sources: ['OTELTraces'],
      requests: 1, valid: 1, errors: 0, avgMs: 12, p50: 12, p95: 12, p99: 12 }];
    if (csl.startsWith('AiopsRequestSources(60m)')) return [{ t, service: 'api', source: 'OTELTraces',
      requests: 1, valid: 1, errors: 0, p95: 12 }];
    if (csl.includes('AiopsRequests(60m)')) return [{ source: 'OTELTraces', service: 'api', traceId: 't', spanId: 's',
      spanKind: 'SPAN_KIND_SERVER', status: 'STATUS_CODE_OK', startTime: t, durationMs: 12 }];
    if (csl.startsWith('AiopsLogs(60m)')) return [{ source: 'OTELLogs', service: 'api', ts: t,
      traceId: 't', spanId: 's', severity: 'INFO', body: 'ready' }];
    return [];
  });
  const bundle = await queries.fetchBundle({ target: combined });
  assert.deepEqual(bundle.requestInputs.AppRequests, []);
  assert.deepEqual(bundle.mirrorInventory, { state: 'ready', registered: [], samples: [], failed: [] });
  assert.equal(bundle.requestInputs.OTELTraces[0].requests, 1);
  assert.deepEqual(bundle.history.points[0].sources, ['OTELTraces']);
  assert.equal(bundle.logs[0].source, 'OTELLogs');
  assert.equal(bundle.spans.t[0].logCount, 1);
});

test('combined evidence and cached history preserve source, correlation and missing signals', async () => {
  const t = new Date().toISOString();
  const calls = [];
  const queries = createTelemetryQueries(async (csl) => {
    calls.push(csl);
    if (csl.startsWith('.show external tables')) return ['AppRequests', 'AppTraces', 'ContainerLogV2'].map((TableName) => ({ TableName }));
    if (csl.startsWith('AiopsRequests(7d)')) return [{ t, service: 'shop', sources: ['AppRequests'],
      valid: 1, requests: 1, errors: 1, avgMs: 123, p50: 123, p95: 123, p99: 123 }];
    if (csl.startsWith('AiopsRequestSources(60m)')) return [{ t, source: 'AppRequests', service: 'shop',
      valid: 1, requests: 1, errors: 1, p95: 123 }];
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
  assert.equal(calls.length, 6);
  assert.ok(!calls.some((csl) => csl.includes('external_table(')), 'do not read already sampled sources twice');
  assert.equal(bundle.history.points[0].p95, 123);
  assert.deepEqual(bundle.history.points[0].sources, ['AppRequests']);
  assert.equal(bundle.traces[0].source, 'AppRequests');
  assert.equal(bundle.spans.t[0].logCount, 2);
  assert.deepEqual(bundle.logs.map((log) => log.source), ['AppTraces', 'ContainerLogV2']);
  assert.notEqual(bundle.logs[0].id, bundle.logs[1].id);
  assert.equal(bundle.logs[0].durationMs, 123);
  assert.equal(bundle.observations.metrics, 'no-data');
});

test('combined overview checks every registration beyond one batch, including logs hidden by the detail cap', async () => {
  const t = '2026-11-04T08:00:00Z';
  const registered = ['AppTraces', 'Heartbeat', 'My-Logs.v2_CL', ...Array.from({ length: 10 }, (_, i) => `Custom${i}_CL`)].sort();
  const checked = [];
  const queries = createTelemetryQueries(async (csl) => {
    if (csl.startsWith('.show external tables')) return registered.map((TableName) => ({ TableName }));
    if (csl.startsWith('AiopsLogs')) return [{ source: 'AppTraces', service: 'api', ts: t, severity: 'INFO', body: 'ready' }];
    if (!csl.includes('external_table(')) return [];
    const names = [...csl.matchAll(/external_table\('([^']+)'\)/g)].map((match) => match[1]);
    checked.push(...names);
    assert.equal(csl.match(/ago\(360m\)/g).length, names.length);
    assert.equal(csl.match(/top 2 by TimeGenerated desc/g).length, names.length);
    return names.filter((name) => name !== 'Heartbeat').map((source) => ({ source, t, service: 'api', signal: 'ready' }));
  });
  const bundle = await queries.fetchBundle({ target: combined, minutes: 900, limits: { logs: 0, errorLogs: 0 } });
  assert.deepEqual(checked, registered);
  assert.deepEqual(bundle.mirrorInventory.registered, registered);
  assert.deepEqual(bundle.mirrorInventory.samples.map((row) => row.source), registered.filter((name) => name !== 'Heartbeat'));
  assert.deepEqual(bundle.mirrorInventory.failed, []);
  assert.equal(bundle.totals.logs, 1);
  assert.deepEqual(bundle.history.points, []);
});

test('unsafe names and denied tables do not hide accessible mirror samples or masquerade as empty', async () => {
  const unsafe = "bad') | count //";
  const sample = { source: 'Syslog', t: '2026-11-04T08:00:00Z', service: 'host', signal: 'started' };
  const reads = [];
  const queries = createTelemetryQueries(async (csl) => {
    if (csl.startsWith('.show external tables')) return [unsafe, 'Denied', 'Syslog'].map((TableName) => ({ TableName }));
    if (!csl.includes('external_table(')) return [];
    reads.push(csl);
    if (csl.includes("'Denied'")) throw Object.assign(new Error('Forbidden'), { status: 403 });
    return [sample];
  });
  const { mirrorInventory } = await queries.fetchBundle({ target: combined });
  assert.ok(reads.every((csl) => !csl.includes(unsafe)));
  assert.deepEqual(mirrorInventory.failed.sort(), ['Denied', unsafe]);
  assert.deepEqual(mirrorInventory.samples, [sample]);
});

test('mirror discovery failure is visible, not an empty registration list; cancellation still aborts refresh', async () => {
  let failure = new Error('Unavailable');
  const queries = createTelemetryQueries(async (csl) => {
    if (csl.startsWith('.show external tables')) throw failure;
    return [];
  });
  assert.deepEqual((await queries.fetchBundle({ target: combined })).mirrorInventory, { state: 'error' });
  failure = new DOMException('Cancelled', 'AbortError');
  await assert.rejects(queries.fetchBundle({ target: combined }), { name: 'AbortError' });
  assert.equal((await queries.fetchBundle({ target: combined, source: 'snapshot' })).mirrorInventory, undefined);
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

test('both panels retain a shared request while combined service buckets count it once', async () => {
  const t = '2026-11-04T08:00:00.000Z';
  const later = '2026-11-04T08:00:05.000Z';
  const span = { source: 'OTELTraces', service: 'shop', startTime: t, traceId: 't', spanId: 'root',
    spanKind: 'SPAN_KIND_SERVER', status: 'STATUS_CODE_OK', durationMs: 50 };
  const queries = createTelemetryQueries(async (csl) => {
    if (csl.startsWith('AiopsRequestSources(60m)')) {
      assert.match(csl, /by source=Source, service=/);
      return [
        { t, source: 'OTELTraces', service: 'shop', requests: 1, valid: 1, errors: 0, p95: 50 },
        { t: later, source: 'AppRequests', service: 'shop', requests: 3, valid: 3, errors: 1, p95: 150 },
      ];
    }
    if (csl.includes('AiopsRequests(60m)')) return [
      span, // The mirrored copy of t/root is absent from the deduplicated detail query.
      { ...span, spanId: 'child', parentId: 'root', spanKind: 'SPAN_KIND_CLIENT', durationMs: 3000 },
      { ...span, source: 'AppRequests', spanId: 'other', parentId: 'root', durationMs: 150, status: 'STATUS_CODE_ERROR' },
      { ...span, source: 'AppRequests', startTime: later, traceId: '', spanId: '', durationMs: 20 },
    ];
    return [];
  });
  const bundle = await queries.fetchBundle({ target: combined, limits: { traces: 0, errorTraces: 0, slowTraces: 0 } });
  assert.deepEqual(bundle.traces, []);
  assert.deepEqual(bundle.requestInputs, {
    OTELTraces: [{ t, service: 'shop', requests: 1, errors: 0, p95: 50 }],
    AppRequests: [{ t: later, service: 'shop', requests: 3, errors: 1, p95: 150 }],
  });
  assert.deepEqual(bundle.servicePoints.map(({ requests, errors }) => [requests, errors]), [[3, 1]]);
});

test('a full page of client spans cannot hide server requests from the live source panels', async () => {
  const t = '2026-11-04T08:00:00.000Z';
  const details = Array(80_000).fill({ source: 'OTELTraces', service: 'api', startTime: t,
    spanKind: 'SPAN_KIND_CLIENT', status: 'STATUS_CODE_OK', durationMs: 1 });
  const summary = { t, service: 'api', requests: 92_000, errors: 17, p95: 52 };
  for (const profile of [combined, target]) {
    const source = profile === combined ? 'AppRequests' : 'OTELTraces';
    const queries = createTelemetryQueries(async (csl) => {
      if (csl.includes('80000')) return details;
      if (!csl.includes('AiopsRequestSources') && !csl.includes('OTELTraces')) return [];
      assert.match(csl, profile === combined ? /AiopsRequestSources\(60m\)[\s\S]*where not\(Finite\)/ : /ago\(60m\).*SPAN_KIND_SERVER/);
      assert.match(csl, /summarize/);
      assert.doesNotMatch(csl, /\b(take|top)\b/);
      return [{ ...summary, source, valid: summary.requests }];
    });
    const bundle = await queries.fetchBundle({ target: profile, history: { points: [] } });
    assert.deepEqual(bundle.requestInputs[source], [summary]);
    if (profile === combined) assert.equal(bundle.observations.requests, 'observed');
    else assert.equal(bundle.requestInputs.AppRequests, undefined);
  }
  const invalid = createTelemetryQueries(async (csl) => {
    if (csl.includes('80000')) return details;
    return csl.includes('AiopsRequestSources') ? [{ ...summary, source: 'AppRequests', valid: 3 }] : [];
  });
  await assert.rejects(invalid.fetchBundle({ target: combined, history: { points: [] } }), /Incomplete.*request/);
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
