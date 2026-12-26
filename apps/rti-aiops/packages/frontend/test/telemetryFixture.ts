import { buildSeed, evaluateMonitors } from '@rti-mock/oncall';
import type { SourceRow as SampleRow } from '../src/lib/evidence';
import { matchLogs, proposalsFor } from '../src/lib/insights.ts';

const at = (time: string) => `2026-06-18T14:${time}Z`;
export const traceId = '7ca190e2b2644eebb985516f880f1340';

export const mirror: SampleRow[] = [
  { t: at('00:00'), source: 'AppRequests', service: 'checkout', requests: 600, errors: 84, p95: 480 },
  { t: at('02:18'), source: 'ContainerLogV2', service: 'gateway', severity: 'INFO', body: 'Ready to accept traffic', traceId: '' },
  { t: at('05:00'), source: 'AppRequests', service: 'checkout', requests: 600, errors: 132, p95: 590 },
  { t: at('07:13'), source: 'ContainerLogV2', service: 'checkout', severity: 'WARN', body: 'Payment retry limit reached', traceId },
  { t: at('07:14'), source: 'AppTraces', service: 'checkout', severity: 'ERROR', body: 'POST /checkout returned 504', traceId },
];

export const eventhouse: SampleRow[] = [
  { t: at('00:00'), source: 'OTELTraces', service: 'payment', requests: 400, errors: 12, p95: 460 },
  { t: at('03:25'), source: 'OTELLogs', service: 'inventory', severity: 'INFO', body: 'Stock reservation confirmed', traceId: '' },
  { t: at('05:00'), source: 'OTELTraces', service: 'payment', requests: 400, errors: 20, p95: 920 },
  { t: at('07:11'), source: 'OTELMetrics', service: 'payment', name: 'demo.request.duration', value: 940, unit: 'ms' },
  { t: at('07:12'), source: 'OTELLogs', service: 'payment', severity: 'ERROR', body: 'Authorization timeout', traceId },
];

export const sample = [...mirror, ...eventhouse];
export const logs = sample.filter((row) => 'body' in row).sort((a, b) => a.t.localeCompare(b.t));

/** Simulate recommendations by evaluating the app's sample thresholds, without loading a roster or publishing rules. */
export function analyzeTelemetry(rows: SampleRow[]) {
  const now = Date.parse(at('10:00'));
  const { monitors, teams } = buildSeed(now);
  const points = rows.filter((row) => 'requests' in row);
  const { status } = evaluateMonitors(monitors, { bucketMinutes: 5, points }, now);
  return proposalsFor({ monitors, monitorStatus: status, teams, pages: [] }, points, now);
}

export function findLogs(question: string) {
  return matchLogs(logs, question);
}
