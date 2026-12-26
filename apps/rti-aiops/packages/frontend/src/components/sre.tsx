import { createContext, useContext, useState, type ReactNode } from 'react';
import { Bot, CircleAlert, CircleCheck, ExternalLink, Link2, RefreshCw, ShieldCheck, Workflow } from 'lucide-react';
import { validateThreadId, safeThreadLink, type AgentLink, type InvestigationRecord } from '../../../functions/src/sre-contract.ts';
import { KeyValue } from './oncall';
import { Button, Card, Command, Dialog, EmptyState, Field } from './ui';
import { useOnCall } from '../lib/oncall';
import type { Page } from '@oncall';
import type { Gate } from '../lib/sreGate';
import { usePageInvestigation, type PageInvestigation } from '../lib/pageInvestigation';
import { detailText, STATUS_LABEL, type Notice, type Tone } from '../lib/sreNotice';
import { utcText } from '../lib/sreContext';
import { href, paths } from '../lib/router';

export const Badge = ({ tone, children }: { tone: Tone; children: ReactNode }) => <span className={`badge badge--${tone}`}>{children}</span>;

export function AgentRow({ title, description, link }: { title: string; description: string; link: AgentLink | undefined }) {
  return (
    <li>
      <Workflow size={16} aria-hidden />
      <span>
        <strong>{title}</strong> <code>{link?.name ?? ''}</code>
        <span className="muted small"> {description}</span>
        <br />
        {link?.state === 'found' && link.url ? <a href={link.url} target="_blank" rel="noreferrer">Open in Fabric <ExternalLink size={12} aria-hidden /></a>
          : link?.state === 'missing' ? <span className="muted small">Not found in this workspace. Run the agent setup script, then confirm it in Fabric.</span>
            : <span className="muted small">Link unavailable until the function can read the workspace items.</span>}
      </span>
    </li>
  );
}

export function RecordBadge({ record }: { record: InvestigationRecord }) {
  const view = STATUS_LABEL[record.status];
  return <Badge tone={view.tone}>{view.label}</Badge>;
}

export function ThreadRef({ record, template }: { record: InvestigationRecord; template: string | null }) {
  if (!record.threadId) return <span className="muted">No thread</span>;
  const link = safeThreadLink(template, record.threadId);
  return link
    ? <a href={link} target="_blank" rel="noreferrer">Open thread <ExternalLink size={12} aria-hidden /></a>
    : <span><code>{record.threadId}</code> <span className="muted small">(open it from the SRE Agent portal)</span></span>;
}

export function RecordDetails({ record, template }: { record: InvestigationRecord; template: string | null }) {
  const view = STATUS_LABEL[record.status];
  const detail = detailText(record.detail);
  return (
    <>
      <p role="status"><RecordBadge record={record} /> <span className="muted small">{view.hint}</span></p>
      <KeyValue
        items={[
          ['Investigation', <code key="id">{record.investigationId}</code>],
          ['Attempt', String(record.attempt)],
          ['Thread', <ThreadRef key="thread" record={record} template={template} />],
          ['Scope', `${record.service ?? 'Cluster-wide'} · rule ${record.ruleId} · ${record.signal} · ${record.level}`],
          ['Window (UTC)', `${utcText(record.windowStart)} to ${utcText(record.windowEnd)}`],
          ['Trace IDs', record.traceIds.length ? <span key="traces">{record.traceIds.map((id) => <code key={id}>{id} </code>)}</span> : 'None sent'],
          ['Last update (UTC)', utcText(record.updatedAt)],
          ...(detail ? [['Detail', detail] as [ReactNode, ReactNode]] : []),
        ]}
      />
    </>
  );
}

export function NoticeBox({ notice }: { notice: Notice | null }) {
  if (!notice) return null;
  const Icon = notice.tone === 'success' ? CircleCheck : CircleAlert;
  return (
    <div className="callout" role={notice.tone === 'danger' || notice.tone === 'warning' ? 'alert' : 'status'}>
      <Icon size={18} aria-hidden />
      <div>
        <p>{notice.text}</p>
        {notice.threadUrl && <p><a href={notice.threadUrl} target="_blank" rel="noreferrer">Open thread in the SRE Agent portal <ExternalLink size={12} aria-hidden /></a></p>}
      </div>
    </div>
  );
}

const GATE_TITLE: Record<Gate['kind'], string> = {
  unavailable: 'Rayfin backend not configured',
  signin: 'Sign in to Fabric',
  loading: 'Checking SRE Agent setup',
  error: 'SRE Agent status unavailable',
  unconfigured: 'SRE Agent not configured',
  forbidden: 'Not an authorized operator',
  ledger: 'Investigation ledger not ready',
  ready: 'Ready',
};

/** The reason there is nothing to do yet, with the next step the operator can take. */
export function GateNotice({ gate, onRetry }: { gate: Gate; onRetry?: () => void }) {
  const { liveAlerts } = useOnCall();
  const detail = gate.kind === 'unavailable' ? 'Deploy this app with Rayfin and set the VITE_RAYFIN_* values to enable investigations.'
    : gate.kind === 'signin' ? 'Investigations run in an authenticated Rayfin function. Sign in with your Fabric identity.'
      : gate.kind === 'loading' ? 'Reading the function status.'
        : 'message' in gate ? gate.message : '';
  return (
    <div className="callout" role={gate.kind === 'loading' ? 'status' : 'alert'} aria-busy={gate.kind === 'loading'}>
      <ShieldCheck size={18} aria-hidden />
      <div>
        <strong>{GATE_TITLE[gate.kind]}</strong>
        <p className="small">{detail}</p>
        {gate.kind === 'unconfigured' && gate.missing && gate.missing.length > 0 && (
          <>
            <p className="small">Secrets to set or fix: <code>{gate.missing.join(', ')}</code>. Values are never shown here.</p>
            <p className="small">From the repository root, run <code>python scripts/setup-sre-agent.py --stage secrets</code> to list masked-input commands. Follow docs/sre-agent.md for the active RTI AIOps item, then check again.</p>
          </>
        )}
        {gate.kind === 'signin' && <Button variant="primary" disabled={liveAlerts.loading || !liveAlerts.configured} onClick={() => void liveAlerts.connect()}>Sign in to Fabric</Button>}
        {(gate.kind === 'error' || gate.kind === 'ledger' || gate.kind === 'unconfigured') && onRetry && (
          <Button icon={<RefreshCw size={14} aria-hidden />} onClick={onRetry}>Check again</Button>
        )}
        {liveAlerts.error && gate.kind === 'signin' && <p className="field__error" role="alert">{liveAlerts.error}</p>}
      </div>
    </div>
  );
}

function LinkThread({ record, busy, onLink }: { record: InvestigationRecord; busy: boolean; onLink: (investigationId: string, threadId: string) => void }) {
  const [threadId, setThreadId] = useState('');
  const valid = validateThreadId(threadId.trim());
  return (
    <Field label="Thread ID from the SRE Agent portal" htmlFor={`link-${record.investigationId}`} hint="Use this only after finding the thread the earlier request created. The agent confirms it exists before it is linked.">
      <div className="sre-row">
        <input id={`link-${record.investigationId}`} className="input" value={threadId} onChange={(event) => setThreadId(event.target.value)} spellCheck={false} autoComplete="off" />
        <Button icon={<Link2 size={14} aria-hidden />} disabled={!valid || busy} onClick={() => onLink(record.investigationId, threadId.trim())}>Link thread</Button>
      </div>
    </Field>
  );
}

/** Per-page investigation state on the page detail view. */
export function SreInvestigationCard() {
  const { inv, openDialog: onInvestigate } = usePageSre();
  const { record, actions, gate, status, ledger } = inv;
  const template = status?.threadLinkTemplate ?? null;
  const ready = gate.kind === 'ready';
  return (
    <Card title="SRE Agent investigation" icon={Bot} subtitle="Review only. The agent proposes; nothing is changed automatically.">
      {!ready && <GateNotice gate={gate} onRetry={() => void inv.refreshStatus()} />}
      {ready && ledger.state === 'schema' && <NoticeBox notice={{ tone: 'danger', text: 'The investigation ledger returned data this app does not understand, so no state is shown. Check fabric/sre-agent.kql.' }} />}
      {ready && ledger.state === 'error' && <NoticeBox notice={{ tone: 'warning', text: ledger.message }} />}
      {ready && ledger.state === 'loading' && !record && <p role="status" aria-busy="true" className="muted">Reading the investigation ledger...</p>}
      {ready && record && (
        <>
          <RecordDetails record={record} template={template} />
          <div className="sre-row">
            {record.threadId && <Button icon={<RefreshCw size={14} aria-hidden />} disabled={actions.busy || !status?.canRefresh} title={status?.canRefresh ? undefined : 'The caller cannot obtain the agent data-plane token'} onClick={() => void actions.refresh(record.investigationId)}>Refresh from agent</Button>}
            <a className="btn btn--secondary btn--md" href={href(paths.sreAgent(record.investigationId))}><span>Open on the SRE page</span></a>
          </div>
          {inv.needsConfirm && <LinkThread record={record} busy={actions.busy} onLink={(id, thread) => void actions.link(id, thread)} />}
        </>
      )}
      {ready && !record && ledger.state === 'ready' && (
        <EmptyState icon={Bot} title="No investigation yet">Choose Investigate with SRE Agent to ask the agent to review this page. It receives only the service, rule, window and trace IDs.</EmptyState>
      )}
      <NoticeBox notice={actions.notice} />
      {ready && (
        <div>
          <Button variant="primary" icon={<Bot size={14} aria-hidden />} disabled={!inv.canStart} title={inv.blocked ?? undefined} onClick={onInvestigate}>
            {inv.needsConfirm ? 'Send a new request' : 'Investigate with SRE Agent'}
          </Button>
          {inv.blocked && <p className="muted small">{inv.blocked}</p>}
        </div>
      )}
    </Card>
  );
}

/** Shows exactly what is sent, then asks for explicit confirmation. */
function InvestigateDialog({ inv, onClose }: { inv: PageInvestigation; onClose: () => void }) {
  const [confirmed, setConfirmed] = useState(false);
  const { context, record, actions } = inv;
  if (!context.ok) return null;
  const value = context.context;
  const needs = inv.needsConfirm && record;
  const submit = async () => {
    if (needs && !confirmed) return;
    const result = await actions.start(value, needs ? record.attempt : undefined);
    if (result && (result.tone === 'success' || result.tone === 'info')) onClose();
  };
  return (
    <Dialog
      title="Investigate with SRE Agent"
      description="The Azure SRE Agent runs in Review mode: it reads telemetry and proposes next steps in its own thread. It cannot change anything without a person approving it there."
      onClose={onClose}
      onSubmit={() => void submit()}
      footer={(
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={actions.busy || Boolean(needs && !confirmed)}>{actions.busy ? 'Sending...' : 'Send to SRE Agent'}</Button>
        </>
      )}
    >
      <KeyValue
        items={[
          ['Page', `#${value.pageId}`],
          ['Service', value.service ?? 'Cluster-wide'],
          ['Rule', `${value.ruleId} · ${value.signal} · ${value.level}`],
          ['Window (UTC)', `${utcText(value.windowStart)} to ${utcText(value.windowEnd)}`],
          ['Trace IDs', value.traceIds.length ? <span key="t">{value.traceIds.map((id) => <code key={id}>{id} </code>)}</span> : 'None in the loaded sample'],
        ]}
      />
      <p className="muted small">Not sent: the page title and description, the rule message, log text, people, tokens, or any URL. The agent reads details itself through its read-only Eventhouse connector.</p>
      {needs && (
        <label className="sre-check">
          <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
          <span>An earlier request for this page may already have created a thread. I checked the SRE Agent portal and found none, or I accept a possible duplicate.</span>
        </label>
      )}
      <NoticeBox notice={actions.notice} />
    </Dialog>
  );
}

interface PageSre {
  inv: PageInvestigation;
  openDialog: () => void;
}

const PageSreContext = createContext<PageSre | null>(null);

function usePageSre(): PageSre {
  const value = useContext(PageSreContext);
  if (!value) throw new Error('SRE Agent components must be used inside PageSreProvider');
  return value;
}

/** One status read and one ledger read per page, shared by the command and the card. */
export function PageSreProvider({ page, children }: { page: Page; children: ReactNode }) {
  const inv = usePageInvestigation(page);
  const [open, setOpen] = useState(false);
  return (
    <PageSreContext.Provider value={{ inv, openDialog: () => setOpen(true) }}>
      {children}
      {open && <InvestigateDialog inv={inv} onClose={() => setOpen(false)} />}
    </PageSreContext.Provider>
  );
}

export function SreCommand() {
  const { inv, openDialog } = usePageSre();
  return <Command icon={Bot} label="Investigate with SRE Agent" onClick={openDialog} disabled={!inv.canStart} title={inv.blocked ?? 'Ask the Azure SRE Agent to investigate this page in Review mode'} />;
}