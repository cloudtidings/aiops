import { inWindow, nextWindowStart } from './time.ts';
import type { AlertStatus, Monitor, RoutingCondition, RoutingField, RoutingRule, Team } from './types.ts';

export interface RoutingContext {
  env: string;
  service: string | null;
  priority: number;
  alertStatus: AlertStatus;
  monitorType: string;
}

function value(context: RoutingContext, field: RoutingField): string {
  switch (field) {
    case 'env':
      return context.env;
    case 'service':
      return context.service ?? '';
    case 'priority':
      return String(context.priority);
    case 'alert_status':
      return context.alertStatus;
    case 'monitor_type':
      return context.monitorType;
  }
}

export function matches(conditions: RoutingCondition[], context: RoutingContext): boolean {
  return conditions.every(({ field, values }) => values.includes(value(context, field)));
}

export function contextFor(monitor: Monitor, alertStatus: AlertStatus): RoutingContext {
  return { env: monitor.env, service: monitor.service, priority: monitor.priority, alertStatus, monitorType: monitor.type };
}

/** Rules run in order and the first match wins. */
export function routeFor(team: Team, context: RoutingContext): RoutingRule | null {
  return team.routingRules.find((rule) => matches(rule.conditions, context)) ?? null;
}

export function heldUntil(rule: RoutingRule, t: number): number | null {
  if (!rule.supportHours || inWindow(t, rule.supportHours)) return null;
  return nextWindowStart(t, rule.supportHours);
}
