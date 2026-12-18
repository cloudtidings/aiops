import assert from 'node:assert/strict';
import test from 'node:test';
import { buildRosterSeed, loadPolicies, policyRecord, rosterUser, savePolicy, teamFromRecord, validatePolicy, type EscalationPolicy, type Schedule, type TargetRef } from '../src/index.ts';

const userId = '11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222';
const user = rosterUser({ UserId: userId, Name: 'Real User', Email: 'user@contoso.com', TimeZone: 'UTC', Teams: [], Preferences: { high: [], low: [] } });
const team = teamFromRecord({ id: 'real-team', name: 'Real team', handle: 'real-team', services: [], memberIds: [userId], chatChannel: '', escalationPolicyId: '' });
const schedule: Schedule = { id: 'real-schedule', teamId: team.id, name: 'Configured schedule', timezone: 'UTC', layers: [], overrides: [] };
const directory = { users: [user], teams: [team], schedules: [schedule] };
const policy = (): EscalationPolicy => ({
  id: 'real-policy', name: 'Real policy', teamId: team.id, repeat: 1, resolveAfterExhausted: false,
  steps: [
    { id: 'first-step', escalateAfterMinutes: 5, assignment: 'notify-all', targets: [{ kind: 'user', id: userId }] },
    { id: 'second-step', escalateAfterMinutes: 10, assignment: 'round-robin', targets: [{ kind: 'team', id: team.id }, { kind: 'schedule', id: schedule.id }] },
  ],
});
const row = (value: EscalationPolicy) => ({
  PolicyId: value.id, Name: value.name, TeamId: value.teamId, Steps: value.steps,
  Repeat: value.repeat, ResolveAfterExhausted: value.resolveAfterExhausted,
});

test('missing policy tables are explicit; failed reads and malformed steps never become empty success', async () => {
  const client = { command: async () => [], query: async () => { throw new Error('Query failed'); } };
  assert.deepEqual(await loadPolicies(client), { initialized: false, records: [] });
  await assert.rejects(loadPolicies({ ...client, command: async () => [{ TableName: 'OnCallEscalationPolicies' }] }), /Query failed/);
  await assert.rejects(loadPolicies({ ...client, command: async () => { throw new Error('Forbidden'); } }), /Forbidden/);
  assert.throws(() => policyRecord({ ...row(policy()), Steps: [{ ...policy().steps[0], assignment: 'unknown' }] }), /assignment mode/);
});

test('rejects invalid policy structure and unavailable real targets before saving', async () => {
  const base = row(policy());
  for (const patch of [
    { PolicyId: 'setup' }, { Name: ' ' }, { Steps: [] }, { Repeat: -1 }, { Repeat: 0.5 },
    { ResolveAfterExhausted: 'true' }, { Steps: [policy().steps[0], policy().steps[0]] },
    { Steps: [{ ...policy().steps[0], targets: [] }] },
    { Steps: [{ ...policy().steps[0], targets: [{ kind: 'user', id: userId }, { kind: 'user', id: userId }] }] },
    { Steps: [{ ...policy().steps[0], escalateAfterMinutes: 0 }] },
    { Steps: [{ ...policy().steps[0], escalateAfterMinutes: Infinity }] },
  ]) assert.throws(() => policyRecord({ ...base, ...patch }));
  assert.throws(() => validatePolicy({ ...policy(), teamId: 'missing' }, directory), /saved owning team/);
  const unavailable: TargetRef[] = [{ kind: 'user', id: 'u-maya' }, { kind: 'team', id: 'missing' }, { kind: 'schedule', id: 'missing' }];
  for (const target of unavailable) assert.throws(() => validatePolicy({
    ...policy(), steps: [{ ...policy().steps[0], targets: [target] }],
  }, directory), /unavailable/);
  assert.doesNotThrow(() => validatePolicy(policy(), directory));
});

test('create/edit preserve ordered steps, assignment, repeats and exhaustion behavior with read-back confirmation', async () => {
  let saved: EscalationPolicy | null = null;
  let next = { ...policy(), name: 'Policy "quoted"\nname' };
  const writes: string[] = [];
  const client = {
    command: async (kql: string) => {
      if (kql.startsWith('.show')) return [{ TableName: 'OnCallEscalationPolicies' }];
      writes.push(kql);
      saved = next;
      return [];
    },
    query: async () => saved ? [row(saved)] : [],
  };
  const created = await savePolicy(client, next, directory, true);
  assert.deepEqual(created, next);
  assert.match(writes[0], /Name = "Policy \\"quoted\\"\\nname"/);
  assert.match(writes[0], /^\.append OnCallEscalationPolicies/);
  await assert.rejects(savePolicy(client, next, directory, true), /already exists/);
  assert.equal(writes.length, 1);
  next = { ...next, steps: [...next.steps].reverse(), repeat: 2, resolveAfterExhausted: true };
  const edited = await savePolicy(client, next, directory);
  assert.deepEqual(edited.steps.map((step) => [step.id, step.assignment]), [['second-step', 'round-robin'], ['first-step', 'notify-all']]);
  assert.equal(edited.repeat, 2);
  assert.equal(edited.resolveAfterExhausted, true);
  assert.equal(writes.length, 2);
});

test('denied saves, absent read-back and conflicting read-back never claim persistence', async () => {
  const client = {
    command: async (kql: string) => kql.startsWith('.show') ? [{ TableName: 'OnCallEscalationPolicies' }] : [],
    query: async () => [],
  };
  await assert.rejects(savePolicy(client, policy(), directory), /not confirmed/);
  await assert.rejects(savePolicy({ ...client, query: async () => [row({ ...policy(), repeat: 5 })] }, policy(), directory), /another editor/);
  await assert.rejects(savePolicy({ ...client, command: async (kql) => {
    if (kql.startsWith('.append')) throw new Error('Table Ingestor required');
    return [{ TableName: 'OnCallEscalationPolicies' }];
  } }, policy(), directory), /Table Ingestor/);
});

test('standalone uses only persisted policies, without altering comparison defaults or assigning shifts', () => {
  const roster = { users: [user], currentUserId: userId };
  const now = Date.parse('2026-11-02T18:00:00Z');
  assert.deepEqual(buildRosterSeed(now, roster, [team], []).policies, []);
  const seed = buildRosterSeed(now, roster, [team], [policy()]);
  assert.deepEqual(seed.policies, [policy()]);
  assert.deepEqual(seed.schedules, []);
  assert(buildRosterSeed(now, roster).policies.length > 0);
});
