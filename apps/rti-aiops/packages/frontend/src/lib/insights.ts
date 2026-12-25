import { formatMonitorValue, type OnCallModel } from '@rti-mock/oncall';
import type { RequestSource, TelemetryBundle } from '@telemetry';
import type { SourceLog } from './evidence';

type Inputs = { service: string; source: RequestSource; t: string; requests: number }[];

/** Use evaluated history for thresholds, never the per-service totals or the few rows visible in a panel. */
export function proposalsFor(
  { monitors, monitorStatus, teams, pages }: Pick<OnCallModel, 'monitors' | 'monitorStatus' | 'teams' | 'pages'>,
  inputs: Inputs,
  now: number,
) {
  return monitors.flatMap((monitor) => {
    const latest = monitorStatus.find((item) => item.monitorId === monitor.id)?.points.at(-1);
    const start = now - monitor.windowMinutes * 60_000;
    if (!monitor.service || !latest || latest.state !== 'alert' || latest.value === null || latest.t <= start || latest.t > now) return [];
    const sources = new Set(inputs.filter((row) => row.service === monitor.service && row.requests > 0
      && Date.parse(row.t) >= start && Date.parse(row.t) <= now).map((row) => row.source));
    if (!sources.size) return [];
    const page = pages.find((item) => item.monitorId === monitor.id && item.status !== 'resolved');
    const team = teams.find((item) => item.id === (page?.teamId ?? monitor.teamId));
    return [{
      id: monitor.id, title: monitor.name, priority: monitor.priority,
      team: team?.name ?? 'Unassigned', service: monitor.service, source: [...sources].join(' + '),
      observed: formatMonitorValue(monitor, latest.value), signal: monitor.signal,
      threshold: formatMonitorValue(monitor, monitor.alert), below: monitor.comparison === 'below',
      windowMinutes: monitor.windowMinutes, pageId: page?.id, hasOtel: sources.has('OTELTraces'),
    }];
  });
}

export type Proposal = ReturnType<typeof proposalsFor>[number];

export function liveProposals(model: OnCallModel, bundle: TelemetryBundle) {
  const inputs = bundle.requestInputs;
  if (bundle.source !== 'live' || !inputs) return [];
  return proposalsFor(model, [
    ...inputs.OTELTraces.map((row) => ({ ...row, source: 'OTELTraces' as const })),
    ...(inputs.AppRequests ?? []).map((row) => ({ ...row, source: 'AppRequests' as const })),
  ], Date.parse(bundle.generatedAt));
}

export function liveLogs(bundle: TelemetryBundle): SourceLog[] {
  if (bundle.source !== 'live') return [];
  const end = Date.parse(bundle.generatedAt);
  const start = end - bundle.windowMinutes * 60_000;
  return bundle.logs.filter(({ ts }) => Date.parse(ts) >= start && Date.parse(ts) <= end)
    .map(({ ts, source, service, severity, body, traceId }) => ({
      t: ts, source: source ?? 'OTELLogs', service, severity, body, traceId: traceId ?? '',
    })).sort((a, b) => Date.parse(a.t) - Date.parse(b.t));
}

const validTrace = (id: string) => /^[a-f0-9]{32}$/i.test(id) && !/^0+$/.test(id);

/** Only link an actual trace seen in both sources, not two different mirror tables. */
export function sharedTrace(logs: SourceLog[]) {
  const otel = new Set(logs.filter((row) => row.source === 'OTELLogs' && validTrace(row.traceId))
    .map((row) => row.traceId.toLowerCase()));
  return [...logs].reverse().find((row) => row.source !== 'OTELLogs' && otel.has(row.traceId.toLowerCase()))?.traceId;
}

export function logPrompts(logs: SourceLog[]) {
  const newest = [...logs].reverse();
  const trace = sharedTrace(logs) ?? newest.find((row) => validTrace(row.traceId))?.traceId;
  const error = newest.find((row) => row.severity === 'ERROR');
  const timeout = newest.find((row) => /timeout/i.test(row.body));
  const service = (row?: SourceLog) => row && /^[\w.-]+$/.test(row.service) ? `${row.service} ` : '';
  return [
    `Show ${service(error)}errors`,
    ...(trace ? [`What happened on trace ${trace.slice(0, 8)}?`] : []),
    logs.some((row) => row.source !== 'OTELLogs' && row.severity === 'WARN') ? 'Show warnings from Azure Monitor' : 'Show warnings',
    timeout ? `Find ${service(timeout)}timeouts` : 'Show all logs',
  ];
}

/** Bounded keyword search. No query text or log messages leave the browser. */
export function matchLogs(logs: SourceLog[], question: string) {
  const text = question.toLowerCase()
    .replace(/\b(errors?|failures?|failed)\b/g, 'error')
    .replace(/\bwarnings?\b/g, 'warn')
    .replace(/\btimeouts\b/g, 'timeout');
  const terms = (text.match(/[a-z0-9]+(?:[_.-][a-z0-9]+)*/g) ?? [])
    .filter((word) => !/^(show|me|the|all|what|happened|on|in|for|from|logs?|trace|id|service|are|find|list|how|many|there)$/.test(word));
  if (!terms.length && !/\blogs?\b/.test(text)) return [];
  const services = new Set(logs.map((log) => log.service.toLowerCase()));
  return logs.filter((log) => {
    const origin = log.source === 'OTELLogs' ? 'OTel OpenTelemetry Eventhouse' : 'Azure Monitor mirror';
    const entry = `${origin} ${log.source} ${log.severity} ${log.body}`.toLowerCase();
    return terms.every((term) => {
      if (services.has(term)) return term === log.service.toLowerCase();
      if (/^[0-9a-f]{8,32}$/.test(term)) return log.traceId.toLowerCase().startsWith(term);
      return entry.includes(term);
    });
  });
}
