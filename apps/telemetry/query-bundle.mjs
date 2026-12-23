import { buildBundle, buildHistory } from './bundle.mjs';
import { ConnectRequiredError, MIRROR_TABLES_KQL } from './client/kusto-browser.ts';

const MAX_MINUTES = 360;
const SPAN_LIMIT = 80_000;
const MIRROR_BATCH_SIZE = 8;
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

function serverRequests(lookback, combinedView) {
  return combinedView ? `${combinedView}(${lookback})
| where not(Finite)
| project StartTime=Timestamp, service=Service, durationMs=DurationMs, failed=Failed, Source` : `OTELTraces
| where StartTime > ago(${lookback}) and SpanKind == 'SPAN_KIND_SERVER'
| extend service=${ATTRS.service}, durationMs=datetime_diff('microsecond', EndTime, StartTime) / 1000.0, failed=SpanStatus == 'STATUS_CODE_ERROR', Source='OTELTraces'`;
}

/** Per-service server-span health in 5-minute buckets over several days, for the on-call monitors. */
async function fetchHistory({ target, historyDays = HISTORY_DAYS, query }) {
  const days = Math.min(7, Math.max(1, Number.parseInt(historyDays, 10) || HISTORY_DAYS));
  const combined = target.sources === 'combined';
  const requests = serverRequests(`${days}d`, combined ? 'AiopsRequests' : null);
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

async function fetchRequestSummaries(target, minutes, query) {
  const combined = target.sources === 'combined';
  const requests = serverRequests(`${minutes}m`, combined ? 'AiopsRequestSources' : null);
  const rows = await query(`${requests}
| summarize t=max(StartTime), requests=count(), errors=countif(failed), p95=percentile(durationMs, 95),
    valid=countif(isnotnull(failed) and isfinite(durationMs) and durationMs >= 0)
    by source=Source, service=coalesce(service, 'unknown')
| order by t desc, service asc`, target);
  if (rows.some((row) => (row.source !== 'OTELTraces' && !(combined && row.source === 'AppRequests'))
    || !row.service || !Number.isFinite(Date.parse(row.t)) || !Number.isSafeInteger(row.requests) || row.requests <= 0
    || row.valid !== row.requests || !Number.isSafeInteger(row.errors) || row.errors < 0 || row.errors > row.requests
    || !Number.isFinite(row.p95) || row.p95 < 0)) {
    throw new Error('Incomplete request summaries. Check Eventhouse columns and values.');
  }
  return rows;
}

function mirrorSamples(name, minutes) {
  return `external_table('${name}')
| where TimeGenerated between (ago(${minutes}m) .. now())
| top 2 by TimeGenerated desc
| project source='${name}', t=TimeGenerated,
    service=substring(coalesce(tostring(column_ifexists('AppRoleName','')), tostring(column_ifexists('ContainerName','')),
        tostring(column_ifexists('ServiceName','')), tostring(column_ifexists('Computer','')), 'unknown'), 0, 128),
    signal=substring(coalesce(tostring(column_ifexists('Message','')), tostring(column_ifexists('LogMessage','')),
        tostring(column_ifexists('SyslogMessage','')), tostring(column_ifexists('OperationName','')),
        tostring(column_ifexists('Name','')), tostring(column_ifexists('Category',''))), 0, 256)`;
}

function isSessionFailure(error) {
  return error instanceof ConnectRequiredError || error?.name === 'AbortError' || error?.status === 401;
}

async function fetchMirrorInventory(target, bundle, query) {
  let tables;
  try {
    tables = await query(MIRROR_TABLES_KQL, target);
  } catch (error) {
    if (isSessionFailure(error)) throw error;
    return { state: 'error' };
  }
  if (tables.some(({ TableName }) => typeof TableName !== 'string' || !TableName)) return { state: 'error' };
  // Reuse normalized evidence, but probe tables that the global log cap may have crowded out.
  const observed = new Set(bundle.logs.map((row) => row.source).filter((name) => name !== 'OTELLogs'));
  if (bundle.requestInputs.AppRequests.length) observed.add('AppRequests');
  const registered = [...new Set([...observed, ...tables.map(({ TableName }) => TableName)])].sort();
  const samples = [];
  const failed = [];
  const pending = [];
  for (const name of registered) {
    if (observed.has(name)) continue;
    // Same identifier contract as catalog registration. Never interpolate arbitrary metadata.
    if (/^[A-Za-z0-9_][A-Za-z0-9_.-]{0,1023}$/.test(name)) pending.push(name);
    else failed.push(name);
  }
  async function probe(names) {
    const legs = names.map((name) => mirrorSamples(name, bundle.windowMinutes));
    const csl = legs.length === 1 ? legs[0] : `union (${legs.join('),\n(')})`;
    let rows;
    try {
      rows = await query(csl, target);
    } catch (error) {
      if (isSessionFailure(error)) throw error;
      // Isolate a bad schema or denied table without retrying throttles and network failures.
      if (names.length > 1 && (error?.status === 400 || error?.status === 403)) {
        for (const name of names) await probe([name]);
      } else {
        failed.push(...names);
      }
      return;
    }
    if (rows.some((row) => !names.includes(row.source) || typeof row.t !== 'string' || !Number.isFinite(Date.parse(row.t))
      || typeof row.service !== 'string' || typeof row.signal !== 'string')) {
      failed.push(...names);
      return;
    }
    samples.push(...rows);
  }
  for (let i = 0; i < pending.length; i += MIRROR_BATCH_SIZE) {
    await probe(pending.slice(i, i + MIRROR_BATCH_SIZE));
  }
  return { state: 'ready', registered, samples, failed };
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
| ${combined ? `top ${SPAN_LIMIT} by startTime desc` : `take ${SPAN_LIMIT}`}`;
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
  const [spanRows, logRows, metricRows, historyValue, sourceSummaries] = await Promise.all([
    query(spans, target),
    query(logs, target),
    query(metrics, target),
    history ?? fetchHistory({ target, historyDays, query }),
    // Combined detail prefers OTel for matching requests, but both panels need their own copy.
    combined ? fetchRequestSummaries(target, window, query) : undefined,
  ]);
  if (combined && (spanRows.some((row) => !['OTELTraces', 'AppRequests'].includes(row.source) || !row.service || !row.startTime
    || !Number.isFinite(row.durationMs) || row.durationMs < 0 || (row.spanKind === 'SPAN_KIND_SERVER' && !row.status))
    || logRows.some((row) => !['OTELLogs', 'AppTraces', 'ContainerLogV2'].includes(row.source)
      || !row.ts || !row.service || !row.severity || row.body == null)
    || metricRows.some((row) => !row.name || !row.t || !Number.isFinite(row.type === 'Sum' ? row.sumValue : row.avgValue)))) {
    throw new Error('Incomplete combined telemetry evidence. Check Eventhouse columns and values.');
  }
  // OTel-only detail already has every request unless the span query hit its limit.
  const requestSummaries = !combined && spanRows.length >= SPAN_LIMIT
    ? await fetchRequestSummaries(target, window, query) : sourceSummaries;
  const generatedAt = new Date().toISOString();
  const bundle = buildBundle({
    spans: spanRows,
    requestSummaries,
    logs: logRows,
    metrics: metricRows,
    history: historyValue,
    windowMinutes: window,
    generatedAt,
    source,
    combined,
    limits,
  });
  if (combined && source === 'live') bundle.mirrorInventory = await fetchMirrorInventory(target, bundle, query);
  return bundle;
}

export function createTelemetryQueries(query) {
  if (typeof query !== 'function') throw new TypeError('A read-only query function is required.');
  return {
    clampMinutes,
    fetchBundle: (options) => fetchBundle({ ...options, query }),
    fetchHistory: (options) => fetchHistory({ ...options, query }),
  };
}
