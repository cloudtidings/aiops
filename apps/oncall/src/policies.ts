import type { RosterClient } from './roster.ts';
import type { EscalationPolicy, EscalationStep, OnCallSeed, TargetRef } from './types.ts';

export const POLICIES_SCHEMA_KQL = '.create-merge table OnCallEscalationPolicies (PolicyId: string, Name: string, TeamId: string, Steps: dynamic, Repeat: int, ResolveAfterExhausted: bool, UpdatedAt: datetime)';
export const POLICIES_QUERY_KQL = `OnCallEscalationPolicies
| summarize arg_max(UpdatedAt, *) by PolicyId
| project PolicyId, Name, TeamId, Steps, Repeat, ResolveAfterExhausted
| order by Name asc`;

const SLUG = /^[a-z][a-z0-9-]{0,62}$/;
const object = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object';
const slug = (value: unknown): value is string => typeof value === 'string' && SLUG.test(value);
type PolicyTargets = Pick<OnCallSeed, 'users' | 'teams' | 'schedules'>;

function targetRecord(value: unknown): TargetRef {
  if (!object(value) || !['user', 'team', 'schedule'].includes(String(value.kind)) || typeof value.id !== 'string' || !value.id.trim()) {
    throw new Error('Each escalation target must identify a person, team or schedule.');
  }
  if (value.kind !== 'user' && value.kind !== 'team' && value.kind !== 'schedule') throw new Error('Choose a supported escalation target.');
  return { kind: value.kind, id: value.id };
}

function stepRecord(value: unknown): EscalationStep {
  if (!object(value) || !slug(value.id) || typeof value.escalateAfterMinutes !== 'number'
    || !Number.isSafeInteger(value.escalateAfterMinutes) || value.escalateAfterMinutes < 1
    || (value.assignment !== 'notify-all' && value.assignment !== 'round-robin')
    || !Array.isArray(value.targets) || !value.targets.length) {
    throw new Error('Each step needs a stable ID, at least one target, a whole-minute wait of at least 1, and an assignment mode.');
  }
  const targets = value.targets.map(targetRecord);
  if (new Set(targets.map((target) => `${target.kind}:${target.id}`)).size !== targets.length) throw new Error('An escalation step cannot repeat the same target.');
  return { id: value.id, escalateAfterMinutes: value.escalateAfterMinutes, assignment: value.assignment, targets };
}

export function policyRecord(row: Record<string, unknown>): EscalationPolicy {
  if (!slug(row.PolicyId) || row.PolicyId === 'setup' || !slug(row.TeamId) || typeof row.Name !== 'string'
    || !row.Name.trim() || row.Name.length > 80 || !Array.isArray(row.Steps) || !row.Steps.length
    || typeof row.Repeat !== 'number' || !Number.isSafeInteger(row.Repeat) || row.Repeat < 0 || row.Repeat > 2_147_483_647
    || typeof row.ResolveAfterExhausted !== 'boolean') {
    throw new Error('OnCallEscalationPolicies requires a valid ID, name (at most 80 characters), owning team, nonempty steps, nonnegative repeat count and exhaustion behavior.');
  }
  const steps = row.Steps.map(stepRecord);
  if (new Set(steps.map((step) => step.id)).size !== steps.length) throw new Error('Escalation step IDs must be unique.');
  return { id: row.PolicyId, name: row.Name.trim(), teamId: row.TeamId, steps, repeat: row.Repeat, resolveAfterExhausted: row.ResolveAfterExhausted };
}

export async function loadPolicies(client: RosterClient) {
  const tables = await client.command('.show tables | where TableName == "OnCallEscalationPolicies" | project TableName');
  if (!tables.length) return { initialized: false, records: [] as EscalationPolicy[] };
  return { initialized: true, records: (await client.query(POLICIES_QUERY_KQL)).map(policyRecord) };
}

export function validatePolicy(policy: EscalationPolicy, directory: PolicyTargets): EscalationPolicy {
  const checked = policyRecord({
    PolicyId: policy.id, Name: policy.name, TeamId: policy.teamId, Steps: policy.steps,
    Repeat: policy.repeat, ResolveAfterExhausted: policy.resolveAfterExhausted,
  });
  if (!directory.teams.some((team) => team.id === checked.teamId)) throw new Error('Choose a saved owning team from OnCallTeams.');
  for (const step of checked.steps) {
    for (const target of step.targets) {
      const candidates = target.kind === 'user' ? directory.users : target.kind === 'team' ? directory.teams : directory.schedules;
      if (!candidates.some((candidate) => candidate.id === target.id)) throw new Error(`The ${target.kind} target ${target.id} is unavailable. Select a current roster person, saved team or available schedule.`);
    }
  }
  return checked;
}

function contents(policy: EscalationPolicy): string {
  return JSON.stringify([policy.id, policy.name, policy.teamId, policy.repeat, policy.resolveAfterExhausted,
    policy.steps.map((step) => [step.id, step.escalateAfterMinutes, step.assignment, step.targets.map((target) => [target.kind, target.id])])]);
}

export async function savePolicy(client: RosterClient, policy: EscalationPolicy, directory: PolicyTargets, creating = false): Promise<EscalationPolicy> {
  const checked = validatePolicy(policy, directory);
  const current = await loadPolicies(client);
  if (!current.initialized) throw new Error('Initialize OnCallEscalationPolicies before saving a policy.');
  if (creating && current.records.some((record) => record.id === checked.id)) throw new Error('This policy ID already exists. Select the saved policy to edit it.');
  const literal = JSON.stringify;
  await client.command(`.append OnCallEscalationPolicies <|
print PolicyId = ${literal(checked.id)}, Name = ${literal(checked.name)}, TeamId = ${literal(checked.teamId)},
Steps = dynamic(${literal(checked.steps)}), Repeat = int(${checked.repeat}), ResolveAfterExhausted = ${checked.resolveAfterExhausted}, UpdatedAt = now()
| project PolicyId, Name, TeamId, Steps, Repeat, ResolveAfterExhausted, UpdatedAt`);
  const saved = (await client.query(POLICIES_QUERY_KQL)).map(policyRecord).find((record) => record.id === checked.id);
  if (!saved || contents(saved) !== contents(checked)) throw new Error('Fabric has not confirmed the saved policy, or another editor changed it. Refresh before retrying.');
  return saved;
}
