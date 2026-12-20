import { useState, type ReactNode } from 'react';
import {
  Bot,
  CircleAlert,
  CircleCheck,
  ExternalLink,
  FlaskConical,
  Plug,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Timer,
  Workflow,
  type LucideIcon,
} from 'lucide-react';
import { Card, CodeBlock, Command, CommandBar, Disclosure, Kpi, LinkButton, ViewHeader } from '../components/ui';

// Design mockup for docs/sre-agent.md. Every value is fictional and nothing is fetched or sent.

type Tone = 'success' | 'warning' | 'info' | 'neutral';
type InvestigationStatus = 'investigating' | 'awaiting' | 'mitigated';

interface Step {
  at: string;
  title: string;
  detail: string;
  tool: string;
  tone?: 'success' | 'warning' | 'danger';
}

interface Investigation {
  id: string;
  title: string;
  source: string;
  trigger: string;
  runMode: string;
  status: InvestigationStatus;
  started: string;
  hypothesis: string;
  confidence: string;
  evidence: string[];
  steps: Step[];
  query: { title: string; code: string };
  plan?: { title: string; rows: [string, string][] };
}

const STATUS: Record<InvestigationStatus, { label: string; tone: Tone; icon: LucideIcon }> = {
  investigating: { label: 'Investigating', tone: 'info', icon: Sparkles },
  awaiting: { label: 'Awaiting approval', tone: 'warning', icon: CircleAlert },
  mitigated: { label: 'Mitigated', tone: 'success', icon: CircleCheck },
};

const ERROR_HOTSPOTS_KQL = `OTELTraces
| where StartTime > ago(15m) and SpanStatus == "STATUS_CODE_ERROR"
| summarize Errors=count(), Sample=take_any(SpanStatusMessage) by Service=tostring(ResourceAttributes["service.name"]), SpanName
| top 10 by Errors`;

const FRESHNESS_KQL = `union
    (OTELLogs | where Timestamp > ago(15m) | summarize Rows=count(), Latest=max(Timestamp) | extend Signal="logs"),
    (OTELTraces | where StartTime > ago(15m) | summarize Rows=count(), Latest=max(StartTime) | extend Signal="traces"),
    (OTELMetrics | where Timestamp > ago(15m) | summarize Rows=count(), Latest=max(Timestamp) | extend Signal="metrics")
| project Signal, Rows, Latest`;

const INVESTIGATIONS: Investigation[] = [
  {
    id: 'inv-payment',
    title: 'payment error rate above 5%',
    source: 'RTI On-Call page #1042 · Activator rule',
    trigger: 'HTTP trigger',
    runMode: 'Review',
    status: 'awaiting',
    started: '12 min ago',
    hypothesis: 'payment pods restart after a lower memory limit; failed postgres spans follow the restarts rather than cause them.',
    confidence: 'Medium',
    evidence: [
      '61 of 412 gateway root requests failed in 15 minutes (14.8%).',
      '88% of failed spans are demo.payment or demo.postgres.query.',
      'Three payment container restarts with reason OOMKilled.',
      'Example trace IDs are shown here in the live version.',
    ],
    steps: [
      { at: '10:02', title: 'Page handed off', detail: 'The Functions backend sent page #1042 context to the agent HTTP trigger.', tool: 'HTTP trigger' },
      { at: '10:02', title: 'Telemetry is fresh', detail: 'Logs, traces and metrics arrived within the last two minutes.', tool: 'eventhouse-otel · OtelFreshness', tone: 'success' },
      { at: '10:03', title: 'Request overview', detail: 'Gateway errors 14.8%, P95 1,240 ms in the last 15 minutes.', tool: 'eventhouse-otel · RequestsOverview', tone: 'danger' },
      { at: '10:04', title: 'Error hotspots', detail: 'Failures concentrate in payment and its postgres query span.', tool: 'eventhouse-otel · ErrorHotspots', tone: 'danger' },
      { at: '10:05', title: 'Platform check', detail: 'payment restarted three times; the other otel-demo services are stable.', tool: 'Built-in · AKS diagnostics' },
      { at: '10:06', title: 'Recent change found', detail: 'A Helm values change lowered the payment memory limit.', tool: 'Code access · GitHub' },
      { at: '10:07', title: 'Approval requested', detail: 'A rollback plan was sent to the approver. No change has been made.', tool: 'Approval', tone: 'warning' },
    ],
    query: { title: 'ErrorHotspots', code: ERROR_HOTSPOTS_KQL },
    plan: {
      title: 'Restore the previous payment memory limit',
      rows: [
        ['Resource', 'deployment/payment in namespace otel-demo'],
        ['Current state', 'Memory limit 64Mi'],
        ['Target state', 'Memory limit 128Mi'],
        ['Impact', 'Rolling restart of payment pods'],
        ['Rollback', 'Reapply the current Helm values'],
        ['Plan ID', 'plan-7f3c · expires in 30 min'],
      ],
    },
  },
  {
    id: 'inv-freshness',
    title: 'Traces stale for environment aks',
    source: 'Scheduled task · every 15 min',
    trigger: 'Scheduled task',
    runMode: 'Review',
    status: 'investigating',
    started: '3 min ago',
    hypothesis: 'Not yet formed. Logs and metrics are current; traces stopped 18 minutes ago.',
    confidence: 'Pending',
    evidence: ['Latest trace 18 minutes old; latest log and metric under 1 minute old.', 'Collector diagnostics in Log Analytics are being checked.'],
    steps: [
      { at: '10:15', title: 'Freshness check ran', detail: 'Traces exceeded the 10-minute freshness objective.', tool: 'eventhouse-otel · OtelFreshness', tone: 'warning' },
      { at: '10:16', title: 'Collector diagnostics', detail: 'Reading in-cluster collector exporter logs for the same window.', tool: 'Built-in · AKS diagnostics' },
    ],
    query: { title: 'OtelFreshness', code: FRESHNESS_KQL },
  },
  {
    id: 'inv-collector',
    title: 'Collector replica restarted',
    source: 'Azure Monitor alert · Sev3',
    trigger: 'Incident platform',
    runMode: 'Review',
    status: 'mitigated',
    started: 'Yesterday',
    hypothesis: 'A platform maintenance restart. Records queued in memory during the restart may have been lost.',
    confidence: 'High',
    evidence: ['One Container Apps revision restart in platform logs.', 'Ingestion resumed within two minutes.'],
    steps: [
      { at: '22:41', title: 'Alert received', detail: 'Azure Monitor alert for a collector replica restart.', tool: 'Incident platform · Azure Monitor' },
      { at: '22:42', title: 'Platform logs read', detail: 'Restart reason recorded as platform maintenance.', tool: 'Built-in · Log Analytics' },
      { at: '22:44', title: 'Ingestion resumed', detail: 'All three signals are current again.', tool: 'eventhouse-otel · OtelFreshness', tone: 'success' },
      { at: '22:45', title: 'Summary posted', detail: 'Closed by the on-call operator with the agent summary.', tool: 'Teams', tone: 'success' },
    ],
    query: { title: 'OtelFreshness', code: FRESHNESS_KQL },
  },
];

const CONNECTORS: { name: string; kind: string; detail: string; state: string; tone: Tone }[] = [
  { name: 'Built-in tools', kind: 'Azure Monitor · Log Analytics · Resource Graph · AKS', detail: 'Reader on the demo resource group', state: 'Built in', tone: 'success' },
  { name: 'eventhouse-otel', kind: 'Azure Data Explorer · Azure MCP Kusto', detail: 'Database Viewer with the agent identity', state: 'Verify', tone: 'warning' },
  { name: 'FabricSRE', kind: 'Fabric Core MCP', detail: 'Workspace and item read tools only', state: 'Proposed', tone: 'info' },
  { name: 'grafana', kind: 'MCP · Streamable HTTP', detail: 'Fallback through the Grafana Viewer data source', state: 'Fallback', tone: 'neutral' },
  { name: 'Code access', kind: 'GitHub', detail: 'This repository, read-only', state: 'Proposed', tone: 'info' },
  { name: 'Teams', kind: 'Notification', detail: 'Summaries to the on-call channel', state: 'Proposed', tone: 'info' },
];

const LEVELS: { level: string; adds: string; repo: string }[] = [
  { level: 'Discovery', adds: 'Agent over the demo resource group with Eventhouse and Fabric Core read connectors; on-demand questions.', repo: 'No change' },
  { level: 'Basic', adds: 'Versioned agent YAML, recipes as Kusto tools, Azure Monitor response plans, freshness task, Teams.', repo: 'Configuration, grants, alert rules' },
  { level: 'Advanced', adds: 'Page hand-off through the HTTP trigger, investigation status in Eventhouse, this page live.', repo: 'Functions endpoint, table, page' },
];

const GUARDRAILS: [string, string][] = [
  ['Read-only by default', 'Review run mode. The agent identity has Reader and database Viewer only.'],
  ['Exact-plan approval', 'A change needs one approved plan with resource, states, impact, rollback, ID and expiry.'],
  ['Separate identities', 'The collector ingestor identity is never reused. Changes use a separate, narrow identity.'],
  ['Bounded queries', 'Every KQL call has a time filter and row limit. No management commands.'],
  ['Synthetic data', 'Findings state that the telemetry is synthetic, never production evidence.'],
];

function Badge({ tone, icon: Icon, children }: { tone: Tone; icon?: LucideIcon; children: ReactNode }) {
  return (
    <span className={`badge badge--${tone}`}>
      {Icon && <Icon size={12} aria-hidden />}
      {children}
    </span>
  );
}

function InvestigationBadge({ status }: { status: InvestigationStatus }) {
  const { label, tone, icon } = STATUS[status];
  return (
    <Badge tone={tone} icon={icon}>
      {label}
    </Badge>
  );
}

function InvestigationTable({ selectedId, onSelect }: { selectedId: string; onSelect: (id: string) => void }) {
  return (
    <div className="table-wrap">
      <table className="table table--cards">
        <caption className="sr-only">Illustrative SRE Agent investigations</caption>
        <thead>
          <tr>
            <th scope="col">Status</th>
            <th scope="col">Investigation</th>
            <th scope="col">Trigger</th>
            <th scope="col">Run mode</th>
            <th scope="col" className="num">
              Started
            </th>
          </tr>
        </thead>
        <tbody>
          {INVESTIGATIONS.map((item) => {
            const active = item.id === selectedId;
            return (
              <tr key={item.id} className={`row-link${active ? ' row--selected' : ''}`} onClick={() => onSelect(item.id)}>
                <td data-label="Status">
                  <InvestigationBadge status={item.status} />
                </td>
                <td data-label="Investigation" className="cell-page">
                  <button
                    type="button"
                    className="sre-select"
                    aria-pressed={active}
                    onClick={(event) => {
                      event.stopPropagation();
                      onSelect(item.id);
                    }}
                  >
                    {item.title}
                  </button>
                  <span className="cell-sub">{item.source}</span>
                </td>
                <td data-label="Trigger">{item.trigger}</td>
                <td data-label="Run mode">{item.runMode}</td>
                <td data-label="Started" className="num">
                  {item.started}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function ConnectorList() {
  return (
    <dl className="kv">
      {CONNECTORS.map((connector) => (
        <div key={connector.name} className="kv__row">
          <dt>{connector.name}</dt>
          <dd className="stack-sm">
            <span>
              <Badge tone={connector.tone}>{connector.state}</Badge>
            </span>
            <span>{connector.kind}</span>
            <span className="muted small">{connector.detail}</span>
          </dd>
        </div>
      ))}
    </dl>
  );
}

function ApprovalRequest({ plan }: { plan: NonNullable<Investigation['plan']> }) {
  return (
    <div className="callout" role="group" aria-label="Approval request">
      <Badge tone="warning" icon={ShieldCheck}>
        Approval required
      </Badge>
      <div className="stack-sm">
        <strong>{plan.title}</strong>
        <dl className="kv">
          {plan.rows.map(([label, value]) => (
            <div key={label} className="kv__row">
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
        <p className="muted small">
          Approval happens in Azure SRE Agent, not in this app. An ambiguous or expired approval is not consent; the
          agent revalidates state, acts once and verifies the result.
        </p>
        <div>
          <LinkButton href="https://sre.azure.com" target="_blank" rel="noreferrer" size="sm" icon={<ExternalLink size={14} aria-hidden />}>
            Review in SRE Agent
          </LinkButton>
        </div>
      </div>
    </div>
  );
}

function InvestigationDetail({ investigation }: { investigation: Investigation }) {
  return (
    <Card
      title={investigation.title}
      icon={Sparkles}
      subtitle={`${investigation.source} · ${investigation.runMode} run mode`}
      actions={<InvestigationBadge status={investigation.status} />}
    >
      <div className="grid grid--split">
        <div className="stack">
          <h3>Agent steps</h3>
          <ol className="timeline">
            {investigation.steps.map((step) => (
              <li key={`${step.at}-${step.title}`} className={`timeline__item${step.tone ? ` timeline__item--${step.tone}` : ''}`}>
                <div className="timeline__time">
                  {step.at}
                  <span>UTC</span>
                </div>
                <div className="timeline__dot" aria-hidden />
                <div className="timeline__body">
                  <div className="timeline__head">
                    <span className="timeline__title">{step.title}</span>
                  </div>
                  <p className="timeline__detail">{step.detail}</p>
                  <div className="timeline__cap">
                    <span className="chip">{step.tool}</span>
                  </div>
                </div>
              </li>
            ))}
          </ol>
        </div>
        <div className="stack">
          <h3>Finding</h3>
          <dl className="kv">
            <div className="kv__row">
              <dt>Hypothesis</dt>
              <dd>{investigation.hypothesis}</dd>
            </div>
            <div className="kv__row">
              <dt>Confidence</dt>
              <dd>{investigation.confidence}</dd>
            </div>
            <div className="kv__row">
              <dt>Evidence</dt>
              <dd>
                <ul className="stack-sm">
                  {investigation.evidence.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              </dd>
            </div>
          </dl>
          {investigation.plan ? <ApprovalRequest plan={investigation.plan} /> : <p className="muted small">No change proposed.</p>}
          <Disclosure summary={`Query used · ${investigation.query.title}`}>
            <CodeBlock code={investigation.query.code} title={`Kusto tool · ${investigation.query.title}`} note="From the otel-eventhouse-investigation skill. Read-only and time-bounded." />
          </Disclosure>
        </div>
      </div>
    </Card>
  );
}

export function SreAgent() {
  const [selectedId, setSelectedId] = useState(INVESTIGATIONS[0].id);
  const selected = INVESTIGATIONS.find((item) => item.id === selectedId) ?? INVESTIGATIONS[0];
  const open = INVESTIGATIONS.filter((item) => item.status !== 'mitigated').length;
  const awaiting = INVESTIGATIONS.filter((item) => item.status === 'awaiting').length;

  return (
    <>
      <ViewHeader eyebrow="Azure SRE Agent · design mockup" title="SRE Agent investigations">
        How an on-call page would hand off to Azure SRE Agent and return evidence from the Eventhouse.
      </ViewHeader>
      <div className="callout" role="note">
        <Badge tone="warning" icon={FlaskConical}>
          Mockup
        </Badge>
        <div>
          Static design preview for the proposed integration in <code className="inline-code">docs/sre-agent.md</code>.
          This page is not connected to Azure SRE Agent and sends no requests. Every investigation, time and value
          below is fictional.
        </div>
      </div>
      <CommandBar label="SRE Agent commands" end={<Command icon={RefreshCw} label="Refresh" disabled title="Mockup: no data source" />}>
        <Command icon={Bot} label="Investigate a page" primary disabled title="Mockup: requires the HTTP trigger hand-off" />
        <Command icon={ExternalLink} label="Open sre.azure.com" href="https://sre.azure.com" external />
      </CommandBar>

      <div className="kpis">
        <Kpi icon={Sparkles} label="Open investigations" value={open} hint="Illustrative" tone="brand" />
        <Kpi icon={CircleAlert} label="Awaiting approval" value={awaiting} hint="Changes never run automatically" tone={awaiting ? 'warning' : undefined} />
        <Kpi icon={Timer} label="Time to first finding" value="4m" hint="Illustrative median, 7 days" />
        <Kpi icon={CircleCheck} label="Agent-assisted resolutions" value="5 of 7" hint="Illustrative, 7 days" />
      </div>

      <div className="grid grid--main">
        <Card title="Investigations" icon={Bot} subtitle="Started by pages, Azure Monitor alerts and scheduled checks" flush>
          <InvestigationTable selectedId={selected.id} onSelect={setSelectedId} />
        </Card>
        <Card title="Connectors" icon={Plug} subtitle="Planned agent tools and their state">
          <ConnectorList />
        </Card>
      </div>

      <InvestigationDetail investigation={selected} />

      <div className="grid grid--split">
        <Card title="Rollout levels" icon={Workflow} subtitle="Adapted from the Agent-SRE_Fabric progression" flush>
          <div className="table-wrap">
            <table className="table table--cards">
              <caption className="sr-only">Rollout levels</caption>
              <thead>
                <tr>
                  <th scope="col">Level</th>
                  <th scope="col">Adds</th>
                  <th scope="col">In this repository</th>
                </tr>
              </thead>
              <tbody>
                {LEVELS.map((row) => (
                  <tr key={row.level}>
                    <td data-label="Level" className="cell-area">
                      {row.level}
                    </td>
                    <td data-label="Adds" className="wrap">
                      {row.adds}
                    </td>
                    <td data-label="In this repository">{row.repo}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
        <Card title="Guardrails" icon={ShieldCheck} subtitle="Applied at every level">
          <dl className="kv">
            {GUARDRAILS.map(([label, detail]) => (
              <div key={label} className="kv__row">
                <dt>{label}</dt>
                <dd>{detail}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </div>
    </>
  );
}
