import type { RosterClient } from './roster.ts';
import type { Team } from './types.ts';

export interface TeamRecord {
  id: string;
  name: string;
  handle: string;
  chatChannel: string;
  escalationPolicyId: string;
  services: string[];
  memberIds: string[];
}

export const TEAMS_SCHEMA_KQL = '.create-merge table OnCallTeams (TeamId: string, Name: string, Handle: string, EscalationPolicyId: string, ChatChannel: string, Services: dynamic, MemberIds: dynamic, UpdatedAt: datetime)';
export const TEAMS_QUERY_KQL = `OnCallTeams
| extend UpdatedAt = coalesce(column_ifexists("UpdatedAt", datetime(null)), datetime(1900-01-01)),
    Services = coalesce(column_ifexists("Services", dynamic([])), dynamic([])),
    MemberIds = coalesce(column_ifexists("MemberIds", dynamic([])), dynamic([]))
| summarize arg_max(UpdatedAt, *) by TeamId
| project TeamId, Name, Handle, EscalationPolicyId, ChatChannel, Services, MemberIds
| order by Name asc`;

const SLUG = /^[a-z][a-z0-9-]{0,62}$/;
const text = (value: unknown) => typeof value === 'string';
const strings = (value: unknown): value is string[] => Array.isArray(value) && value.every(text);

export function parseTeamServices(value: string): string[] {
  return value.split(/[,\n]/).map((service) => service.trim()).filter(Boolean);
}

export function teamRecord(row: Record<string, unknown>): TeamRecord {
  if (!text(row.TeamId) || !SLUG.test(row.TeamId) || !text(row.Name) || !row.Name.trim()
    || !text(row.Handle) || !SLUG.test(row.Handle) || !text(row.ChatChannel) || !text(row.EscalationPolicyId)
    || !strings(row.Services) || !strings(row.MemberIds)) {
    throw new Error('OnCallTeams contains an invalid row. Initialize/upgrade the table schema and review the saved team.');
  }
  return {
    id: row.TeamId, name: row.Name, handle: row.Handle, chatChannel: row.ChatChannel,
    escalationPolicyId: row.EscalationPolicyId, services: row.Services, memberIds: row.MemberIds,
  };
}

export async function loadTeams(client: RosterClient) {
  const tables = await client.command('.show tables | where TableName == "OnCallTeams" | project TableName');
  if (!tables.length) return { initialized: false, records: [] as TeamRecord[] };
  return { initialized: true, records: (await client.query(TEAMS_QUERY_KQL)).map(teamRecord) };
}

export function validateTeam(team: TeamRecord, userIds: string[], policyIds: string[], existing: TeamRecord[]): void {
  if (!SLUG.test(team.id) || !SLUG.test(team.handle)) throw new Error('Use lowercase IDs and handles starting with a letter, with only letters, numbers and hyphens (at most 63 characters).');
  if (team.id === 'setup') throw new Error('The team ID setup is reserved for the configuration page.');
  if (!team.name.trim() || team.name.length > 80 || team.chatChannel.length > 100) throw new Error('Provide a team name of at most 80 characters and a chat channel of at most 100 characters.');
  if (team.escalationPolicyId && !policyIds.includes(team.escalationPolicyId)) throw new Error('Choose an existing escalation policy or leave it unconfigured.');
  if (team.memberIds.some((id) => !userIds.includes(id))) throw new Error('Select members from the current real-user roster.');
  if (team.services.some((service) => !/^[^\s,;]{1,128}$/.test(service))) throw new Error('Use service names of 1-128 characters without whitespace, commas or semicolons.');
  if (new Set(team.memberIds).size !== team.memberIds.length || new Set(team.services).size !== team.services.length) throw new Error('Members and services must not contain duplicates.');
  if (existing.some((other) => other.id !== team.id && other.handle === team.handle)) throw new Error('Another team already uses this on-call handle.');
  if (existing.some((other) => other.id !== team.id && other.services.some((service) => team.services.includes(service)))) throw new Error('A service can belong to only one team. Remove it from its current owner first.');
}

export async function saveTeam(client: RosterClient, team: TeamRecord, userIds: string[], policyIds: string[], creating = false): Promise<TeamRecord> {
  const current = await loadTeams(client);
  if (!current.initialized) throw new Error('Initialize OnCallTeams before saving a team.');
  if (creating && current.records.some((record) => record.id === team.id)) throw new Error('This team ID already exists. Select the saved team to edit it.');
  validateTeam(team, userIds, policyIds, current.records);
  const literal = JSON.stringify;
  await client.command(`.append OnCallTeams <|
print TeamId = ${literal(team.id)}, Name = ${literal(team.name.trim())}, Handle = ${literal(team.handle)},
EscalationPolicyId = ${literal(team.escalationPolicyId)}, ChatChannel = ${literal(team.chatChannel)},
Services = dynamic(${literal(team.services)}), MemberIds = dynamic(${literal(team.memberIds)}), UpdatedAt = now()
| project TeamId, Name, Handle, EscalationPolicyId, ChatChannel, Services, MemberIds, UpdatedAt`);
  const saved = (await client.query(TEAMS_QUERY_KQL)).map(teamRecord).find((row) => row.id === team.id);
  const contents = (value: TeamRecord) => JSON.stringify([value.id, value.name.trim(), value.handle, value.chatChannel, value.escalationPolicyId, value.services, value.memberIds]);
  if (!saved || contents(saved) !== contents(team)) throw new Error('Fabric has not confirmed the saved team, or another editor changed it. Refresh before retrying.');
  return saved;
}

export function teamFromRecord(record: TeamRecord): Team {
  return {
    ...record, description: 'Configured in OnCallTeams.', color: '#117865', adminIds: [], scheduleIds: [],
    routingRules: record.escalationPolicyId ? [{
      id: `rr-${record.id}`, conditions: [],
      actions: [{ kind: 'escalation', policyId: record.escalationPolicyId, urgency: 'dynamic' }],
    }] : [],
  };
}
