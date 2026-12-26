import { useState } from 'react';
import { Activity, CircleAlert, Cloud, Database, Gauge, List, Logs } from 'lucide-react';
import { formatClock, formatPercent } from '@telemetry';
import type { telemetryOverview, SourceRow } from '../lib/evidence';
import { href, paths } from '../lib/router';
import { Card, Kpi } from './ui';

type Overview = NonNullable<ReturnType<typeof telemetryOverview>>;
type Counts = NonNullable<Overview['measured']>['total'];

export function Reading({ row }: { row: SourceRow }) {
  if ('requests' in row) return <>{row.errors.toLocaleString()} of {row.requests.toLocaleString()} failed <span className="detail">p95 {row.p95} ms</span></>;
  if ('body' in row) return <><span className={`level ${row.severity}`}>{row.severity}</span> {row.body}</>;
  if ('signal' in row) return <>{row.signal || 'Record observed'}</>;
  return <>{row.name} <span className="detail">{row.value} {row.unit}</span></>;
}

function count(value: number, unavailable = false) {
  return value ? value.toLocaleString() : unavailable ? 'Unavailable' : 'No data';
}

function SourceRowCounts({ counts, mirror }: { counts: Counts; mirror?: Overview['mirror'] }) {
  const inventory = mirror?.inventory;
  const failed = inventory?.state === 'ready' ? inventory.failed : [];
  const logsUnavailable = failed.includes('AppTraces') || failed.includes('ContainerLogV2');
  const metricsUnavailable = !!mirror && (inventory?.state !== 'ready' || failed.some((name) => ['AppMetrics', 'AzureMetrics', 'InsightsMetrics'].includes(name)));
  return (
    <tr>
      <td data-label="Source">{mirror ? <><Cloud size={14} aria-hidden /> Azure Monitor mirror</> : <><Database size={14} aria-hidden /> OpenTelemetry</>}</td>
      <td data-label="Requests" className="num">{mirror?.unregistered.includes('AppRequests') ? 'Not registered'
        : mirror?.totals.requests && !counts.requests ? '0 counted' : count(counts.requests, failed.includes('AppRequests'))}</td>
      <td data-label="Failed" className="num">{counts.requests ? counts.errors.toLocaleString() : '-'}</td>
      <td data-label="Log records" className="num">{count(counts.logs, logsUnavailable)}</td>
      <td data-label="Metric records" className="num">{count(counts.metrics, metricsUnavailable)}</td>
      <td data-label="Latest (UTC)">{counts.latest ? <time dateTime={counts.latest}>{formatClock(counts.latest, false)}</time> : '-'}</td>
    </tr>
  );
}

export function SourceCoverage({ overview }: { overview: Overview }) {
  const { otel, mirror, measured } = overview;
  const inventory = mirror?.inventory;
  const totals = measured?.total;
  const excluded = measured && mirror ? mirror.totals.requests - measured.mirror.requests : 0;
  const partial = mirror && (inventory?.state !== 'ready' || inventory.failed.length > 0);
  return (
    <>
      {totals && (
        <div className="kpis">
          <Kpi icon={Activity} label="Requests" value={count(totals.requests)} hint="Matching trace and span IDs counted once" tone="brand" />
          <Kpi icon={CircleAlert} label="Failed requests" value={totals.requests ? totals.errors.toLocaleString() : 'No data'}
            hint={totals.requests ? `${formatPercent(totals.errors / totals.requests)} error rate` : 'No request observations'} />
          <Kpi icon={Logs} label="Log records" value={count(totals.logs)}
            hint={totals.logs ? `${totals.errorLogs.toLocaleString()} error or fatal, ${totals.unclassified.toLocaleString()} unclassified` : 'No normalized logs'} />
          <Kpi icon={Gauge} label="Metric records" value={count(totals.metrics, !!partial)}
            hint={partial ? 'Partial coverage' : 'Records, not a sum of metric values'} />
        </div>
      )}
      <Card title="Source coverage" className="source-panel" icon={Database}
        actions={mirror && <a href={href(paths.settings())}>Check mirroring in Settings</a>}
        subtitle={mirror ? 'Matching requests prefer OpenTelemetry. Logs and metrics count records from each input independently.'
          : 'OpenTelemetry only. The Azure Monitor mirror was not queried.'}>
        {measured ? (
          <div className="table-wrap">
            <table className="table table--cards" aria-label="Measurements by telemetry source">
              <thead><tr><th scope="col">Source</th><th scope="col" className="num">Requests</th><th scope="col" className="num">Failed</th>
                <th scope="col" className="num">Log records</th><th scope="col" className="num">Metric records</th><th scope="col">Latest (UTC)</th></tr></thead>
              <tbody>
                <SourceRowCounts counts={measured.otel} />
                <SourceRowCounts counts={measured.mirror} mirror={mirror} />
              </tbody>
            </table>
          </div>
        ) : mirror ? <p role="status">Combined totals unavailable. Refresh telemetry to load the full window.</p>
          : <p>{otel.totals.requests ? `${otel.totals.errors.toLocaleString()} of ${otel.totals.requests.toLocaleString()} server requests failed.` : 'No server requests observed.'}</p>}
        {excluded > 0 && <p className="small">{excluded.toLocaleString()} mirrored request observations excluded from the combined count.</p>}
        <p className="small">{totals?.requests ? `${totals.synthetic.toLocaleString()} of ${totals.requests.toLocaleString()} requests marked synthetic. ` : ''}
          Demo traffic is not production evidence. Missing data does not indicate service health.</p>
        {!!otel.missing.length && <p className="small">No samples: {otel.missing.join(', ')}.</p>}
        {mirror && inventory?.state !== 'ready' && <p role="status">Could not list mirror tables. Check Eventhouse read access and refresh.</p>}
        {inventory?.state === 'ready' && mirror && (
          <div className="stack-sm small">
            {!inventory.registered.length ? (
              <p>No mirror tables registered. Verify Log Analytics ingestion and rerun catalog sync. Metadata refresh alone does not register tables.</p>
            ) : <p>{inventory.registered.length} external tables registered.
              {!!mirror.unregistered.length && ` Not registered: ${mirror.unregistered.join(', ')}.`}</p>}
            {!!inventory.failed.length && <p role="status" className="field__error">Could not read: {inventory.failed.join(', ')}. Check OneLake access and table schemas.</p>}
            {!!mirror.missing.length && <p className="muted">No records in this window: {mirror.missing.join(', ')}.</p>}
          </div>
        )}
      </Card>
    </>
  );
}

export function SignalTimeline({ overview }: { overview: Overview }) {
  const [filter, setFilter] = useState('All signals');
  const rows = overview.timeline.filter(({ kind }) => filter === 'All signals' || kind === filter);
  return (
    <Card className="source-panel" title="Telemetry timeline" icon={List} flush
      subtitle="Newest first, up to two samples per table. Request rows summarize each service at its latest request time, before cross-source deduplication."
      actions={(
        <select aria-label="Filter telemetry timeline" className="select" value={filter} onChange={(event) => setFilter(event.target.value)}>
          {['All signals', 'Requests', 'Logs', 'Metrics', 'Other'].map((kind) => <option key={kind}>{kind}</option>)}
        </select>
      )}>
      {!rows.length ? <p className="table-meta" role="status">No matching samples in this window.</p> : (
        <div className="table-wrap" tabIndex={0} role="region" aria-label="Telemetry samples">
          <table className="table table--cards" aria-label="Telemetry timeline">
            <thead><tr><th scope="col">UTC</th><th scope="col">Source</th><th scope="col">Table</th><th scope="col">Service or resource</th><th scope="col">Signal</th></tr></thead>
            <tbody>
              {rows.map(({ origin, row }, index) => (
                <tr key={`${origin}-${row.source}-${row.t}-${index}`}>
                  <td data-label="UTC"><time dateTime={row.t}>{formatClock(row.t, false)}</time></td>
                  <td data-label="Source"><span className={`badge${origin === 'Azure Monitor' ? ' badge--info' : ''}`}>{origin}</span></td>
                  <td data-label="Table"><code>{row.source}</code></td>
                  <td data-label="Service or resource">{row.service || 'Not reported'}</td>
                  <td data-label="Signal"><span className="reading"><Reading row={row} /></span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
