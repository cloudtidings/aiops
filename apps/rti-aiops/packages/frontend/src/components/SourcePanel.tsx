import { Cloud, Database, type LucideIcon } from 'lucide-react';
import type { MirrorInventory } from '@telemetry';
import { formatClock, formatPercent } from '../../../../../telemetry/client/format.ts';
import { requestTotals, type sourcePanels, type SourceRow } from '../lib/evidence';
import { href, paths } from '../lib/router';
import { Card } from './ui';

export function Reading({ row }: { row: SourceRow }) {
  if ('requests' in row) return <>{row.errors} of {row.requests} failed <span className="detail">p95 {row.p95} ms</span></>;
  if ('body' in row) return <><span className={`level ${row.severity}`}>{row.severity}</span> {row.body}</>;
  if ('signal' in row) return <>{row.signal || 'Record observed'}</>;
  return <>{row.name} <span className="detail">{row.value} {row.unit}</span></>;
}

interface SourcePanelProps {
  title: string;
  icon: LucideIcon;
  rows: SourceRow[];
  totals?: ReturnType<typeof requestTotals>;
  missing?: string[];
  unregistered?: string[];
  inventory?: MirrorInventory;
}

export function WorkloadPanels({ panels }: { panels: NonNullable<ReturnType<typeof sourcePanels>> }) {
  return (
    <div className={panels.mirror ? 'grid grid--split' : 'grid'}>
      {panels.mirror && <SourcePanel title="Azure Monitor mirror" icon={Cloud} {...panels.mirror} />}
      <SourcePanel title="OpenTelemetry Eventhouse" icon={Database} {...panels.otel} />
    </div>
  );
}

export function SourcePanel({ title, icon, rows, totals, missing, unregistered, inventory }: SourcePanelProps) {
  const { requests, errors } = totals ?? requestTotals(rows.filter((row) => 'requests' in row));
  return (
    <Card className="source-panel" title={title} icon={icon} actions={<span className="muted">
      {inventory?.state === 'ready' && `${inventory.registered.length} tables · `}{rows.length} rows
    </span>} flush>
      {requests > 0 && (
        <dl className="stats">
          <div><dt>Requests</dt><dd>{requests.toLocaleString()}</dd></div>
          <div><dt>Failed</dt><dd>{errors.toLocaleString()}</dd></div>
          <div><dt>Error rate</dt><dd>{formatPercent(errors / requests, 1)}</dd></div>
        </dl>
      )}
      {inventory?.state === 'error' && (
        <p className="table-meta" role="status">Could not list mirror tables. Check Eventhouse read access and refresh.</p>
      )}
      {inventory?.state === 'ready' && (
        <>
          {!inventory.registered.length ? (
            <p className="table-meta">
              No mirror tables registered in this Eventhouse. <a href={href(paths.settings())}>Check mirroring in Settings</a> and verify that Log Analytics is receiving new records.
              Have the deployment operator rerun catalog sync to create missing shortcuts. Metadata refresh alone does not register tables.
            </p>
          ) : !!unregistered?.length && <p className="table-meta">Not registered: {unregistered.join(', ')}.</p>}
          {!!inventory.failed.length && <p className="table-meta" role="status">Could not read: {inventory.failed.join(', ')}. Check OneLake access and table schemas.</p>}
        </>
      )}
      {!!missing?.length && <p className="table-meta">{inventory ? 'No records in this window' : 'No samples'}: {missing.join(', ')}.</p>}
      {rows.length > 0 && (
        <div className="table-wrap" tabIndex={0} role="region" aria-label={`${title} sample data`}>
          <table className="table table--cards" aria-label={title}>
            <thead><tr><th scope="col">UTC</th><th scope="col">Table</th><th scope="col">Service</th><th scope="col">Signal</th></tr></thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={`${row.source}-${row.t}-${index}`}>
                  <td data-label="UTC"><time dateTime={row.t}>{formatClock(row.t, false)}</time></td>
                  <td data-label="Table"><code>{row.source}</code></td>
                  <td data-label="Service">{row.service}</td>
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
