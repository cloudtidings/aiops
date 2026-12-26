import { evaluateMonitors, type History } from './monitors.ts';
import { rosterAssignments, type Roster } from './roster.ts';
import type { RuleDraft } from './rules.ts';
import type { Monitor, OnCallModel, OnCallSeed, Page } from './types.ts';

export function liveOnCall(now: number, history: History, roster: Roster,
  { teams, schedules, policies, monitors, pages }: Pick<OnCallSeed, 'teams' | 'schedules' | 'policies' | 'monitors'> & { pages: Page[] }): OnCallModel {
  const published = monitors.filter((monitor) => monitor.authored?.fabric);
  // Threshold evaluations are for suggestions only. They are not Activator runs or pages.
  const running = published.filter((monitor) => monitor.authored?.enabled);
  const { status } = evaluateMonitors(running, history, now);
  return {
    ...rosterAssignments(roster, teams, schedules), schedules, policies, monitors: published, pages,
    monitorStatus: status, episodes: [], now, bucketMinutes: history.bucketMinutes,
    dataFrom: history.points.length ? Date.parse(history.points[0].t) : now,
    dataTo: history.points.length ? Date.parse(history.points[history.points.length - 1].t) : now,
  };
}

export type AlertRequest =
  | { operation: 'list' }
  | { operation: 'save'; draft: RuleDraft; ruleId: number; enabled: boolean; itemId?: string; revision?: string }
  | { operation: 'delete'; itemId: string; revision: string };

export interface AlertResponse {
  workspaceId: string;
  databaseItemId: string;
  rules?: Monitor[];
  rule?: Monitor;
  deleted?: boolean;
}
