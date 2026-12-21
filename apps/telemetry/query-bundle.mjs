import { buildBundle, buildHistory } from './bundle.mjs';

const MAX_MINUTES = 360;
// On-call monitors are evaluated over days of coarse buckets, not the minute-level bundle window.
const HISTORY_DAYS = 7;
const HISTORY_BUCKET_MINUTES = 5;

const ATTRS = {
  service: "tostring(ResourceAttributes['service.name'])",
  version: "tostring(ResourceAttributes['service.version'])",
  pod: "tostring(ResourceAttributes['k8s.pod.name'])",
  node: "tostring(ResourceAttributes['k8s.node.name'])",
};

export function clampMinutes(value, fallback = 60) {
  const parsed = Number.parseInt(String(value ?? ''), 10);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.min(Math.max(parsed, 5), MAX_MINUTES);
}

/** Per-service server-span health in 5-minute buckets over several days, for the on-call monitors. */
async function fetchHistory({ target, historyDays = HISTORY_DAYS, query }) {
  const days = Math.min(7, Math.max(1, Number.parseInt(historyDays, 10) || HISTORY_DAYS));
  const combined = target.sources === 'combined';
  const requests = combined ? `AiopsRequests(${days}d)
| where not(Finite)
| project StartTime=Timestamp, service=Service, durationMs=DurationMs, failed=Failed, Source` : `OTELTraces
| where StartTime > ago(${days}d) and SpanKind == 'SPAN_KIND_SERVER'
| extend service=${ATTRS.service}, durationMs=datetime_diff('microsecond', EndTime, StartTime) / 1000.0, failed=SpanStatus == 'STATUS_CODE_ERROR'`;
  const rows = await query(
    `${requests}
| where isnotempty(service)
| summarize requests=count(), errors=countif(failed), avgMs=avg(durationMs),
    ${combined ? 'valid=countif(isnotnull(failed) and isfinite(durationMs) and durationMs >= 0), sources=make_set(Source),' : ''}
    p50=percentile(durationMs, 50), p95=percentile(durationMs, 95), p99=percentile(durationMs, 99)
    by t=bin(StartTime, ${HISTORY_BUCKET_MINUTES}m), service${combined ? '' : '\n| take 50000'}`,
    target,
  );
  if (combined && rows.some((row) => !row.service || !row.t || !row.requests
    || row.valid !== row.requests || ![row.errors, row.avgMs, row.p50, row.p95, row.p99].every(Number.isFinite))) {
    throw new Error('Incomplete combined request history. Check schema, values and result limits.');
  }
  return buildHistory(rows, {
    bucketMinutes: HISTORY_BUCKET_MINUTES,
    from: new Date(Date.now() - days * 86_400_000).toISOString(),
  });
}

/** `history` may be passed in (a value or a promise) so a polled server can reuse a cached copy. */
async function fetchBundle({ minutes = 60, target, source = 'live', limits, history, historyDays = HISTORY_DAYS, query }) {
  const window = clampMinutes(minutes);
  const combined = target.sources === 'combined';
  const spanInput = combined ? `union
    (AiopsRequests(${window}m)
     | where not(Finite)
     | project Source, Service, TraceID, SpanID, ParentID, SpanName, StartTime=Timestamp, DurationMs,
        SpanStatus=case(isnull(Failed), '', Failed, 'STATUS_CODE_ERROR', 'STATUS_CODE_OK'),
        SpanKind='SPAN_KIND_SERVER', ResourceAttributes, TraceAttributes),
    (OTELTraces | where StartTime > ago(${window}m) and SpanKind != 'SPAN_KIND_SERVER'
     | where not(tobool(ResourceAttributes['demo.synthetic']) == true and tostring(ResourceAttributes['deployment.environment.name']) == 'demo' and isempty(ResourceAttributes['k8s.cluster.name']))
     | project Source='OTELTraces', Service=coalesce(${ATTRS.service},'unknown'), TraceID, SpanID, ParentID, SpanName, StartTime,
        DurationMs=(EndTime-StartTime)/1ms, SpanStatus, SpanKind, ResourceAttributes, TraceAttributes)` :
    `OTELTraces
| where StartTime > ago(${window}m)`;
  const spans = `${spanInput}
| project traceId=TraceID, spanId=SpanID, parentId=ParentID, name=SpanName, status=SpanStatus, spanKind=SpanKind,
    startTime=StartTime, durationMs=${combined ? 'DurationMs, source=Source' : "datetime_diff('microsecond', EndTime, StartTime) / 1000.0"},
    service=${combined ? 'Service' : ATTRS.service}, version=${ATTRS.version}, pod=${ATTRS.pod}, node=${ATTRS.node},
    cluster=tostring(ResourceAttributes['k8s.cluster.name']), namespace=tostring(ResourceAttributes['k8s.namespace.name']),
    environment=tostring(ResourceAttributes['deployment.environment.name']),
    scenario=tostring(TraceAttributes['demo.scenario']), outcome=tostring(TraceAttributes['outcome'])
| ${combined ? 'top 80000 by startTime desc' : 'take 80000'}`;
  const logInput = combined ? `AiopsLogs(${window}m)
| where not(Finite)
| extend SeverityText=case(SeverityNumber >= 21, 'FATAL', SeverityNumber >= 17, 'ERROR', SeverityNumber >= 13, 'WARN',
    SeverityNumber >= 9, 'INFO', isnotnull(SeverityNumber), 'DEBUG', 'UNKNOWN')` : `OTELLogs
| where Timestamp > ago(${window}m)`;
  const logs = `${logInput}
| project ts=Timestamp, traceId=TraceID, spanId=SpanID, severity=SeverityText, body=Body,
    service=${combined ? 'Service, source=Source' : ATTRS.service}, version=${ATTRS.version}, pod=${ATTRS.pod}, node=${ATTRS.node},
    scenario=tostring(LogsAttributes['demo.scenario']), outcome=tostring(LogsAttributes['outcome']),
    runId=tostring(LogsAttributes['demo.run_id'])
| ${combined ? 'top 100000 by ts desc' : 'take 100000'}`;
  const metrics = `OTELMetrics
| where Timestamp > ago(${window}m) and isempty(ResourceAttributes['aiops.collector'])${combined ? `
| where not(tobool(ResourceAttributes['demo.synthetic']) == true and tostring(ResourceAttributes['deployment.environment.name']) == 'demo' and isempty(ResourceAttributes['k8s.cluster.name']))` : ''}
| summarize sumValue=sum(MetricValue), avgValue=avg(MetricValue), description=any(MetricDescription)
    by t=bin(Timestamp, 1m), name=MetricName, unit=MetricUnit, type=MetricType, service=${ATTRS.service},
    scenario=tostring(MetricAttributes['demo.scenario']), outcome=tostring(MetricAttributes['outcome'])
| take 100000`;
  const [spanRows, logRows, metricRows, historyValue] = await Promise.all([
    query(spans, target),
    query(logs, target),
    query(metrics, target),
    history ?? fetchHistory({ target, historyDays, query }),
  ]);
  if (combined && (spanRows.some((row) => !['OTELTraces', 'AppRequests'].includes(row.source) || !row.service || !row.startTime
    || !Number.isFinite(row.durationMs) || row.durationMs < 0 || (row.spanKind === 'SPAN_KIND_SERVER' && !row.status))
    || logRows.some((row) => !['OTELLogs', 'AppTraces', 'ContainerLogV2'].includes(row.source)
      || !row.ts || !row.service || !row.severity || row.body == null)
    || metricRows.some((row) => !row.name || !row.t || !Number.isFinite(row.type === 'Sum' ? row.sumValue : row.avgValue)))) {
    throw new Error('Incomplete combined telemetry evidence. Check Eventhouse columns and values.');
  }
  const generatedAt = new Date().toISOString();
  return buildBundle({
    spans: spanRows,
    logs: logRows,
    metrics: metricRows,
    history: historyValue,
    windowMinutes: window,
    generatedAt,
    source,
    combined,
    limits,
  });
}

export function createTelemetryQueries(query) {
  if (typeof query !== 'function') throw new TypeError('A read-only query function is required.');
  return {
    clampMinutes,
    fetchBundle: (options) => fetchBundle({ ...options, query }),
    fetchHistory: (options) => fetchHistory({ ...options, query }),
  };
}
