import assert from 'node:assert/strict';
import test from 'node:test';
import { draftToMonitor, emptyDraft, withViewerRecipients } from '@rti-mock/oncall';
import { analyzeTraceSeries, relatedAlert } from '../src/lib/alertRecommendations.ts';

const now = Date.parse('2026-06-18T14:05:00Z');
const asOf = now - 5 * 60_000;
function sample(index: number, value: number, flag = 0, signal = 'error_rate') {
  return {
    Service: 'checkout', Signal: signal, Time: new Date(asOf - index * 5 * 60_000).toISOString(),
    Value: value, Flag: flag, Expected: 5, AsOf: new Date(asOf).toISOString(),
  };
}
const history = Array.from({ length: 50 }, (_, i) => sample(i + 13, 4 + (i % 3)));

test('both detectors must agree; the held-out hour cannot teach the browser to accept the spike', () => {
  const spike = sample(1, 18, 1);
  const sustained = Array.from({ length: 12 }, (_, i) => sample(i + 1, 18, 1));
  const { evaluated, recommendations } = analyzeTraceSeries([...sustained, ...history], now);
  assert.equal(evaluated, 1);
  assert.equal(recommendations.length, 1);
  const rule = recommendations[0];
  assert.deepEqual([rule.service, rule.signal, rule.comparison, rule.trainingSize], ['checkout', 'error_rate', 'above', 50]);
  assert.ok(rule.alert > 6 && rule.alert <= spike.Value, 'threshold in percent, between normal and observed');
  assert.equal(rule.time, Date.parse(spike.Time));
  for (const row of [sample(1, 18, 0), sample(1, 6, 1), sample(1, 1, -1)]) {
    assert.deepEqual(analyzeTraceSeries([...history, row], now).recommendations, []);
  }
});

test('the local model learns from each service and signal independently, including low traffic', () => {
  const rate = history.map((point) => ({ ...point, Signal: 'request_rate' }));
  const latency = history.map((point) => ({ ...point, Signal: 'p95_latency', Service: 'payment' }));
  const rows = [...rate, ...latency, sample(2, 1, -1, 'request_rate'), sample(3, 20, 1, 'request_rate'),
    { ...sample(1, 160, 1, 'p95_latency'), Service: 'payment' }, sample(4, 80, 1, 'p95_latency')];
  const { recommendations } = analyzeTraceSeries(rows, now);
  assert.deepEqual(recommendations.map((rule) => [rule.service, rule.signal, rule.comparison]), [
    ['payment', 'p95_latency', 'above'], ['checkout', 'request_rate', 'below'], ['checkout', 'request_rate', 'above'],
  ]);
  assert.ok(recommendations[1].alert > 1 && recommendations[1].alert < 4);
  const noisy = history.map((point, i) => ({ ...point, Value: Math.min(i * 2, 86) }));
  assert.deepEqual(analyzeTraceSeries([...noisy, sample(1, 87, 1)], now).recommendations, [], 'within learned neighbour radius');
  assert.equal(analyzeTraceSeries([...noisy, sample(1, 99, 1)], now).recommendations.length, 1);
});

test('sparse, stale, inconsistent or missing results do not become recommendations', () => {
  assert.equal(analyzeTraceSeries([], now).evaluated, 0);
  assert.equal(analyzeTraceSeries(history, now).evaluated, 0);
  assert.equal(analyzeTraceSeries([...history.slice(0, 10), sample(1, 50, 1)], now).evaluated, 0);
  assert.throws(() => analyzeTraceSeries(history, now + 60 * 60_000), /not current/);
  assert.throws(() => analyzeTraceSeries([...history, history[0]], now), /duplicate/);
  for (const bad of [{ Service: 'unknown' }, { Value: null }, { Value: 101 }, { Expected: NaN }, { Flag: 2 }, { Time: new Date(now).toISOString() }]) {
    assert.throws(() => analyzeTraceSeries([...history, { ...sample(1, 50, 1), ...bad }], now), /Unexpected/);
  }
});

test('review matches stopped and running Fabric rules, not unrelated or local-only monitors', () => {
  const [suggestion] = analyzeTraceSeries([...history, sample(1, 50, 1)], now).recommendations;
  const email = 'viewer@fixture.test';
  const local = draftToMonitor(withViewerRecipients(emptyDraft('owning-team', email), email), 1000000, 'viewer', now);
  const saved = { ...local, authored: { ...local.authored!, enabled: false, fabric: { itemId: 'item', workspaceId: 'ws', url: '', revision: '1' } } };
  assert.equal(relatedAlert([local, { ...saved, comparison: 'below' }, { ...saved, service: 'payment' }], suggestion), undefined);
  assert.equal(relatedAlert([saved], suggestion), saved);
  saved.authored.enabled = true;
  assert.equal(relatedAlert([saved], suggestion), saved);
});
