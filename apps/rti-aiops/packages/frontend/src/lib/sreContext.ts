import type { Monitor, Page } from '@oncall';
import { SRE_LIMITS, validateContext, type InvestigationContext } from '../../../functions/src/sre-contract.ts';

const MINUTE = 60_000;
const TRACE_ID = /^[0-9a-f]{32}$/;

export type ContextResult = { ok: true; context: InvestigationContext } | { ok: false; reason: string };

/**
 * Builds the only data the SRE Agent receives about a page: ids, enums, a
 * bounded window and up to five trace IDs. Titles, descriptions, rule messages,
 * log bodies and people are never included. The server validates it again.
 */
export function buildInvestigationContext(page: Page, monitor: Monitor | undefined, traceIds: readonly string[], now: number): ContextResult {
  if (page.source !== 'monitor') return { ok: false, reason: 'Only pages created by an alert rule can be investigated.' };
  if (!monitor || monitor.id !== page.monitorId) return { ok: false, reason: 'The alert rule for this page is not loaded.' };
  if (!page.alertStatus) return { ok: false, reason: 'This page has no alert level.' };
  const start = page.triggeredAt - Math.max(monitor.windowMinutes, 5) * MINUTE;
  const end = Math.min(page.resolvedAt ?? now, now, start + SRE_LIMITS.maxWindowMs);
  const result = validateContext({
    pageId: page.id,
    triggeredAt: page.triggeredAt,
    service: page.service,
    ruleId: monitor.id,
    signal: monitor.signal,
    level: page.alertStatus,
    windowStart: start,
    windowEnd: end,
    traceIds: [...new Set(traceIds.map((id) => id.toLowerCase()).filter((id) => TRACE_ID.test(id)))].slice(0, SRE_LIMITS.maxTraceIds),
  }, now);
  if (!result.ok) {
    return { ok: false, reason: /history|window/.test(result.reason) ? 'This page is outside the seven-day history the SRE Agent can investigate.' : 'This page cannot be described safely to the SRE Agent.' };
  }
  return { ok: true, context: result.value };
}

export const utcText = (at: number | string) => new Date(at).toISOString().replace('T', ' ').replace(/\.\d+Z$/, 'Z');
