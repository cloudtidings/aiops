import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseHash, paths, sectionOf } from '../src/lib/router.ts';

test('removed comparison and assistant routes are not available', () => {
  for (const hash of ['#/compare', '#/compare/123', '#/assistant']) {
    const { route } = parseHash(hash);
    assert.deepEqual(route, { name: 'notFound', path: hash.slice(1) });
    assert.equal(sectionOf(route), null);
  }
});

test('on-call pages and rule editing remain available', () => {
  assert.deepEqual(parseHash('#/pages/123').route, { name: 'page', id: 123 });
  assert.deepEqual(parseHash('#/rules/456/edit').route, { name: 'ruleEdit', id: 456 });
  const { route } = parseHash(`#${paths.ruleRecommendations()}`);
  assert.deepEqual(route, { name: 'ruleRecommendations' });
  assert.equal(sectionOf(route), 'rules');
  assert.equal(parseHash('#/rules/recommend/edit').route.name, 'notFound');
  assert.deepEqual(parseHash(`#${paths.ruleNew(123)}`).route, { name: 'ruleNew', from: 123 });
});

test('page and escalation recommendations have a separate view under Settings', () => {
  const { route } = parseHash(`#${paths.onCallRecommendations()}`);
  assert.deepEqual(route, { name: 'onCallRecommendations' });
  assert.equal(sectionOf(route), 'settings');
  assert.deepEqual(parseHash(`#${paths.settings()}`).route, { name: 'settings' });
});

test('live telemetry and log search have distinct tabs without changing the on-call landing page', () => {
  assert.deepEqual(parseHash('').route, { name: 'overview' });
  for (const [name, path] of [['telemetry', paths.telemetry()], ['dataAgent', paths.dataAgent()]]) {
    const { route } = parseHash(`#${path}`);
    assert.deepEqual(route, { name });
    assert.equal(sectionOf(route), name);
    assert.equal(parseHash(`#${path}/extra`).route.name, 'notFound');
  }
});

test('SRE Agent has its own navigation route and deep links to one investigation', () => {
  const { route } = parseHash(`#${paths.sreAgent()}`);
  assert.deepEqual(route, { name: 'sreAgent', id: null });
  assert.equal(sectionOf(route), 'sreAgent');
  const id = 'a1'.repeat(16);
  assert.deepEqual(parseHash(`#${paths.sreAgent(id)}`).route, { name: 'sreAgent', id });
  for (const bad of [`/sre-agent/not-an-id`, `/sre-agent/${id}/extra`, `/sre-agent/${id.toUpperCase()}`]) assert.equal(parseHash(`#${bad}`).route.name, 'notFound');
});

test('team setup is reachable before the generic team-detail route', () => {
  const { route } = parseHash(`#${paths.teamSetup()}`);
  assert.deepEqual(route, { name: 'teamSetup' });
  assert.equal(sectionOf(route), 'teams');
  assert.deepEqual(parseHash('#/teams/real-team').route, { name: 'team', id: 'real-team' });
});

test('policy setup and direct editing resolve before generic escalation details', () => {
  assert.deepEqual(parseHash(`#${paths.policySetup()}`).route, { name: 'policySetup', id: null });
  const { route } = parseHash(`#${paths.policySetup('real-policy')}`);
  assert.deepEqual(route, { name: 'policySetup', id: 'real-policy' });
  assert.equal(sectionOf(route), 'escalations');
  assert.deepEqual(parseHash('#/escalations/real-policy').route, { name: 'escalation', id: 'real-policy' });
});

test('schedule setup and direct editing resolve before generic schedule details', () => {
  assert.deepEqual(parseHash(`#${paths.scheduleSetup()}`).route, { name: 'scheduleSetup', id: null });
  const { route } = parseHash(`#${paths.scheduleSetup('real-schedule')}`);
  assert.deepEqual(route, { name: 'scheduleSetup', id: 'real-schedule' });
  assert.equal(sectionOf(route), 'schedules');
  assert.deepEqual(parseHash('#/schedules/real-schedule').route, { name: 'schedule', id: 'real-schedule' });
});
