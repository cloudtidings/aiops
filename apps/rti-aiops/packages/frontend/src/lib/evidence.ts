import type { Page } from '@oncall';
import type { LogEntry, MirrorSample, RequestInput, RequestSource, TelemetryBundle } from '@telemetry';

type LogSource = NonNullable<LogEntry['source']>;
export type SourceLog = Pick<LogEntry, 'service' | 'severity' | 'body' | 'traceId'> & { t: string; source: LogSource };
type SourceMetric = { t: string; service: string; source: 'OTELMetrics'; name: string; value: number; unit: string };
export type SourceRow = (RequestInput & { source: RequestSource }) | SourceLog | SourceMetric | MirrorSample;

export function requestTotals(requests: RequestInput[]) {
  return requests.reduce((total, row) => ({
    requests: total.requests + row.requests, errors: total.errors + row.errors,
  }), { requests: 0, errors: 0 });
}

export function sourcePanels(bundle: TelemetryBundle) {
  const inputs = bundle.requestInputs;
  if (bundle.source !== 'live' || !inputs) return null;

  function panel(source: RequestSource, requests: RequestInput[], logSources: LogSource[]) {
    const rows: SourceRow[] = requests.slice(0, 2).map((row) => ({ ...row, source }));
    let missing: string[] = requests.length ? [] : [source];
    for (const table of logSources) {
      const logs = bundle.logs.filter((log) => (log.source ?? 'OTELLogs') === table).slice(0, 2);
      if (!logs.length) missing.push(table);
      for (const log of logs) rows.push({ ...log, t: log.ts, source: table });
    }
    if (source === 'OTELTraces') {
      const latest = bundle.metrics.flatMap(({ name, unit, points }) => {
        const point = points.at(-1);
        return point ? [{ ...point, name, unit }] : [];
      }).sort((a, b) => b.t.localeCompare(a.t)).slice(0, 2);
      if (!latest.length) missing.push('OTELMetrics');
      for (const point of latest) rows.push({ ...point, source: 'OTELMetrics' });
    }
    const inventory = source === 'AppRequests' ? bundle.mirrorInventory : undefined;
    let unregistered: string[] = [];
    if (inventory?.state === 'ready') {
      rows.push(...inventory.samples);
      unregistered = missing.filter((name) => !inventory.registered.includes(name));
      const accountedFor = new Set([...rows.map((row) => row.source), ...inventory.failed]);
      missing = inventory.registered.filter((name) => !accountedFor.has(name));
    } else if (inventory?.state === 'error') {
      missing = [];
    }
    rows.sort((a, b) => Date.parse(b.t) - Date.parse(a.t));
    return { rows, missing, unregistered, inventory, totals: requestTotals(requests) };
  }

  return {
    mirror: inputs.AppRequests ? panel('AppRequests', inputs.AppRequests, ['AppTraces', 'ContainerLogV2']) : null,
    otel: panel('OTELTraces', inputs.OTELTraces, ['OTELLogs']),
  };
}

/** Evidence is bounded by the loaded window, not the seven-day monitor history. */
export function pageEvidence(bundle: TelemetryBundle, page: Page) {
  const from = Math.max(page.triggeredAt - 5 * 60_000, Date.parse(bundle.generatedAt) - bundle.windowMinutes * 60_000);
  const to = Math.min(page.resolvedAt ?? Date.parse(bundle.generatedAt), Date.parse(bundle.generatedAt));
  const within = (value: string) => Date.parse(value) >= from && Date.parse(value) <= to;
  const traces = bundle.traces
    .filter((trace) => within(trace.start) && (!page.service || trace.services.includes(page.service)))
    .sort((a, b) => b.start.localeCompare(a.start)).slice(0, 5);
  const traceIds = new Set(traces.map((trace) => trace.traceId));
  const logs = bundle.logs
    .filter((log) => within(log.ts) && (!page.service || log.service === page.service || traceIds.has(log.traceId)))
    .sort((a, b) => b.ts.localeCompare(a.ts)).slice(0, 10);
  const metrics = bundle.metrics.flatMap((series) => {
    const point = series.points.filter((point) => within(point.t) && (!page.service || point.service === page.service))
      .sort((a, b) => b.t.localeCompare(a.t))[0];
    return point ? [{ name: series.name, unit: series.unit, type: series.type, aggregation: series.aggregation, point }] : [];
  });
  return { traces, logs, metrics };
}
