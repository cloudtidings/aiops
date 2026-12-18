import assert from 'node:assert/strict';
import test from 'node:test';
import { buildRosterSeed, loadTeams, parseTeamServices, rosterUser, saveTeam, teamFromRecord, teamRecord, validateTeam, type TeamRecord } from '../src/index.ts';

const userId = '11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222';
const team = (): TeamRecord => ({
  id: 'real-team', name: 'Real team', handle: 'oncall-real', chatChannel: '#real',
  escalationPolicyId: '', services: ['checkout'], memberIds: [userId],
});
const row = (value: TeamRecord) => ({
  TeamId: value.id, Name: value.name, Handle: value.handle, ChatChannel: value.chatChannel,
  EscalationPolicyId: value.escalationPolicyId, Services: value.services, MemberIds: value.memberIds,
});

test('missing team table is explicit, and query errors or malformed rows are not empty success', async () => {
  const client = { command: async () => [], query: async () => { throw new Error('query should not run'); } };
  assert.deepEqual(await loadTeams(client), { initialized: false, records: [] });
  await assert.rejects(loadTeams({ ...client, command: async () => { throw new Error('Forbidden'); } }), /Forbidden/);
  await assert.rejects(loadTeams({ ...client, command: async () => [{ TableName: 'OnCallTeams' }] }), /query should not run/);
  assert.throws(() => teamRecord({ ...row(team()), MemberIds: 'u-maya' }), /invalid row/);
});

test('team membership comes only from saved teams without enrolling shifts or granting admin', () => {
  const user = rosterUser({
    UserId: userId, Name: 'Real User', Email: 'user@contoso.com', TimeZone: 'UTC',
    Teams: ['fictional-team'], Preferences: { high: [], low: [] },
  });
  const roster = { currentUserId: userId, users: [user] };
  const now = Date.parse('2026-11-02T18:00:00Z');
  const empty = buildRosterSeed(now, roster, []);
  assert.deepEqual(empty.teams, []);
  assert.deepEqual(empty.users[0].teamIds, []);
  assert.deepEqual(empty.schedules, []);
  const configured = buildRosterSeed(now, roster, [teamFromRecord(team())]);
  assert.deepEqual(configured.users[0].teamIds, ['real-team']);
  assert.deepEqual(configured.teams[0].memberIds, [userId]);
  assert.deepEqual(configured.teams[0].scheduleIds, []);
  assert.deepEqual(configured.teams[0].adminIds, []);
});

test('validates real members, policies, ownership and handles before writing', () => {
  for (const patch of [
    { id: 'bad|id' }, { id: 'setup' }, { handle: '@oncall' }, { name: ' ' }, { name: 'x'.repeat(81) },
    { memberIds: ['u-maya'] }, { services: ['bad service'] }, { services: [''] }, { services: ['checkout', 'checkout'] },
    { escalationPolicyId: 'unknown' },
  ]) assert.throws(() => validateTeam({ ...team(), ...patch }, [userId], [], []));
  assert.throws(() => validateTeam(team(), [userId], [], [{ ...team(), id: 'other', handle: 'other' }]), /only one team/);
  assert.throws(() => validateTeam(team(), [userId], [], [{ ...team(), id: 'other', services: [] }]), /handle/);
  assert.doesNotThrow(() => validateTeam(team(), [userId], [], [team()]));
});

test('create and edit append revisions with escaped values and verify exact saved contents', async () => {
  let saved: TeamRecord | null = null;
  const writes: string[] = [];
  let next = { ...team(), name: 'Team "quoted"\nname', services: parseTeamServices('checkout,\r\n catalog-api, ') };
  const client = {
    command: async (kql: string) => {
      if (kql.startsWith('.show')) return [{ TableName: 'OnCallTeams' }];
      writes.push(kql);
      saved = next;
      return [];
    },
    query: async () => saved ? [row(saved)] : [],
  };
  const created = await saveTeam(client, next, [userId], [], true);
  assert.deepEqual(created, next);
  assert.deepEqual(created.services, ['checkout', 'catalog-api']);
  assert.match(writes[0], /Name = "Team \\"quoted\\"\\nname"/);
  assert.match(writes[0], /MemberIds = dynamic\(\[/);
  await assert.rejects(saveTeam(client, next, [userId], [], true), /already exists/);
  assert.equal(writes.length, 1);
  next = { ...team(), name: 'Updated real team', chatChannel: '#changed', services: ['custom-worker'] };
  assert.deepEqual(await saveTeam(client, next, [userId], []), next);
  assert.equal(writes.length, 2);
  assert.match(writes[1], /^\.append OnCallTeams/);
  next = { ...next, services: parseTeamServices(' ,\n ') };
  assert.deepEqual((await saveTeam(client, next, [userId], [])).services, []);
});

test('denied saves and missing read-back never claim team persistence', async () => {
  const client = {
    command: async (kql: string) => kql.startsWith('.show') ? [{ TableName: 'OnCallTeams' }] : [],
    query: async () => [],
  };
  await assert.rejects(saveTeam(client, team(), [userId], []), /not confirmed/);
  await assert.rejects(saveTeam({ ...client, command: async (kql) => {
    if (kql.startsWith('.append')) throw new Error('Table Ingestor required');
    return [{ TableName: 'OnCallTeams' }];
  } }, team(), [userId], []), /Table Ingestor/);
});
