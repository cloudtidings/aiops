import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseHash, paths, sectionOf } from '../src/lib/router.ts';

test('comparison routes are no longer available', () => {
  for (const hash of ['#/compare', '#/compare/123']) {
    const { route } = parseHash(hash);
    assert.deepEqual(route, { name: 'notFound', path: hash.slice(1) });
    assert.equal(sectionOf(route), null);
  }
});

test('on-call pages and rule editing remain available', () => {
  assert.deepEqual(parseHash('#/pages/123').route, { name: 'page', id: 123 });
  assert.deepEqual(parseHash('#/rules/456/edit').route, { name: 'ruleEdit', id: 456 });
});

test('AI chat has its own navigation route', () => {
  const { route } = parseHash(`#${paths.assistant()}`);
  assert.deepEqual(route, { name: 'assistant' });
  assert.equal(sectionOf(route), 'assistant');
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
