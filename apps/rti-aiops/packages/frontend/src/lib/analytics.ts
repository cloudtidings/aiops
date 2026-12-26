import type { RosterClient } from '@oncall';
import type { RequestInput } from '@telemetry';
import { requestTotals } from './evidence.ts';

export const rangeDays = { '24h': 1, '7d': 7, '30d': 30 };
export type AnalyticsRange = keyof typeof rangeDays;
type ServiceRequests = RequestInput & { totalMs: number; synthetic: number; asOf: string };
const SERVICE_LIMIT = 1000;

// Monitor history can mix AppRequests with OTELTraces. Bucket p95s cannot be averaged into a window p95.
export function serverRequestsKql(range: AnalyticsRange) {
  if (!Object.hasOwn(rangeDays, range)) throw new Error('Select a supported Analytics time range.');
  return `OTELTraces
| where StartTime >= ago(${range}) and StartTime < now() and SpanKind == 'SPAN_KIND_SERVER'
| project StartTime, SpanStatus, service=tostring(ResourceAttributes['service.name']),
    isSynthetic=tobool(ResourceAttributes['demo.synthetic']), durationMs=(EndTime - StartTime) / 1ms
| summarize requests=count(), errors=countif(SpanStatus == 'STATUS_CODE_ERROR'),
    synthetic=countif(isSynthetic), t=max(StartTime), totalMs=sum(durationMs), p95=percentile(durationMs, 95),
    invalid=countif(isnull(durationMs) or durationMs < 0 or SpanStatus !in ('STATUS_CODE_OK','STATUS_CODE_ERROR','STATUS_CODE_UNSET'))
    by service
| extend asOf=now()
| order by requests desc, service asc
| take ${SERVICE_LIMIT + 1}`;
}

export async function loadServerRequests(client: Pick<RosterClient, 'query'>, range: AnalyticsRange) {
  const rows = await client.query(serverRequestsKql(range));
  if (rows.length > SERVICE_LIMIT) throw new Error('Too many services to show complete totals. Select a shorter range.');
  const seen = new Set<string>();
  const records = rows.map(({ service, t, requests, errors, synthetic, totalMs, p95, invalid, asOf }): ServiceRequests => {
    if (typeof service !== 'string' || seen.has(service) || invalid !== 0
      || typeof t !== 'string' || !Number.isFinite(Date.parse(t))
      || typeof asOf !== 'string' || !Number.isFinite(Date.parse(asOf)) || asOf !== rows[0].asOf
      || Date.parse(t) > Date.parse(asOf) || Date.parse(t) < Date.parse(asOf) - rangeDays[range] * 86_400_000
      || typeof requests !== 'number' || !Number.isSafeInteger(requests) || requests <= 0
      || typeof errors !== 'number' || !Number.isSafeInteger(errors) || errors < 0 || errors > requests
      || typeof synthetic !== 'number' || !Number.isSafeInteger(synthetic) || synthetic < 0 || synthetic > requests
      || typeof totalMs !== 'number' || !Number.isFinite(totalMs) || totalMs < 0
      || typeof p95 !== 'number' || !Number.isFinite(p95) || p95 < 0) {
      throw new Error('Incomplete or invalid server span results. Check OTELTraces timestamps, statuses and column types.');
    }
    seen.add(service);
    return { service, t, requests, errors, synthetic, totalMs, p95, asOf };
  });
  return { initialized: true, records };
}

export function summarizeRequests(records: ServiceRequests[]) {
  if (!records.length) return null;
  const { requests, errors } = requestTotals(records);
  const synthetic = records.reduce((sum, row) => sum + row.synthetic, 0);
  const meanMs = records.reduce((sum, row) => sum + row.totalMs, 0) / requests;
  const latest = Math.max(...records.map(({ t }) => Date.parse(t)));
  return { requests, errors, synthetic, meanMs, latest, asOf: records[0].asOf };
}
