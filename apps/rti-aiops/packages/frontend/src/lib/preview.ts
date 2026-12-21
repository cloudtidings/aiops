import { buildSeed, evaluateMonitors, formatMonitorValue, type HistoryPoint } from '@rti-mock/oncall';
import type { LogEntry, TraceSummary } from '@telemetry';

type RequestBucket = HistoryPoint & { source: NonNullable<TraceSummary['source']> };
type SampleLog = Pick<LogEntry, 'service' | 'severity' | 'body' | 'traceId'> & {
  t: string;
  source: NonNullable<LogEntry['source']>;
};
type Metric = { t: string; service: string; source: 'OTELMetrics'; name: string; value: number; unit: string };
export type SampleRow = RequestBucket | SampleLog | Metric;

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
const logs = sample.filter((row) => 'body' in row).sort((a, b) => a.t.localeCompare(b.t));
const services = new Set(logs.map((log) => log.service));

/** Simulate recommendations by evaluating the app's sample thresholds, without loading a roster or publishing rules. */
export function analyzeTelemetry(rows: SampleRow[]) {
  const now = Date.parse(at('10:00'));
  const { monitors, teams } = buildSeed(now);
  const points = rows.filter((row) => 'requests' in row);
  const { status } = evaluateMonitors(monitors, { bucketMinutes: 5, points }, now);
  return monitors.flatMap((monitor) => {
    const result = status.find((item) => item.monitorId === monitor.id);
    const bucket = points.find((point) => point.service === monitor.service);
    if (!bucket || result?.state !== 'alert' || result.value === null) return [];
    return [{
      id: monitor.id,
      title: monitor.name,
      priority: monitor.priority,
      team: teams.find((team) => team.id === monitor.teamId)?.name ?? monitor.teamId,
      service: bucket.service,
      source: bucket.source,
      observed: formatMonitorValue(monitor, result.value),
      signal: monitor.signal,
      threshold: formatMonitorValue(monitor, monitor.alert),
      windowMinutes: monitor.windowMinutes,
    }];
  });
}

export type Proposal = ReturnType<typeof analyzeTelemetry>[number];

/** A deliberately bounded keyword search, not an LLM or a query endpoint. */
export function findLogs(question: string) {
  const text = question.toLowerCase()
    .replace(/\b(errors?|failures?|failed)\b/g, 'error')
    .replace(/\bwarnings?\b/g, 'warn')
    .replace(/\btimeouts\b/g, 'timeout');
  const terms = (text.match(/[a-z0-9]+/g) ?? [])
    .filter((word) => !/^(show|me|the|all|what|happened|on|in|for|from|logs?|trace|id|service|are|find|list|how|many|there)$/.test(word));
  if (!terms.length && !/\blogs?\b/.test(text)) return [];
  return logs.filter((log) => {
    const origin = log.source === 'OTELLogs' ? 'OTel Eventhouse' : 'Azure Monitor mirror';
    const entry = `${origin} ${log.source} ${log.severity} ${log.body}`.toLowerCase();
    return terms.every((term) => {
      if (services.has(term)) return term === log.service;
      if (/^[0-9a-f]{8,32}$/.test(term)) return log.traceId.startsWith(term);
      return entry.includes(term);
    });
  });
}
