import assert from 'node:assert/strict';
import test from 'node:test';
import { buildRosterSeed, HOUR, loadSchedules, onCallAt, rosterUser, saveSchedule, scheduleRecord, scheduleView, teamFromRecord, validateSchedule, type Schedule } from '../src/index.ts';

const userId = '11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222';
const otherId = '11111111-1111-4111-8111-111111111111:33333333-3333-4333-8333-333333333333';
const users = [userId, otherId].map((id, index) => rosterUser({
  UserId: id, Name: `Real User ${index + 1}`, Email: `user${index + 1}@contoso.com`, TimeZone: 'UTC', Teams: [], Preferences: { high: [], low: [] },
}));
const team = teamFromRecord({ id: 'real-team', name: 'Real team', handle: 'real-team', services: [], memberIds: [], chatChannel: '', escalationPolicyId: '' });
const directory = { users, teams: [team] };
const anchor = Date.parse('2026-12-18T00:00:00.000Z');
const schedule = (): Schedule => ({
  id: 'real-schedule', name: 'Real schedule', teamId: team.id, timezone: 'UTC',
  layers: [
    { id: 'primary', name: 'Primary', rotationStart: new Date(anchor).toISOString(), shiftHours: 12, memberIds: [userId, otherId] },
    { id: 'secondary', name: 'Secondary', rotationStart: new Date(anchor).toISOString(), shiftHours: 24, memberIds: [otherId], restriction: { days: [5], startHour: 9, endHour: 17 } },
  ],
  overrides: [
    { id: 'cover-a', userId, start: anchor + 10 * HOUR, end: anchor + 12 * HOUR, note: 'First coverage' },
    { id: 'cover-b', userId: otherId, start: anchor + 11 * HOUR, end: anchor + 13 * HOUR, note: 'Later coverage' },
  ],
});
const row = (value: Schedule) => ({
  ScheduleId: value.id, Name: value.name, TeamId: value.teamId, TimeZone: value.timezone, Layers: value.layers, Overrides: value.overrides,
});

test('absent schedule tables are explicit; denied queries and malformed records do not become empty success', async () => {
  const client = { command: async () => [], query: async () => { throw new Error('Query failed'); } };
  assert.deepEqual(await loadSchedules(client), { initialized: false, records: [] });
  await assert.rejects(loadSchedules({ ...client, command: async () => [{ TableName: 'OnCallSchedules' }] }), /Query failed/);
  await assert.rejects(loadSchedules({ ...client, command: async () => { throw new Error('Forbidden'); } }), /Forbidden/);
  await assert.rejects(loadSchedules({ ...client, command: async () => [{ TableName: 'OnCallSchedules' }], query: async () => [{ ...row(schedule()), Layers: 'invalid' }] }), /at least one layer/);
});

test('rejects invalid time zones, boundaries, durations, restrictions and duplicate IDs', () => {
  const value = schedule();
  for (const patch of [
    { ScheduleId: 'setup' }, { Name: ' ' }, { TimeZone: 'Not/A_Timezone' }, { Layers: [] },
    { Layers: [value.layers[0], value.layers[0]] },
    { Layers: [{ ...value.layers[0], shiftHours: 0 }] },
    { Layers: [{ ...value.layers[0], shiftHours: Infinity }] },
    { Layers: [{ ...value.layers[0], shiftHours: 0.75 }] },
    { Layers: [{ ...value.layers[0], rotationStart: 'invalid' }] },
    { Layers: [{ ...value.layers[0], rotationStart: '2026-12-18T00:15:00.000Z' }] },
    { Layers: [{ ...value.layers[0], memberIds: [userId, userId] }] },
    ...[
      { days: [], startHour: 9, endHour: 17 }, { days: [5, 5], startHour: 9, endHour: 17 },
      { days: [7], startHour: 9, endHour: 17 }, { days: [5], startHour: 17, endHour: 9 },
      { days: [5], startHour: 9.5, endHour: 17 }, { days: [5], startHour: 0, endHour: 25 },
    ].map((restriction) => ({ Layers: [{ ...value.layers[0], restriction }] })),
    { Overrides: [value.overrides[0], value.overrides[0]] },
    { Overrides: [{ ...value.overrides[0], end: value.overrides[0].start }] },
    { Overrides: [{ ...value.overrides[0], start: NaN }] },
    { Overrides: [{ ...value.overrides[0], start: anchor + 15 * 60_000 }] },
    { Overrides: [{ ...value.overrides[0], userId: '' }] },
  ]) assert.throws(() => scheduleRecord({ ...row(value), ...patch }));
});

test('only saved owning teams and explicitly selected real roster people can be assigned', () => {
  assert.throws(() => validateSchedule({ ...schedule(), teamId: 'missing' }, directory), /saved owning team/);
  assert.throws(() => validateSchedule({ ...schedule(), layers: [{ ...schedule().layers[0], memberIds: ['u-maya'] }] }, directory), /real-user roster/);
  assert.throws(() => validateSchedule({ ...schedule(), overrides: [{ ...schedule().overrides[0], userId: 'u-maya' }] }, directory), /real-user roster/);
  assert.deepEqual(validateSchedule(schedule(), directory), schedule());
});

test('create/edit preserve rotation members, layer/override order, times and restrictions with exact read-back', async () => {
  let saved: Schedule | null = null;
  let next = { ...schedule(), name: 'Schedule "quoted"\nname' };
  const writes: string[] = [];
  const client = {
    command: async (kql: string) => {
      if (kql.startsWith('.show')) return [{ TableName: 'OnCallSchedules' }];
      writes.push(kql);
      saved = next;
      return [];
    },
    query: async () => saved ? [row(saved)] : [],
  };
  assert.deepEqual(await saveSchedule(client, next, directory, true), next);
  assert.match(writes[0], /Name = "Schedule \\"quoted\\"\\nname"/);
  assert.match(writes[0], /^\.append OnCallSchedules/);
  await assert.rejects(saveSchedule(client, next, directory, true), /already exists/);
  assert.equal(writes.length, 1);
  next = {
    ...next, timezone: 'America/Los_Angeles',
    layers: [...next.layers].reverse().map((layer) => ({ ...layer, memberIds: [...layer.memberIds].reverse() })),
    overrides: [...next.overrides].reverse(),
  };
  assert.deepEqual(await saveSchedule(client, next, directory), next);
  assert.equal(writes.length, 2);
});

test('denied saves, absent tables and missing/conflicting read-back never claim persistence', async () => {
  const client = { command: async (kql: string) => kql.startsWith('.show') ? [{ TableName: 'OnCallSchedules' }] : [], query: async () => [] };
  await assert.rejects(saveSchedule({ ...client, command: async () => [] }, schedule(), directory), /Initialize/);
  await assert.rejects(saveSchedule(client, schedule(), directory), /not confirmed/);
  await assert.rejects(saveSchedule({ ...client, query: async () => [row({ ...schedule(), layers: [...schedule().layers].reverse() })] }, schedule(), directory), /another editor/);
  await assert.rejects(saveSchedule({ ...client, command: async (kql) => {
    if (kql.startsWith('.append')) throw new Error('Table Ingestor required');
    return [{ TableName: 'OnCallSchedules' }];
  } }, schedule(), directory), /Table Ingestor/);
});

test('saved definitions drive real rotation, restriction and last-override precedence', () => {
  const configured = scheduleRecord(row(schedule()));
  const primary = { ...configured, layers: configured.layers.slice(0, 1), overrides: [] };
  assert.equal(onCallAt(primary, anchor), userId);
  assert.equal(onCallAt(primary, anchor + 12 * HOUR), otherId);
  assert.equal(onCallAt(primary, anchor + 24 * HOUR), userId);
  assert.equal(onCallAt(configured, anchor + 8 * HOUR), userId);
  assert.equal(onCallAt(configured, anchor + 9 * HOUR), otherId);
  assert.equal(onCallAt(configured, anchor + 10 * HOUR), userId);
  assert.equal(onCallAt(configured, anchor + 11 * HOUR), otherId);
  assert.deepEqual(scheduleView(configured, anchor + 9 * HOUR, anchor + 12 * HOUR).final, [
    { userId: otherId, start: anchor + 9 * HOUR, end: anchor + 10 * HOUR },
    { userId, start: anchor + 10 * HOUR, end: anchor + 11 * HOUR },
    { userId: otherId, start: anchor + 11 * HOUR, end: anchor + 12 * HOUR },
  ]);
});

test('standalone joins schedule ownership without auto-assigning people or changing comparison defaults', () => {
  const roster = { users, currentUserId: userId };
  const unassigned = { ...schedule(), layers: [{ ...schedule().layers[0], memberIds: [] }], overrides: [] };
  const empty = buildRosterSeed(anchor, roster, [team], [], []);
  assert.deepEqual(empty.schedules, []);
  assert.deepEqual(empty.teams[0].scheduleIds, []);
  const seed = buildRosterSeed(anchor, roster, [team], [], [unassigned]);
  assert.deepEqual(seed.schedules, [unassigned]);
  assert.deepEqual(seed.teams[0].scheduleIds, [unassigned.id]);
  assert.deepEqual(seed.teams[0].memberIds, []);
  assert.deepEqual(seed.users.map((user) => user.teamIds), [[], []]);
  assert.equal(onCallAt(seed.schedules[0], anchor), null);
  assert.deepEqual(team.scheduleIds, []);
  assert(buildRosterSeed(anchor, roster).schedules.length > 0);
});
