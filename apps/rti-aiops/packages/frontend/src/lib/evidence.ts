import type { Page } from '@oncall';
import type { TelemetryBundle } from '@telemetry';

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
