import { MINUTE, SERVICES, type Monitor, type RuleDraft } from '@rti-mock/oncall';

const BUCKET = 5 * MINUTE;
const TEST_BUCKETS = 12;
export const MIN_TRAINING_BUCKETS = 24;
export const MAX_ANALYSIS_AGE = 15 * MINUTE;

// Match the Activator source's completed five-minute windows and precision. Allow one extra bin for ingestion.
export const RECOMMENDATIONS_KQL = `let cutoff = bin(now(), 5m) - 5m;
let windowStart = cutoff - 1d;
let buckets = materialize(
    OTELTraces
    | where StartTime >= windowStart and StartTime < cutoff and SpanKind == 'SPAN_KIND_SERVER'
    | extend Service=tostring(ResourceAttributes['service.name'])
    | where Service in (dynamic(${JSON.stringify(SERVICES)}))
    | where not(coalesce(tobool(ResourceAttributes['demo.synthetic']), false)
        and tostring(ResourceAttributes['deployment.environment.name']) == 'demo' and isempty(ResourceAttributes['k8s.cluster.name']))
    | project Service, StartTime, SpanStatus, DurationMs=datetime_diff('microsecond', EndTime, StartTime) / 1000.0
    | summarize Requests=count(), Errors=countif(SpanStatus == 'STATUS_CODE_ERROR'),
        Unknown=countif(SpanStatus !in ('STATUS_CODE_OK','STATUS_CODE_UNSET','STATUS_CODE_ERROR')),
        Invalid=countif(isnull(DurationMs) or DurationMs < 0), P95=percentile(DurationMs, 95)
        by Service, Bucket=bin(StartTime, 5m)
);
union
    (buckets | where Requests >= 40 and Unknown == 0 | project Service, Bucket, Signal='error_rate', Reading=round(100.0 * Errors / Requests, 2)),
    (buckets | where Requests >= 40 and Invalid == 0 | project Service, Bucket, Signal='p95_latency', Reading=round(P95, 1)),
    (buckets | project Service, Bucket, Signal='request_rate', Reading=round(Requests / 5.0, 1))
| make-series Observed=max(Reading) default=real(null) on Bucket from windowStart to cutoff step 5m by Service, Signal
| extend Filled=series_fill_backward(series_fill_forward(Observed))
| extend (Flags, Scores, Predictions)=series_decompose_anomalies(Filled, 1.5, -1, 'avg', ${TEST_BUCKETS})
| mv-expand Bucket, Observed, Flags, Predictions
| where isnotnull(Observed)
| project Service, Signal, Time=todatetime(Bucket), Value=toreal(Observed), Flag=toint(Flags), Expected=toreal(Predictions), AsOf=cutoff`;

type Signal = Exclude<Monitor['signal'], 'no_data'>;
type Sample = { time: number; value: number; expected: number; flag: number };

export interface Recommendation {
  service: string;
  signal: Signal;
  comparison: RuleDraft['comparison'];
  alert: number;
  observed: number;
  expected: number;
  time: number;
  trainingSize: number;
}

// Fit a one-dimensional k-nearest-neighbours novelty detector per service and signal.
// Each training point counts itself at distance zero; leave it out when learning the 95th-percentile radius.
function fitNeighbours(training: number[]) {
  const k = 5;
  const ascending = (a: number, b: number) => a - b;
  const sorted = [...training].sort(ascending);
  const distances = (value: number, neighbours: number[]) => neighbours.map((other) => Math.abs(other - value)).sort(ascending);
  const radii = sorted.map((value, i) => distances(value, sorted.slice(Math.max(0, i - k), i + k + 1))[k]).sort(ascending);
  const radius = radii[Math.floor((radii.length - 1) * 0.95)];
  return {
    low: sorted[Math.floor((sorted.length - 1) * 0.01)],
    high: sorted[Math.ceil((sorted.length - 1) * 0.99)],
    unusual: (value: number) => distances(value, sorted)[k - 1] > radius,
  };
}

export function analyzeTraceSeries(rows: Record<string, unknown>[], now: number) {
  const series = new Map<string, { service: string; signal: Signal; samples: Map<number, Sample> }>();
  const asOf = Date.parse(String(rows[0]?.AsOf));
  if (rows.length && (!Number.isFinite(asOf) || asOf % BUCKET !== 0 || asOf > now || now - asOf > MAX_ANALYSIS_AGE)) {
    throw new Error('The OTELTraces analysis is not current. Check the clock and retry.');
  }
  const testStart = asOf - TEST_BUCKETS * BUCKET;
  for (const { Service: service, Signal: signal, Time, Value: value, Expected: expected, Flag: flag, AsOf } of rows) {
    const time = Date.parse(String(Time));
    if (typeof service !== 'string' || !SERVICES.some((name) => name === service)
      || (signal !== 'error_rate' && signal !== 'p95_latency' && signal !== 'request_rate')
      || Date.parse(String(AsOf)) !== asOf || !Number.isFinite(time) || time % BUCKET !== 0 || time < asOf - 24 * 60 * MINUTE || time >= asOf
      || typeof value !== 'number' || !Number.isFinite(value) || value < 0 || (signal === 'error_rate' && value > 100)
      || typeof expected !== 'number' || !Number.isFinite(expected) || (flag !== 0 && flag !== 1 && flag !== -1)) {
      throw new Error('Unexpected OTELTraces analysis results. Check the Eventhouse schema and retry.');
    }
    const key = `${service}:${signal}`;
    const group = series.get(key) ?? { service, signal, samples: new Map<number, Sample>() };
    if (group.samples.has(time)) throw new Error('Eventhouse returned duplicate analysis buckets. Retry the analysis.');
    group.samples.set(time, { time, value, expected, flag });
    series.set(key, group);
  }

  const recommendations: Recommendation[] = [];
  let evaluated = 0;
  for (const { service, signal, samples } of series.values()) {
    const points = [...samples.values()];
    const training = points.filter((point) => point.time < testStart).map((point) => point.value);
    const recent = points.filter((point) => point.time >= testStart).sort((a, b) => b.time - a.time);
    if (training.length < MIN_TRAINING_BUCKETS || !recent.length) continue;
    evaluated++;
    if (!recent.some((point) => point.flag !== 0)) continue;
    const model = fitNeighbours(training);
    for (const direction of signal === 'request_rate' ? [1, -1] : [1]) {
      const below = direction === -1;
      for (const { time, value, flag, expected } of recent) {
        if (flag !== direction || !model.unusual(value)) continue;
        const boundary = below ? Math.min(expected, model.low) : Math.max(expected, model.high);
        const alert = Number(((value + boundary) / 2).toFixed(signal === 'error_rate' ? 2 : 1));
        if (below ? alert >= boundary || alert < value : alert <= boundary || alert > value) continue;
        recommendations.push({
          service, signal, comparison: below ? 'below' : 'above', alert, time,
          observed: value, expected, trainingSize: training.length,
        });
        break;
      }
    }
  }
  return { asOf, evaluated, recommendations: recommendations.sort((a, b) => b.time - a.time) };
}

export function relatedAlert(rules: Monitor[], suggestion: Recommendation) {
  return rules.find((rule) => rule.authored?.fabric && rule.service === suggestion.service
    && rule.signal === suggestion.signal && (rule.comparison ?? 'above') === suggestion.comparison);
}
