import {
  dateTime, DISPLAY_UNIT, onCallAt, type EscalationPolicy, type EscalationStep, type OnCallModel, type Page, type Team, type Urgency,
} from '@rti-mock/oncall';
import type { Recommendation } from './alertRecommendations';

type Directory = Pick<OnCallModel, 'teams' | 'users' | 'schedules' | 'policies'> & {
  pages: Pick<Page, 'id' | 'service' | 'status' | 'resolvedAt'>[];
};

function finding({ signal, comparison }: Recommendation) {
  if (signal === 'error_rate') return 'High error rate';
  if (signal === 'p95_latency') return 'High p95 latency';
  return comparison === 'below' ? 'Traffic drop' : 'Traffic spike';
}

function evidence(item: Recommendation) {
  const unit = item.signal === 'error_rate' ? '%' : ` ${DISPLAY_UNIT[item.signal]}`;
  return `${finding(item)}: ${item.observed}${unit} vs ${Number(item.expected.toFixed(2))}${unit} expected at ${dateTime(item.time)} UTC.`;
}

export function relatedPage(pages: Directory['pages'], service: string, latest: number) {
  return pages.find((page) => page.service === service && page.status !== 'resolved')
    ?? pages.find((page) => page.service === service && (page.resolvedAt ?? 0) >= latest);
}

function policyDraft(team: Team, directory: Directory, now: number, urgent: boolean): EscalationPolicy | undefined {
  const roster = new Set(directory.users.map((user) => user.id));
  const schedules = directory.schedules.filter((schedule) => schedule.teamId === team.id && roster.has(onCallAt(schedule, now) ?? ''));
  const steps: EscalationStep[] = [];
  const wait = urgent ? 5 : 10;
  if (schedules.length) {
    steps.push({
      id: 'on-call', assignment: 'notify-all', escalateAfterMinutes: wait,
      targets: schedules.map(({ id }) => ({ kind: 'schedule', id })),
    });
  }
  if (team.memberIds.length && team.memberIds.every((id) => roster.has(id))) {
    steps.push({ id: 'team', assignment: 'notify-all', escalateAfterMinutes: wait, targets: [{ kind: 'team', id: team.id }] });
  }
  if (!steps.length) return undefined;
  return {
    id: `${team.id.slice(0, 52)}-escalation`, name: `${team.name.slice(0, 69)} escalation`,
    teamId: team.id, steps, repeat: 0, resolveAfterExhausted: false,
  };
}

/** Only model-confirmed anomalies drive drafts. A saved page is not evidence of an Activator run. */
export function recommendOnCall(findings: Recommendation[], directory: Directory, now: number) {
  const byService = new Map<string, Recommendation[]>();
  for (const item of findings) {
    const group = byService.get(item.service) ?? [];
    group.push(item);
    byService.set(item.service, group);
  }

  const pages = Array.from(byService, ([service, signals]) => {
    const owners = directory.teams.filter((team) => team.services.includes(service));
    const team = owners.length === 1 ? owners[0] : undefined;
    const latest = Math.max(...signals.map((item) => item.time));
    const existing = relatedPage(directory.pages, service, latest);
    const urgency: Urgency = signals.some((item) => item.signal !== 'request_rate') ? 'high' : 'low';
    return {
      team, service, latest, existing, urgency, title: `${service}: ${signals.map(finding).join(', ')}`,
      description: `OTELTraces, five-minute server span samples:\n${signals.map(evidence).join('\n')}`,
    };
  });

  const escalations = directory.teams.flatMap((team) => {
    const affected = pages.filter((page) => page.team?.id === team.id);
    if (!affected.length) return [];
    const existing = directory.policies.find((policy) =>
      team.escalationPolicyId ? policy.id === team.escalationPolicyId : policy.teamId === team.id);
    const draft = existing || team.escalationPolicyId ? undefined
      : policyDraft(team, directory, now, affected.some((page) => page.urgency === 'high'));
    return [{ team, services: affected.map((page) => page.service), existing, draft }];
  });
  return { pages, escalations };
}

export type PageRecommendation = ReturnType<typeof recommendOnCall>['pages'][number];
