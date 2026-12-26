import { useCallback, useMemo, useState } from 'react';
import { Activity, ChartColumn, CircleAlert, Clock, Download, Gauge, RefreshCw, Timer, Users } from 'lucide-react';
import { computeAnalytics, DAY, duration, type RosterClient } from '@oncall';
import { formatDuration, formatPercent, formatStamp } from '@telemetry';
import { BarList, DayBars } from '../components/charts';
import { PageAvailability } from '../components/oncall';
import { Button, Card, CodeBlock, Command, CommandBar, Disclosure, EmptyState, Kpi, Segmented, ViewHeader } from '../components/ui';
import { loadServerRequests, rangeDays, serverRequestsKql, summarizeRequests, type AnalyticsRange } from '../lib/analytics';
import { downloadCsv, utc } from '../lib/fabric';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';
import { useDirectory } from '../lib/useDirectory';

function ServerRequests({ range }: { range: AnalyticsRange }) {
  const data = useData();
  const load = useCallback((client: RosterClient) => loadServerRequests(client, range), [range]);
  const { records, initialized, error, loading, refresh } = useDirectory(data, load);
  const totals = summarizeRequests(records);
  return (
    <Card title="Server requests" icon={Activity}
      subtitle="OTELTraces server spans only. One trace can include requests to multiple services. Mirrored requests are not added."
      actions={<Button size="sm" disabled={loading} icon={<RefreshCw size={14} aria-hidden />} onClick={refresh}>Refresh requests</Button>}>
      {error ? <p role="alert" className="field__error">Request data unavailable. Check OTELTraces and database read access. {error}</p>
        : !initialized ? <p role="status">Loading server spans from Eventhouse...</p>
          : !totals ? (
            <EmptyState icon={Activity} title="No server spans in this range">
              Check workload instrumentation and ingestion in <a href={href(paths.telemetry())}>Telemetry overview</a>. No data does not indicate healthy traffic.
            </EmptyState>
          ) : (
            <>
              <div className="kpis">
                <Kpi icon={Activity} label="Server spans" value={totals.requests.toLocaleString()} tone="brand" />
                <Kpi icon={CircleAlert} label="Error spans" value={totals.errors.toLocaleString()} hint="STATUS_CODE_ERROR" />
                <Kpi icon={Gauge} label="Error rate" value={formatPercent(totals.errors / totals.requests)} />
                <Kpi icon={Timer} label="Mean latency" value={formatDuration(totals.meanMs)} />
              </div>
              <p className="small">Queried {formatStamp(totals.asOf, false)} UTC. Latest span: {utc(totals.latest)}.
                {' '}<strong>{totals.synthetic.toLocaleString()} of {totals.requests.toLocaleString()} spans marked synthetic.</strong> Demo traffic is not production evidence.</p>
              <div className="table-wrap">
                <table className="table table--cards">
                  <caption className="sr-only">Measured server spans by service</caption>
                  <thead><tr>
                    <th scope="col">Service</th>
                    <th scope="col" className="num">Spans</th>
                    <th scope="col" className="num">Synthetic</th>
                    <th scope="col" className="num">Errors</th>
                    <th scope="col" className="num">Error rate</th>
                    <th scope="col" className="num">Mean latency</th>
                    <th scope="col" className="num">P95 latency</th>
                    <th scope="col">Latest span (UTC)</th>
                  </tr></thead>
                  <tbody>
                    {records.map((row) => (
                      <tr key={row.service}>
                        <td data-label="Service">{row.service || 'Service name missing'}</td>
                        <td data-label="Spans" className="num">{row.requests.toLocaleString()}</td>
                        <td data-label="Synthetic" className="num">{row.synthetic.toLocaleString()}</td>
                        <td data-label="Errors" className="num">{row.errors.toLocaleString()}</td>
                        <td data-label="Error rate" className="num">{formatPercent(row.errors / row.requests)}</td>
                        <td data-label="Mean latency" className="num">{formatDuration(row.totalMs / row.requests)}</td>
                        <td data-label="P95 latency" className="num">{formatDuration(row.p95)}</td>
                        <td data-label="Latest span (UTC)">{formatStamp(row.t, false)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
      <Disclosure summary="How requests are measured">
        <p>Eventhouse estimates each service's 95th percentile from individual spans in the selected range.</p>
        <CodeBlock code={serverRequestsKql(range)} title="Server requests by service" />
      </Disclosure>
    </Card>
  );
}

export function Analytics() {
  const { model, lk, me, now, pagesReady } = useOnCall();
  const { pageDirectory } = useData();
  const [range, setRange] = useState<AnalyticsRange>('7d');
  const stats = useMemo(() => pagesReady ? computeAnalytics(model, now - rangeDays[range] * DAY, now) : null,
    [model, pagesReady, range, now]);
  const monitors = new Map(model.monitors.map((monitor) => [monitor.id, monitor]));
  const exportCsv = () => {
    if (!stats?.responders.length) return;
    downloadCsv('oncall-acknowledgments.csv', [
      ['UserId', 'Name', 'Acknowledgments'],
      ...stats.responders.map((item) => [item.userId, lk.users.get(item.userId)?.name ?? '', String(item.acknowledgments)]),
    ]);
  };

  return (
    <>
      <ViewHeader eyebrow="Eventhouse" title="Analytics">
        Measured OpenTelemetry traffic and recorded on-call activity. A failed request does not automatically create a page.
      </ViewHeader>
      <CommandBar
        label="Analytics commands"
        end={
          <Segmented
            label="Time range"
            value={range}
            onChange={setRange}
            options={[
              { value: '24h', label: 'Last 24 hours' },
              { value: '7d', label: 'Last 7 days' },
              { value: '30d', label: 'Last 30 days' },
            ]}
          />
        }
      >
        <Command icon={CircleAlert} label="Pages" href={href(paths.pages())} />
        <Command icon={RefreshCw} label="Refresh pages" disabled={pageDirectory.loading} onClick={pageDirectory.refresh} />
        <Command icon={Download} label="Export acknowledgments" disabled={!stats?.responders.length} onClick={exportCsv} />
      </CommandBar>

      <ServerRequests key={`${me.id}:${range}`} range={range} />

      <Card title="On-call activity" icon={CircleAlert} subtitle="Pages opened in the selected range, from OnCallPages and OnCallPageEvents. These records do not confirm notification delivery.">
        {!stats ? <PageAvailability /> : !stats.pages ? (
          <EmptyState icon={ChartColumn} title="No pages recorded in this range">
            <a href={href(paths.pages())}>Open Pages</a> to record a page. Activator notifications are separate from page history.
          </EmptyState>
        ) : (
          <div className="kpis">
            <Kpi icon={CircleAlert} label="Pages" value={stats.pages} hint={`${stats.high} high, ${stats.low} low`} tone="brand" />
            <Kpi icon={Timer} label="Median time to acknowledge" value={duration(stats.mttaMs)} hint={`${stats.acknowledged} acknowledged`} />
            <Kpi icon={Clock} label="Median time to resolve" value={duration(stats.mttrMs)} hint={`${stats.resolvedBy.user} resolved`} />
            <Kpi icon={Gauge} label="Acknowledged in 5 min" value={stats.ackWithin5Pct === null ? '-' : formatPercent(stats.ackWithin5Pct)} hint="Of acknowledged pages" />
          </div>
        )}
      </Card>
      {stats && stats.pages > 0 && (
        <>
          <div className="grid grid--main">
            <Card title="Pages per day" icon={ChartColumn} subtitle="Stacked by urgency">
              <DayBars days={stats.byDay} />
            </Card>
            <Card title="By team" icon={Users}>
              <BarList
                items={stats.byTeam.map((item) => ({
                  key: item.key,
                  label: lk.teams.get(item.key)?.name ?? item.key,
                  value: item.pages,
                  high: item.high,
                  href: href(paths.team(item.key)),
                  extra: `MTTA ${duration(item.mttaMs)}`,
                }))}
              />
            </Card>
          </div>
          <div className="grid grid--split">
            {stats.byService.length > 0 && <Card title="Pages by service">
              <BarList items={stats.byService.map((item) => ({ key: item.key, label: item.key, value: item.pages, high: item.high, extra: `MTTR ${duration(item.mttrMs)}` }))} />
            </Card>}
            {stats.byMonitor.length > 0 && <Card title="Pages by recorded rule">
              <BarList items={stats.byMonitor.map((item) => ({ key: String(item.monitorId), label: monitors.get(item.monitorId)?.name ?? `#${item.monitorId}`, value: item.pages, href: monitors.has(item.monitorId) ? href(paths.rule(item.monitorId)) : undefined }))} />
            </Card>}
          </div>
          <Card title="Acknowledgments by responder" icon={Users}>
            {stats.responders.length ? <BarList unit="acknowledgments" items={stats.responders.map((item) => ({
              key: item.userId, label: lk.users.get(item.userId)?.name ?? item.userId, value: item.acknowledgments,
            }))} /> : <p>No acknowledgments recorded for these pages.</p>}
          </Card>
        </>
      )}
    </>
  );
}
