import type { Page } from '@oncall';
import type { LogEntry, MirrorSample, RequestInput, RequestSource, SignalCount, TelemetryBundle } from '@telemetry';

type LogSource = NonNullable<LogEntry['source']>;
export type SourceLog = Pick<LogEntry, 'service' | 'severity' | 'body' | 'traceId'> & { t: string; source: LogSource };
type SourceMetric = { t: string; service: string; source: 'OTELMetrics'; name: string; value: number; unit: string };
export type SourceRow = (RequestInput & { source: RequestSource }) | SourceLog | SourceMetric | MirrorSample;

export function requestTotals(requests: RequestInput[]) {
  return requests.reduce((total, row) => ({
    requests: total.requests + row.requests, errors: total.errors + row.errors,
  }), { requests: 0, errors: 0 });
}

function countSignals(counts: SignalCount[], samples: MirrorSample[] = []) {
  const total = { requests: 0, errors: 0, synthetic: 0, logs: 0, errorLogs: 0, unclassified: 0, metrics: 0 };
  for (const row of counts) {
    if ('synthetic' in row) {
      total.requests += row.records;
      total.errors += row.errors;
      total.synthetic += row.synthetic;
    } else if ('unclassified' in row) {
      total.logs += row.records;
      total.errorLogs += row.errors;
      total.unclassified += row.unclassified;
    } else {
      total.metrics += row.records;
    }
  }
  for (const sample of samples) total.metrics += sample.metricRecords ?? 0;
  const times = [...counts, ...samples.filter((sample) => sample.metricRecords != null)].map(({ t }) => t);
  const latest = times.sort((a, b) => Date.parse(b) - Date.parse(a))[0];
  return { ...total, latest };
}

function signalType(row: SourceRow) {
  if ('requests' in row || row.source === 'AppRequests') return 'Requests';
  if ('body' in row || row.source === 'AppTraces' || row.source === 'ContainerLogV2') return 'Logs';
  if ('name' in row || row.metricRecords != null) return 'Metrics';
  return 'Other';
}

export function telemetryOverview(bundle: TelemetryBundle) {
  const inputs = bundle.requestInputs;
  if (bundle.source !== 'live' || !inputs) return null;

  function coverage(source: RequestSource, requests: RequestInput[], logSources: LogSource[]) {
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
      const accountedFor = new Set([...rows.map((row) => row.source), ...inventory.failed,
        ...(bundle.signalCounts ?? []).map((row) => row.source)]);
      missing = inventory.registered.filter((name) => !accountedFor.has(name));
    } else if (inventory?.state === 'error') {
      missing = [];
    }
    rows.sort((a, b) => Date.parse(b.t) - Date.parse(a.t));
    return { rows, missing, unregistered, inventory, totals: requestTotals(requests) };
  }

  const otel = coverage('OTELTraces', inputs.OTELTraces, ['OTELLogs']);
  const mirror = inputs.AppRequests ? coverage('AppRequests', inputs.AppRequests, ['AppTraces', 'ContainerLogV2']) : null;
  const timeline = [
    ...otel.rows.map((row) => ({ origin: 'OpenTelemetry', kind: signalType(row), row })),
    ...(mirror?.rows ?? []).map((row) => {
      const kind = signalType(row);
      return { origin: kind === 'Other' ? 'External Delta' : 'Azure Monitor', kind, row };
    }),
  ].sort((a, b) => Date.parse(b.row.t) - Date.parse(a.row.t));

  const counts = bundle.signalCounts;
  const samples = mirror?.inventory?.state === 'ready' ? mirror.inventory.samples : [];
  // Never add per-source observations: the same trace/span can appear in both.
  const measured = mirror && counts ? {
    otel: countSignals(counts.filter(({ source }) => source.startsWith('OTEL'))),
    mirror: countSignals(counts.filter(({ source }) => !source.startsWith('OTEL')), samples),
    total: countSignals(counts, samples),
  } : null;
  return { otel, mirror, timeline, measured };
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
