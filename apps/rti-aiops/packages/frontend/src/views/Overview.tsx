import { useMemo, useState } from 'react';
import { Bell, CalendarClock, CircleAlert, Clock, Plus, RefreshCw, Timer, UserCheck, Users } from 'lucide-react';
import { clock, computeAnalytics, DAY, duration, shiftAround } from '@oncall';
import { WorkloadPanels } from '../components/SourcePanel';
import { NewPageDialog } from '../components/dialogs';
import { PageTable } from '../components/oncall';
import { Card, Command, CommandBar, Kpi, Person, ViewHeader } from '../components/ui';
import { sourcePanels } from '../lib/evidence';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';

function WhoIsOnCall() {
  const { model, lk, now } = useOnCall();
  const { scheduleDirectory, teamDirectory } = useData();
  if (scheduleDirectory.error || teamDirectory.error) return <p role="status">Schedule coverage unavailable. Check the configuration errors above.</p>;
  if (scheduleDirectory.loading && !scheduleDirectory.initialized) return <p role="status">Loading schedules...</p>;
  if (!model.schedules.length) return <p>No schedules saved. <a href={href(paths.scheduleSetup())}>Configure a rotation</a> to see coverage.</p>;
  return (
    <ul className="oncall-now">
      {model.teams.map((team) => (
        <li key={team.id} className="oncall-now__team">
          <a className="oncall-now__name" href={href(paths.team(team.id))}>
            <span className="team-chip__dot" style={{ background: team.color }} aria-hidden />
            {team.name}
          </a>
          <ul className="oncall-now__rows">
            {!team.scheduleIds.length && <li>No schedule configured</li>}
            {team.scheduleIds.map((scheduleId) => {
              const schedule = lk.schedules.get(scheduleId);
              if (!schedule) return null;
              const { current, next } = shiftAround(schedule, now);
              return (
                <li key={scheduleId}>
                  <Person
                    user={current ? lk.users.get(current.userId) : undefined}
                    size={28}
                    sub={
                      <>
                        <a href={href(paths.schedule(schedule.id))}>{schedule.name}</a>
                        {current ? ` · until ${clock(current.end)} UTC` : ' · nobody on call'}
                      </>
                    }
                  />
                  {next && (
                    <span className="oncall-now__next" title={`Next shift starts ${clock(next.start)} UTC`}>
                      Next {lk.users.get(next.userId)?.name.split(' ')[0]} at {clock(next.start)}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </li>
      ))}
    </ul>
  );
}

export function Overview() {
  const { model, now, pagesReady } = useOnCall();
  const { refresh, bundle, error, pageDirectory, teamDirectory, scheduleDirectory } = useData();
  const panels = useMemo(() => bundle && sourcePanels(bundle), [bundle]);
  const [creating, setCreating] = useState(false);
  const stats = useMemo(() => computeAnalytics(model, now - 7 * DAY, now), [model, now]);
  const open = model.pages.filter((page) => page.status !== 'resolved');
  const triggered = open.filter((page) => page.status === 'triggered');
  const high = open.filter((page) => page.urgency === 'high');
  const mine = high.filter((page) => page.responderIds.includes(model.currentUserId));

  return (
    <>
      <ViewHeader eyebrow="Real-Time Intelligence" title="On-Call overview">
        Shared pages opened in the last 30 days, saved schedules and measured Eventhouse telemetry.
      </ViewHeader>
      <CommandBar label="Overview commands" end={<Command icon={RefreshCw} label="Refresh" onClick={() => { refresh(); pageDirectory.refresh(); teamDirectory.refresh(); scheduleDirectory.refresh(); }} />}>
        <Command icon={Plus} label="New page" primary disabled={!pagesReady || !model.teams.length || !!teamDirectory.error} onClick={() => setCreating(true)} />
        {!model.teams.length && <Command icon={Users} label="Set up teams" href={href(paths.teamSetup())} />}
        <Command icon={Bell} label="All pages" href={href(paths.pages())} />
        <Command icon={CalendarClock} label="Schedules" href={href(paths.schedules())} />
      </CommandBar>

      {pagesReady && <div className="kpis">
        <Kpi icon={CircleAlert} label="Open pages" value={open.length} hint={`${triggered.length} triggered, ${open.length - triggered.length} acknowledged`} tone={triggered.length ? 'danger' : undefined} />
        <Kpi icon={Bell} label="High urgency open" value={high.length} hint={`${mine.length} assigned to you`} tone={high.length ? 'warning' : undefined} />
        <Kpi icon={Timer} label="MTTA, 7 days" value={duration(stats.mttaMs)} hint={`Median across ${stats.acknowledged} acknowledged`} />
        <Kpi icon={Clock} label="MTTR, 7 days" value={duration(stats.mttrMs)} hint={`${stats.pages} pages, ${stats.high} high urgency`} />
      </div>}

      {bundle && <Card title="Workload inputs" subtitle={`Eventhouse · ${bundle.windowMinutes}-minute detail window · ${bundle.generatedAt}`}>
        {error && <p role="status">Refresh failed. Showing the last available data.</p>}
        <p>Loaded {bundle.totals.spans.toLocaleString()} spans, {bundle.totals.logs.toLocaleString()} {panels?.mirror ? 'normalized logs' : 'logs'} and {bundle.totals.metricPoints.toLocaleString()} metric points.</p>
        {panels && <p className="muted small">
          {panels.mirror ? 'Each panel counts its own requests. Monitor history counts matches once, preferring OpenTelemetry.' : 'OpenTelemetry only. The Azure Monitor mirror was not queried.'}
          {' '}Request totals cover the full window. Tables show up to two samples per input and group requests by service at the latest request time.
        </p>}
        {panels?.mirror && <p className="muted small">
          Refresh checks all registered mirror tables in Eventhouse. It does not sync the Azure Monitor catalog. Additional table samples do not affect monitor totals.
        </p>}
        <p className="muted small">Monitors use request history. Logs and metrics provide supporting evidence. Empty inputs and query failures are not healthy signals.</p>
        <p className="muted small">The demo workload produces synthetic telemetry. <a href={href(paths.analytics())}>Analytics</a> separates measured server spans from recorded page actions.</p>
      </Card>}

      {panels && <WorkloadPanels panels={panels} />}

      <Card title="Open pages" icon={CircleAlert} subtitle="Triggered and acknowledged pages from the last 30 days" actions={<a href={href(paths.pages())}>View all pages</a>} flush>
        <PageTable pages={open} caption="Open pages" empty="No open pages in the last 30 days" />
      </Card>

      <Card title="Who is scheduled now" icon={UserCheck} subtitle={`Calculated from OnCallSchedules at ${clock(now)} UTC, not a notification or check-in`}>
        <WhoIsOnCall />
      </Card>
      {creating && <NewPageDialog onClose={() => setCreating(false)} />}
    </>
  );
}
