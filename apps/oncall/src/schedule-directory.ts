import { MINUTE, HOUR } from './time.ts';
import type { RosterClient } from './roster.ts';
import type { Layer, OnCallSeed, Override, Restriction, Schedule } from './types.ts';

export const SCHEDULES_SCHEMA_KQL = '.create-merge table OnCallSchedules (ScheduleId: string, Name: string, TeamId: string, TimeZone: string, Layers: dynamic, Overrides: dynamic, UpdatedAt: datetime)';
export const SCHEDULES_QUERY_KQL = `OnCallSchedules
| summarize arg_max(UpdatedAt, *) by ScheduleId
| project ScheduleId, Name, TeamId, TimeZone, Layers, Overrides
| order by Name asc`;

const SLUG = /^[a-z][a-z0-9-]{0,62}$/;
const object = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object';
const slug = (value: unknown): value is string => typeof value === 'string' && SLUG.test(value);
const gridTime = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value)
  && Number.isFinite(new Date(value).getTime()) && value % (30 * MINUTE) === 0;

function name(value: unknown, field: string): string {
  if (typeof value !== 'string' || !value.trim() || value.length > 80) throw new Error(`Provide a ${field} of at most 80 characters.`);
  return value.trim();
}

function restrictionRecord(value: unknown): Restriction {
  if (!object(value) || !Array.isArray(value.days) || !value.days.length
    || !value.days.every((day): day is number => typeof day === 'number' && Number.isInteger(day) && day >= 0 && day <= 6)
    || new Set(value.days).size !== value.days.length
    || typeof value.startHour !== 'number' || typeof value.endHour !== 'number'
    || !Number.isInteger(value.startHour) || !Number.isInteger(value.endHour)
    || value.startHour < 0 || value.endHour > 24 || value.startHour >= value.endHour) {
    throw new Error('Coverage restrictions need unique weekdays and whole hours with 0 <= start < end <= 24. Use separate layers for overnight coverage.');
  }
  return { days: value.days, startHour: value.startHour, endHour: value.endHour };
}

function layerRecord(value: unknown): Layer {
  if (!object(value) || !slug(value.id) || typeof value.rotationStart !== 'string'
    || !gridTime(Date.parse(value.rotationStart)) || new Date(value.rotationStart).toISOString() !== value.rotationStart
    || typeof value.shiftHours !== 'number' || value.shiftHours < 0.5
    || !Number.isSafeInteger(value.shiftHours * 2) || !Number.isSafeInteger(value.shiftHours * HOUR)
    || !Array.isArray(value.memberIds) || !value.memberIds.every((id): id is string => typeof id === 'string' && Boolean(id.trim()))
    || new Set(value.memberIds).size !== value.memberIds.length) {
    throw new Error('Each layer needs a stable ID, an ISO UTC anchor on a 30-minute boundary, a positive half-hour shift duration and unique ordered members.');
  }
  return {
    id: value.id, name: name(value.name, 'layer name'), rotationStart: value.rotationStart,
    shiftHours: value.shiftHours, memberIds: value.memberIds,
    ...(value.restriction === undefined ? {} : { restriction: restrictionRecord(value.restriction) }),
  };
}

function overrideRecord(value: unknown): Override {
  if (!object(value) || !slug(value.id) || typeof value.userId !== 'string' || !value.userId.trim()
    || !gridTime(value.start) || !gridTime(value.end) || value.end <= value.start
    || typeof value.note !== 'string' || value.note.length > 500) {
    throw new Error('Each override needs a real person, UTC start/end on 30-minute boundaries, end after start, and a note of at most 500 characters.');
  }
  return { id: value.id, userId: value.userId, start: value.start, end: value.end, note: value.note };
}

export function scheduleRecord(row: Record<string, unknown>): Schedule {
  if (!slug(row.ScheduleId) || row.ScheduleId === 'setup' || !slug(row.TeamId) || typeof row.TimeZone !== 'string'
    || !row.TimeZone.trim() || !Array.isArray(row.Layers) || !row.Layers.length || !Array.isArray(row.Overrides)) {
    throw new Error('OnCallSchedules requires a valid schedule ID, owning team, time zone, at least one layer and an overrides array.');
  }
  try { new Intl.DateTimeFormat('en', { timeZone: row.TimeZone }); }
  catch (error) {
    if (error instanceof RangeError) throw new Error('Choose a valid IANA time zone, such as UTC or America/Los_Angeles.');
    throw error;
  }
  const layers = row.Layers.map(layerRecord);
  const overrides = row.Overrides.map(overrideRecord);
  if (new Set(layers.map((layer) => layer.id)).size !== layers.length || new Set(overrides.map((override) => override.id)).size !== overrides.length) throw new Error('Layer and override IDs must be unique within their lists.');
  return { id: row.ScheduleId, name: name(row.Name, 'schedule name'), teamId: row.TeamId, timezone: row.TimeZone, layers, overrides };
}

export async function loadSchedules(client: RosterClient) {
  const tables = await client.command('.show tables | where TableName == "OnCallSchedules" | project TableName');
  if (!tables.length) return { initialized: false, records: [] as Schedule[] };
  return { initialized: true, records: (await client.query(SCHEDULES_QUERY_KQL)).map(scheduleRecord) };
}

export function validateSchedule(schedule: Schedule, directory: Pick<OnCallSeed, 'users' | 'teams'>): Schedule {
  const checked = scheduleRecord({
    ScheduleId: schedule.id, Name: schedule.name, TeamId: schedule.teamId,
    TimeZone: schedule.timezone, Layers: schedule.layers, Overrides: schedule.overrides,
  });
  if (!directory.teams.some((team) => team.id === checked.teamId)) throw new Error('Choose a saved owning team from OnCallTeams.');
  const ids = new Set(directory.users.map((user) => user.id));
  if (checked.layers.some((layer) => layer.memberIds.some((id) => !ids.has(id))) || checked.overrides.some((override) => !ids.has(override.userId))) throw new Error('Assign members and overrides explicitly from the current real-user roster.');
  return checked;
}

function contents(schedule: Schedule) {
  return JSON.stringify([schedule.id, schedule.name, schedule.teamId, schedule.timezone,
    schedule.layers.map((layer) => [layer.id, layer.name, layer.rotationStart, layer.shiftHours, layer.memberIds,
      layer.restriction ? [layer.restriction.days, layer.restriction.startHour, layer.restriction.endHour] : null]),
    schedule.overrides.map((override) => [override.id, override.userId, override.start, override.end, override.note])]);
}

export async function saveSchedule(client: RosterClient, schedule: Schedule, directory: Pick<OnCallSeed, 'users' | 'teams'>, creating = false): Promise<Schedule> {
  const checked = validateSchedule(schedule, directory);
  const current = await loadSchedules(client);
  if (!current.initialized) throw new Error('Initialize OnCallSchedules before saving a schedule.');
  if (creating && current.records.some((record) => record.id === checked.id)) throw new Error('This schedule ID already exists. Select the saved schedule to edit it.');
  const literal = JSON.stringify;
  await client.command(`.append OnCallSchedules <|
print ScheduleId = ${literal(checked.id)}, Name = ${literal(checked.name)}, TeamId = ${literal(checked.teamId)}, TimeZone = ${literal(checked.timezone)},
Layers = dynamic(${literal(checked.layers)}), Overrides = dynamic(${literal(checked.overrides)}), UpdatedAt = now()
| project ScheduleId, Name, TeamId, TimeZone, Layers, Overrides, UpdatedAt`);
  const saved = (await client.query(SCHEDULES_QUERY_KQL)).map(scheduleRecord).find((record) => record.id === checked.id);
  if (!saved || contents(saved) !== contents(checked)) throw new Error('Fabric has not confirmed the saved schedule, or another editor changed it. Refresh before retrying.');
  return saved;
}
