import { useState } from 'react';
import {
  BellOff, CircleCheck, CodeXml, ListOrdered, MessageSquareText, RefreshCw, Siren, UserCheck, UserPlus,
} from 'lucide-react';
import { duration, pagesQuery, type Page } from '@oncall';
import { CommentDialog, IncidentDialog, ReassignDialog, SnoozeDialog } from '../components/dialogs';
import { KeyValue, PageAvailability, Timeline } from '../components/oncall';
import { PageSreProvider, SreCommand, SreInvestigationCard } from '../components/sre';
import {
  Card, CodeBlock, Command, CommandBar, CommandDivider, Crumbs, Disclosure, EmptyState,
  StatusBadge, TimeAgo, UrgencyBadge, ViewHeader,
} from '../components/ui';
import { utc } from '../lib/fabric';
import { pageEvidence } from '../lib/evidence';
import { useData, useOnCall, usePageWrite } from '../lib/oncall';
import { href, paths } from '../lib/router';
import { useToast } from '../lib/toast';

type DialogKind = 'reassign' | 'snooze' | 'incident' | 'comment' | null;

function TelemetryEvidence({ page }: { page: Page }) {
  const { bundle, error } = useData();
  if (!bundle) return null;
  const evidence = pageEvidence(bundle, page);
  return (
    <Card title="Workload evidence" subtitle={`${bundle.requestInputs?.AppRequests ? 'Azure Monitor mirror and OpenTelemetry' : 'OpenTelemetry'} · ${bundle.windowMinutes}-minute window ending ${utc(Date.parse(bundle.generatedAt))}`}>
      {error && <p role="alert">Showing the last available telemetry. {error}</p>}
      <p className="muted small">Samples from five minutes before page creation through resolution or the end of the loaded window. {page.service ? `Filtered to ${page.service} and related trace logs.` : 'No service specified; samples cover all services.'} Time overlap does not establish a cause.</p>
      <Disclosure summary={`Traces (${evidence.traces.length}, at most 5)`}>
        {evidence.traces.length ? <ul className="stack">{evidence.traces.map((trace) => (
          <li key={trace.traceId}><strong>{trace.rootService}: {trace.rootName}</strong> · {trace.source ?? 'OTELTraces'} · {trace.durationMs.toFixed(1)} ms · {trace.status}<br /><code>{trace.traceId}</code></li>
        ))}</ul> : <p className="muted">No matching traces in the loaded sample.</p>}
      </Disclosure>
      <Disclosure summary={`Logs (${evidence.logs.length}, at most 10)`}>
        {evidence.logs.length ? <ul className="stack">{evidence.logs.map((log) => (
          <li key={log.id}><strong>{log.severity} · {log.service}</strong> · {log.source ?? 'OTELLogs'} · {log.ts}<p>{log.body}</p><code>{log.traceId || 'No trace ID'}</code></li>
        ))}</ul> : <p className="muted">No matching logs in the loaded sample.</p>}
      </Disclosure>
      <Disclosure summary={`Metric series (${evidence.metrics.length})`}>
        {evidence.metrics.length ? <ul className="stack">{evidence.metrics.map((metric) => (
          <li key={metric.name}><strong>{metric.name}</strong> · {metric.point.value} {metric.unit}<br />
            <span className="muted small">Latest sampled point: {metric.point.t} · {metric.point.service} · {metric.type}, {metric.aggregation} buckets. Not a complete counter or histogram model.</span>
          </li>
        ))}</ul> : <p className="muted">No matching metric points in the loaded sample.</p>}
      </Disclosure>
    </Card>
  );
}

export function PageDetail({ id }: { id: number }) {
  const { model, lk, now, me, pagesReady } = useOnCall();
  const { pageDirectory } = useData();
  const { submit, busy, canWrite, checking, error } = usePageWrite('OnCallPageEvents');
  const readOnly = busy || !canWrite;
  const notify = useToast();
  const [dialog, setDialog] = useState<DialogKind>(null);
  if (!pagesReady) return <PageAvailability />;
  const page = model.pages.find((item) => item.id === id);
  if (!page) {
    return (
      <EmptyState icon={Siren} title={`Page #${id} was not found in the last 30 days`}>
        <a href={href(paths.pages())}>Back to pages</a>
      </EmptyState>
    );
  }

  const team = lk.teams.get(page.teamId);
  const rule = model.monitors.find((item) => item.id === page.monitorId);
  const person = (userId: string) => lk.users.get(userId)?.name ?? userId;
  const act = async (kind: 'acknowledged' | 'resolved') => {
    if (await submit({ kind, page }) !== undefined) notify(`Page #${id} ${kind}`, 'Eventhouse confirmed the action.');
  };
  const open = page.status !== 'resolved';
  const end = page.resolvedAt ?? Math.max(now, page.triggeredAt);
  const openKql = () => {
    const details = document.getElementById('page-kql');
    if (details instanceof HTMLDetailsElement) {
      details.open = true;
      details.scrollIntoView({ behavior: 'smooth', block: 'center' });
      details.querySelector('summary')?.focus();
    }
  };

  return (
    <PageSreProvider page={page}>
      <Crumbs items={[{ label: 'Pages', to: paths.pages() }, { label: `#${page.id}` }]} />
      <ViewHeader eyebrow={`Page #${page.id}`} title={page.title}>
        <StatusBadge status={page.status} />
        <UrgencyBadge urgency={page.urgency} />
        <a href={href(paths.team(page.teamId))} className="team-chip">
          <span className="team-chip__dot" style={{ background: team?.color }} aria-hidden />
          {team?.name ?? page.teamId}
        </a>
        <span className="muted">
          Triggered <TimeAgo at={page.triggeredAt} now={now} /> · {duration(end - page.triggeredAt)}
          {open ? ' open' : ' to resolve'}
        </span>
        {page.incidentId && <span className="badge badge--outline">Incident {page.incidentId}</span>}
        {page.snoozedUntil && page.snoozedUntil > now && <span className="badge badge--outline">Snoozed until {utc(page.snoozedUntil)}</span>}
      </ViewHeader>

      <CommandBar label="Page commands" end={<Command icon={CodeXml} label="Show KQL" onClick={openKql} />}>
        <Command icon={UserCheck} label="Acknowledge" primary={page.status === 'triggered'} onClick={() => void act('acknowledged')} disabled={readOnly || page.status !== 'triggered'} title={`Acknowledge as ${me.name}`} />
        <Command icon={CircleCheck} label="Resolve" primary={page.status === 'acknowledged'} onClick={() => void act('resolved')} disabled={readOnly || !open} />
        <CommandDivider />
        <Command icon={UserPlus} label="Reassign" onClick={() => setDialog('reassign')} disabled={readOnly || !open} />
        <Command icon={BellOff} label="Snooze" onClick={() => setDialog('snooze')} disabled={readOnly || page.status !== 'triggered'} />
        <Command icon={Siren} label="Record incident ID" onClick={() => setDialog('incident')} disabled={readOnly || Boolean(page.incidentId)} />
        <Command icon={MessageSquareText} label="Comment" disabled={readOnly} onClick={() => setDialog('comment')} />
        <Command icon={RefreshCw} label="Refresh" disabled={busy || pageDirectory.loading} onClick={pageDirectory.refresh} />
        <CommandDivider />
        <SreCommand />
      </CommandBar>
      {checking && <p role="status">Checking Eventhouse write access...</p>}
      {busy && <p role="status">Saving to Eventhouse...</p>}
      {error && <p role="alert" className="field__error">{error}</p>}
      <p className="muted small">Page actions update shared records only. They do not notify responders, control an escalation flow or change Activator alerts.</p>

      <div className="grid grid--main">
        <div className="stack">
          <Card title="Timeline" icon={ListOrdered} subtitle="OnCallPages creation and OnCallPageEvents history" flush>
            <Timeline page={page} />
          </Card>
          <Disclosure summary="Timeline as KQL" id="page-kql">
            <CodeBlock code={`${pagesQuery(id)}\n| where isempty(SchemaTable)\n| order by Revision asc`} title="Eventhouse · page history" />
          </Disclosure>
          <SreInvestigationCard />
          <TelemetryEvidence page={page} />
        </div>
        <Card title="Details">
          <KeyValue items={[
            ['Source', page.monitorId === null ? 'Manual page' : rule ? <a href={href(paths.rule(rule.id))}>{rule.name}</a> : `Rule #${page.monitorId}`],
            ['Team', team?.name ?? page.teamId],
            ['Service', page.service ?? 'Not specified'],
            ['Assigned to', page.responderIds.map(person).join(', ') || 'Team'],
            ['Triggered', utc(page.triggeredAt)],
            ['Acknowledged', page.acknowledgedAt && page.acknowledgedBy ? `${utc(page.acknowledgedAt)} by ${person(page.acknowledgedBy)}` : 'No current acknowledgment'],
            ['Resolved', page.resolvedAt && page.resolvedBy ? `${utc(page.resolvedAt)} by ${person(page.resolvedBy)}` : 'Not yet'],
          ]} />
        </Card>
      </div>
      {dialog === 'reassign' && <ReassignDialog page={page} onClose={() => setDialog(null)} />}
      {dialog === 'snooze' && <SnoozeDialog page={page} onClose={() => setDialog(null)} />}
      {dialog === 'incident' && <IncidentDialog page={page} onClose={() => setDialog(null)} />}
      {dialog === 'comment' && <CommentDialog page={page} onClose={() => setDialog(null)} />}
    </PageSreProvider>
  );
}
