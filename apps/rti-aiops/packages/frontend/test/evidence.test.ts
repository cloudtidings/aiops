import assert from 'node:assert/strict';
import test from 'node:test';
import type { Page } from '@oncall';
import type { TelemetryBundle } from '@telemetry';
import { pageEvidence } from '../src/lib/evidence.ts';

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
