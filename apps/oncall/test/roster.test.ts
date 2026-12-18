import assert from 'node:assert/strict';
import test from 'node:test';
import { buildOnCall, buildRosterSeed, emptyDraft, registerRoster, rosterRegistrationKql, rosterUser, ROSTER_PRINCIPAL_KQL, withViewerRecipients } from '../src/index.ts';

const id = '11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222';
const row = () => ({
  UserId: id, Name: 'Test Responder', Email: 'responder@contoso.com', TimeZone: 'UTC', Teams: ['checkout'],
  Preferences: { high: [{ channel: 'email', delayMinutes: 0 }], low: [] },
});
const principal = { UserId: id, Name: row().Name, Email: row().Email, Type: 'AadUser' };

test('new live alerts use the signed-in profile instead of copied or demo recipients', () => {
  const source = emptyDraft('checkout', 'old@contoso.com');
  source.actions.email = { to: ['another@contoso.com'] };
  const draft = withViewerRecipients(source, row().Email);
  assert.deepEqual(draft.actions, {
    page: null, teams: { recipients: [row().Email] }, email: { to: [row().Email] },
  });
  assert.deepEqual(source.actions.email.to, ['another@contoso.com']);
  assert.throws(() => withViewerRecipients(source, ''), /signed-in profile/);
});

test('registers the authenticated principal and verifies persistence before exposing a roster', async () => {
  const calls: string[] = [];
  const client = {
    async query(kql: string) { calls.push(kql); return kql === ROSTER_PRINCIPAL_KQL ? [principal] : [row()]; },
    async command(kql: string) { calls.push(kql); return []; },
  };
  const roster = await registerRoster(client, 'Asia/Tokyo');
  assert.equal(roster.currentUserId, id);
  assert.equal(roster.users[0].name, row().Name);
  assert.match(calls[1], /^\.append OnCallRoster/);
  assert.match(calls[1], /current_principal_details\(\)/);
  assert.match(calls[1], /coalesce\(toscalar\(previous \| project Teams\), dynamic\(\[\]\)\)/);
  assert.match(calls[1], /coalesce\(toscalar\(previous \| project Preferences\)/);
  assert.match(calls[1], /"Asia\/Tokyo"/);
  assert.throws(() => rosterRegistrationKql('not-a-timezone'), RangeError);
  await assert.rejects(registerRoster({ ...client, query: async (kql) => kql === ROSTER_PRINCIPAL_KQL ? [principal] : [] }, 'UTC'), /not confirmed/);
});

test('rejects non-user principals and denied or partial writes without claiming registration', async () => {
  let writes = 0;
  const client = {
    async query() { return [{ ...principal, Type: 'AadApp' }]; },
    async command() { writes++; return []; },
  };
  await assert.rejects(registerRoster(client, 'UTC'), /user account/);
  assert.equal(writes, 0);
  await assert.rejects(registerRoster({
    query: async () => [principal],
    command: async () => { throw new Error('Table Ingestor required'); },
  }, 'UTC'), /Table Ingestor required/);
  assert.throws(() => rosterUser({ ...row(), UserId: 'u-maya' }), /tenant and object/);
  assert.throws(() => rosterUser({ ...row(), Preferences: { high: [{ channel: 'email', delayMinutes: -1 }], low: [] } }), /preferences/);
  assert.throws(() => rosterUser({ ...row(), Teams: 'checkout' }), /memberships/);
});

test('real-user model never inherits fictional assignments, manual pages or human responses', () => {
  const user = rosterUser(row());
  const now = Date.parse('2026-11-02T18:00:00Z');
  const seed = buildRosterSeed(now, { users: [user], currentUserId: id });
  assert.deepEqual(seed.users, [user]);
  assert.deepEqual(seed.teams.find((team) => team.id === 'checkout')?.memberIds, [id]);
  assert(seed.teams.every((team) => team.adminIds.length === 0));
  assert(seed.schedules.every((schedule) => schedule.layers.every((layer) => !layer.memberIds.length) && !schedule.overrides.length));
  assert(seed.policies.every((policy) => policy.steps.every((step) => step.targets.every((target) => target.kind !== 'user'))));
  const points = Array.from({ length: 48 }, (_, index) => ({
    t: new Date(now - (48 - index) * 5 * 60_000).toISOString(),
    service: 'checkout', requests: 100, errors: 80, p95: 4000,
  }));
  const model = buildOnCall({ generatedAt: new Date(now).toISOString(), history: { bucketMinutes: 5, points } }, { seed, demo: false });
  const errors = seed.monitors.find((monitor) => monitor.service === 'checkout' && monitor.signal === 'error_rate');
  assert(errors && model.episodes.some((episode) => episode.monitorId === errors.id));
  assert(model.pages.length > 0);
  assert(model.pages.every((page) => page.source === 'monitor' && page.acknowledgedBy === null && page.events.every((event) => !event.actorId)));
  assert.throws(() => buildRosterSeed(now, { users: [], currentUserId: id }), /missing/);
});
