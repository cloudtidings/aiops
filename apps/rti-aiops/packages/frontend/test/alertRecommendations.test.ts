import assert from 'node:assert/strict';
import test from 'node:test';
import { draftToMonitor, emptyDraft, rosterUser, teamFromRecord, validatePolicy, withViewerRecipients } from '@rti-mock/oncall';
import { analyzeTraceSeries, relatedAlert } from '../src/lib/alertRecommendations.ts';
import { recommendOnCall } from '../src/lib/onCallRecommendations.ts';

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

const user = rosterUser({
  UserId: '11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222',
  Name: 'Responder', Email: 'responder@fixture.test', TimeZone: 'UTC', Teams: [], Preferences: { high: [], low: [] },
});
const team = teamFromRecord({
  id: 'store', name: 'Store', handle: 'store', services: ['checkout', 'payment'],
  memberIds: [user.id], chatChannel: '', escalationPolicyId: '',
});
const schedule = {
  id: 'primary', name: 'Primary', timezone: 'UTC', teamId: team.id, layers: [],
  overrides: [{ id: 'cover', userId: user.id, start: now, end: now + 60_000, note: '' }],
};
const directory = { teams: [team], users: [user], schedules: [schedule], pages: [], policies: [] };

test('AI groups unusual signals into one reviewable page per service and one policy per owning team', () => {
  const { recommendations } = analyzeTraceSeries([
    ...history, sample(1, 18, 1),
    ...history.map((point) => ({ ...point, Signal: 'p95_latency' })), sample(2, 120, 1, 'p95_latency'),
    ...history.map((point) => ({ ...point, Service: 'payment', Signal: 'request_rate' })),
    { ...sample(3, 1, -1, 'request_rate'), Service: 'payment' },
  ], now);
  const { pages, escalations } = recommendOnCall(recommendations, directory, now);
  assert.deepEqual(pages.map(({ service, urgency, team }) => [service, urgency, team?.id]), [
    ['checkout', 'high', 'store'], ['payment', 'low', 'store'],
  ]);
  assert.match(pages[0].description, /18%.*5%/);
  assert.match(pages[0].description, /120 ms/);
  assert.match(pages[1].description, /1 req\/min/);
  assert.equal(escalations.length, 1);
  const draft = validatePolicy(escalations[0].draft!, directory);
  assert.equal(draft.teamId, team.id);
  assert.deepEqual(draft.steps.map((step) => step.targets), [
    [{ kind: 'schedule', id: schedule.id }], [{ kind: 'team', id: team.id }],
  ]);
  assert.equal(draft.resolveAfterExhausted, false);
  assert.deepEqual(recommendOnCall([], directory, now), { pages: [], escalations: [] });
});

test('page and policy recommendations link existing records instead of duplicating them', () => {
  const { recommendations } = analyzeTraceSeries([...history, sample(1, 18, 1)], now);
  const saved = recommendOnCall(recommendations, directory, now).escalations[0].draft!;
  const open = { id: 42, service: 'checkout', status: 'acknowledged' as const, resolvedAt: null };
  const existing = recommendOnCall(recommendations, { ...directory, pages: [open], policies: [saved] }, now);
  assert.equal(existing.pages[0].existing?.id, open.id);
  assert.equal(existing.escalations[0].existing?.id, saved.id);
  assert.equal(existing.escalations[0].draft, undefined);
  const resolved = { ...open, status: 'resolved' as const, resolvedAt: now };
  assert.equal(recommendOnCall(recommendations, { ...directory, pages: [resolved] }, now).pages[0].existing?.id, open.id);
  assert.equal(recommendOnCall(recommendations, { ...directory, pages: [resolved, open] }, now).pages[0].existing?.status, 'acknowledged');
  assert.equal(recommendOnCall(recommendations, { ...directory, pages: [{ ...resolved, resolvedAt: now - 3_600_000 }] }, now).pages[0].existing, undefined);
});

test('missing ownership, invalid links and unavailable responders never become invented escalation targets', () => {
  const { recommendations } = analyzeTraceSeries([...history, sample(1, 18, 1)], now);
  const unowned = recommendOnCall(recommendations, { ...directory, teams: [{ ...team, services: [] }] }, now);
  assert.equal(unowned.pages[0].team, undefined);
  assert.deepEqual(unowned.escalations, []);
  const assigned = recommendOnCall(recommendations, { ...directory, teams: [{ ...team, escalationPolicyId: 'missing' }] }, now);
  assert.equal(assigned.escalations[0].draft, undefined);
  assert.equal(recommendOnCall(recommendations, { ...directory, users: [] }, now).escalations[0].draft, undefined);
  const afterShift = recommendOnCall(recommendations, directory, now + 60_000);
  assert.deepEqual(afterShift.escalations[0].draft?.steps.map((step) => step.targets), [[{ kind: 'team', id: team.id }]]);
});
