import assert from 'node:assert/strict';
import test from 'node:test';
import type { Page } from '@oncall';
import type { TelemetryBundle } from '@telemetry';
import { buildBundle } from '../../../../telemetry/bundle.mjs';
import { pageEvidence, telemetryOverview } from '../src/lib/evidence.ts';

const time = (minute: number) => `2026-11-04T08:0${minute}:00.000Z`;
const window = { windowMinutes: 60, generatedAt: time(5) };

test('live coverage keeps the latest samples per table, but counts every returned server request', () => {
  const bundle = buildBundle({
    ...window, combined: true,
    spans: [1, 2, 3].map((n) => ({
      source: 'AppRequests', service: `shop-${n}`, spanKind: 'SPAN_KIND_SERVER', startTime: time(n),
      status: n === 1 ? 'STATUS_CODE_ERROR' : 'STATUS_CODE_OK', durationMs: 10,
    })),
    logs: ['OTELLogs', 'AppTraces', 'ContainerLogV2', 'OTELLogs', 'OTELLogs'].map((source, i) => ({
      source, service: 'api', severity: 'WARN', ts: time(i), body: `message ${i}`, traceId: 'shared',
    })),
    metrics: [0, 2].map((n) => ({ name: 'latency', unit: 'ms', service: 'api', t: time(n), avgValue: n })),
  });
  const { mirror, otel } = telemetryOverview(bundle);
  assert.deepEqual(mirror.totals, { requests: 3, errors: 1 });
  assert.deepEqual(mirror.rows.map((row) => [row.source, row.service]), [
    ['AppRequests', 'shop-3'], ['AppRequests', 'shop-2'], ['ContainerLogV2', 'api'], ['AppTraces', 'api'],
  ]);
  assert.deepEqual(otel.rows.map((row) => row.source), ['OTELLogs', 'OTELLogs', 'OTELMetrics']);
  assert.equal(otel.rows[0].body, 'message 4');
  assert.equal(otel.rows[2].value, 2);
  assert.deepEqual(otel.missing, ['OTELTraces']);
  assert.deepEqual(mirror.missing, []);
});

test('OTel-only, empty combined and snapshot inputs are not interchangeable', () => {
  const input = { ...window, spans: [], logs: [{ ts: time(1), service: 'api', body: 'hello' }] };
  const { mirror, otel } = telemetryOverview(buildBundle(input));
  assert.equal(mirror, null);
  assert.equal(otel.rows[0].source, 'OTELLogs');
  const empty = telemetryOverview(buildBundle({ ...input, combined: true, logs: [] }));
  assert.deepEqual(empty.mirror.missing, ['AppRequests', 'AppTraces', 'ContainerLogV2']);
  assert.deepEqual(empty.mirror.rows, []);
  assert.equal(empty.measured, null);
  assert.equal(telemetryOverview(buildBundle({ ...input, source: 'snapshot' })), null);
});

test('combined totals use full-window measurements, not duplicate observations or the timeline sample count', () => {
  const bundle = buildBundle({
    ...window, combined: true, spans: [],
    requestSummaries: ['OTELTraces', 'AppRequests'].map((source) =>
      ({ t: time(1), source, service: 'api', requests: 4, errors: 1, p95: 27 })),
    logs: [{ ts: time(4), source: 'ContainerLogV2', severity: 'WARN', service: 'host', body: 'retry' }],
    metrics: [{ t: time(2), name: 'duration', unit: 'ms', service: 'api', avgValue: 100 }],
  });
  const { measured, timeline } = telemetryOverview({
    ...bundle,
    signalCounts: [
      { source: 'OTELTraces', t: time(1), records: 4, errors: 1, synthetic: 4 },
      { source: 'AppRequests', t: time(1), records: 2, errors: 0, synthetic: 0 },
      { source: 'OTELLogs', t: time(2), records: 120000, errors: 12, unclassified: 0 },
      { source: 'ContainerLogV2', t: time(4), records: 60, errors: 2, unclassified: 3 },
      { source: 'OTELMetrics', t: time(2), records: 480 },
    ],
    mirrorInventory: { state: 'ready', registered: ['AppRequests', 'ContainerLogV2', 'AzureMetrics', 'Heartbeat'],
      samples: [
        { source: 'Heartbeat', t: time(0), service: 'host', signal: 'heartbeat' },
        { source: 'AzureMetrics', t: time(3), service: 'host', signal: 'CPU', metricRecords: 30 },
      ], failed: [] },
  });
  assert.deepEqual(measured.total, {
    requests: 6, errors: 1, synthetic: 4, logs: 120060, errorLogs: 14, unclassified: 3, metrics: 510, latest: time(4),
  });
  assert.equal(measured.otel.metrics, 480);
  assert.equal(measured.mirror.metrics, 30);
  assert.deepEqual(timeline.map(({ origin, kind, row }) => [origin, kind, row.source]), [
    ['Azure Monitor', 'Logs', 'ContainerLogV2'], ['Azure Monitor', 'Metrics', 'AzureMetrics'],
    ['OpenTelemetry', 'Metrics', 'OTELMetrics'], ['OpenTelemetry', 'Requests', 'OTELTraces'],
    ['Azure Monitor', 'Requests', 'AppRequests'], ['External Delta', 'Other', 'Heartbeat'],
  ]);
});

test('mirror coverage separates newly observed tables, unregistered inputs, empty reads and errors', () => {
  const bundle = buildBundle({
    ...window, combined: true, spans: [],
    logs: [{ ts: time(1), source: 'AppTraces', service: 'api', severity: 'WARN', body: 'retry' }],
  });
  const sample = { source: 'Custom_CL', t: time(2), service: 'jobs', signal: 'completed' };
  const { mirror, otel } = telemetryOverview({
    ...bundle, mirrorInventory: {
      state: 'ready', registered: ['Custom_CL', 'AppTraces', 'Heartbeat', 'Syslog'], samples: [sample], failed: ['Syslog'],
    },
  });
  assert.deepEqual(mirror.rows.map((row) => row.source), ['Custom_CL', 'AppTraces']);
  assert.deepEqual(mirror.unregistered, ['AppRequests', 'ContainerLogV2']);
  assert.deepEqual(mirror.missing, ['Heartbeat']);
  assert.deepEqual(mirror.inventory.failed, ['Syslog']);
  assert.deepEqual(mirror.totals, { requests: 0, errors: 0 });
  assert.deepEqual(otel.rows, []);
  const failed = telemetryOverview({ ...bundle, mirrorInventory: { state: 'error' } }).mirror;
  assert.deepEqual(failed.missing, []);
  assert.deepEqual(failed.unregistered, []);
  assert.equal(failed.rows[0].body, 'retry');
});

test('bounds evidence by alert and detail window while correlating downstream logs by trace ID', () => {
  const now = Date.parse('2026-12-17T20:00:00Z');
  const recent = new Date(now - 60_000).toISOString();
  const old = new Date(now - 2 * 60 * 60_000).toISOString();
  const bundle = {
    generatedAt: new Date(now).toISOString(), windowMinutes: 60,
    traces: [
      { traceId: 'matching', start: recent, services: ['checkout', 'payment'] },
      { traceId: 'unrelated', start: recent, services: ['shipping'] },
      { traceId: 'old', start: old, services: ['checkout'] },
    ],
    logs: [
      { id: 'correlated', ts: recent, service: 'payment', traceId: 'matching' },
      { id: 'same-service', ts: recent, service: 'checkout', traceId: '' },
      { id: 'unrelated', ts: recent, service: 'shipping', traceId: 'unrelated' },
    ],
    metrics: [{ name: 'requests', points: [{ t: recent, service: 'checkout', value: 5 }, { t: recent, service: 'shipping', value: 10 }] }],
  } as TelemetryBundle;
  const page = { service: 'checkout', triggeredAt: now - 10 * 60_000, resolvedAt: null } as Page;
  const evidence = pageEvidence(bundle, page);
  assert.deepEqual(evidence.traces.map((trace) => trace.traceId), ['matching']);
  assert.deepEqual(evidence.logs.map((log) => log.id), ['correlated', 'same-service']);
  assert.equal(evidence.metrics[0].point.value, 5);
  assert.deepEqual(pageEvidence(bundle, { ...page, triggeredAt: now - 3 * 60 * 60_000, resolvedAt: now - 2 * 60 * 60_000 }), { traces: [], logs: [], metrics: [] });
  assert.deepEqual(bundle.traces.map((trace) => trace.traceId), ['matching', 'unrelated', 'old']);
  const bounded = pageEvidence({
    ...bundle,
    traces: Array.from({ length: 12 }, (_, index) => ({ ...bundle.traces[0], traceId: `trace-${index}` })),
    logs: Array.from({ length: 25 }, (_, index) => ({ ...bundle.logs[1], id: `log-${index}` })),
  }, page);
  assert.equal(bounded.traces.length, 5);
  assert.equal(bounded.logs.length, 10);
});
