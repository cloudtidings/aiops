import { Bot, CircleAlert, CircleCheck, Database, ExternalLink, Minus, RefreshCw, Workflow } from 'lucide-react';
import type { ReactNode } from 'react';
import { Button, Card, CodeBlock, Disclosure, EmptyState, Kpi, TimeAgo, ViewHeader } from '../components/ui';
import { Badge, GateNotice, NoticeBox, RecordBadge, RecordDetails, ThreadRef } from '../components/sre';
import { useData, useOnCall } from '../lib/oncall';
import { rayfinConfigured } from '../lib/rayfin';
import { href, paths } from '../lib/router';
import { useSreActions, useSreLedger, useSreStatus } from '../lib/sreAgent';
import { gateOf } from '../lib/sreGate';
import { ledgerQuery } from '../lib/sreLedger';
import { newest, STATUS_LABEL } from '../lib/sreNotice';
import { utcText } from '../lib/sreContext';
import type { AgentLink, SreStatus } from '../../../functions/src/sre-contract.ts';

function Check({ ok, label, detail }: { ok: boolean | null; label: string; detail?: ReactNode }) {
  const Icon = ok === null ? Minus : ok ? CircleCheck : CircleAlert;
  return (
    <li>
      <Icon size={16} aria-hidden />
      <span><strong>{label}</strong> <span className="sr-only">{ok === null ? 'not applicable' : ok ? 'ready' : 'needs attention'}</span>{detail && <span className="muted small"> {detail}</span>}</span>
    </li>
  );
}

function AgentRow({ title, description, link }: { title: string; description: string; link: AgentLink | undefined }) {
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

function Readiness({ status, connected }: { status: SreStatus | null; connected: boolean }) {
  if (!status) return null;
  return (
    <Card title="Setup checks" icon={Database} subtitle="From the function. Secret values are never shown.">
      <ul className="sre-checks">
        <Check ok={connected} label="Fabric session" />
        <Check ok={status.configured} label="Rayfin secrets" detail={status.missing.length ? `Missing or invalid: ${status.missing.join(', ')}` : undefined} />
        <Check ok={status.operatorAllowed} label="Operator access" detail="Your account is on the operator list." />
        <Check ok={status.callerCredential} label="Caller credential" detail="Can obtain the trigger token." />
        <Check ok={status.canRefresh} label="Thread API token" detail="Can read thread state from the agent." />
        <Check ok={status.ledger === 'ready'} label="Investigation ledger" detail={status.ledger === 'ready' ? `${status.database ?? ''} database` : status.ledger.replace('_', ' ')} />
        <Check ok={status.agentHost !== null} label="Agent host" detail={status.agentHost ?? undefined} />
        <Check ok={status.threadLinkTemplate !== null ? true : null} label="Thread deep links" detail={status.threadLinkTemplate ? undefined : 'Optional. Set SRE_THREAD_LINK_TEMPLATE to link threads.'} />
        <Check ok={status.configured ? true : null} label="Hourly budget" detail={`${status.maxPerHour} investigations`} />
      </ul>
    </Card>
  );
}

export function SreAgent({ id }: { id: string | null }) {
  const data = useData();
  const { liveAlerts, now } = useOnCall();
  const connected = rayfinConfigured && liveAlerts.connected;
  const sre = useSreStatus(connected);
  const ledger = useSreLedger(data, undefined, 30_000);
  const actions = useSreActions(ledger.refresh);
  const gate = gateOf({ configured: rayfinConfigured, connected, status: sre.status, error: sre.error });
  const records = ledger.view.state === 'disabled' ? [] : ledger.view.records;
  const selected = id ? newest(records.find((item) => item.investigationId === id), actions.notice?.record?.investigationId === id ? actions.notice.record : null) : null;
  const template = sre.status?.threadLinkTemplate ?? null;
  const canRefresh = gate.kind === 'ready' && Boolean(sre.status?.canRefresh);
  const count = (...statuses: string[]) => records.filter((item) => statuses.includes(item.status)).length;
  const loading = ledger.view.state === 'loading' && !records.length;

  return (
    <>
      <ViewHeader eyebrow="Azure SRE Agent" title="SRE Agent investigations" actions={(
        <Button icon={<RefreshCw size={14} aria-hidden />} disabled={ledger.view.state === 'disabled' || loading} onClick={() => { ledger.refresh(); void sre.refresh(); }}>Refresh</Button>
      )}>
        <span className="muted">Review only. Investigations start from a page and are recorded in the SreAgentInvestigations table of your Eventhouse.</span>
      </ViewHeader>

      {gate.kind !== 'ready' && <GateNotice gate={gate} onRetry={() => void sre.refresh()} />}

      <section className="kpis" aria-label="Investigation counts">
        <Kpi label="Investigations" value={records.length} hint="Last 30 days" icon={Bot} />
        <Kpi label="Accepted or running" value={count('Accepted', 'Running')} hint="Not complete yet" />
        <Kpi label="Completed" value={count('Completed')} />
        <Kpi label="Failed or not started" value={count('Failed', 'Rejected')} tone={count('Failed', 'Rejected') ? 'danger' : undefined} />
        <Kpi label="Needs a person" value={count('Requested', 'Ambiguous', 'Unrecognized')} hint="Outcome unknown or unrecognized" tone={count('Requested', 'Ambiguous', 'Unrecognized') ? 'warning' : undefined} />
      </section>

      {selected && (
        <Card title={`Investigation ${selected.investigationId.slice(0, 8)}`} icon={Bot} subtitle="Deep link. Share this address to open the same record.">
          <RecordDetails record={selected} template={template} />
          <div className="sre-row">
            {selected.threadId && <Button icon={<RefreshCw size={14} aria-hidden />} disabled={actions.busy || !canRefresh} onClick={() => void actions.refresh(selected.investigationId)}>Refresh from agent</Button>}
            <a className="btn btn--secondary btn--md" href={href(`/pages/${selected.pageId}`)}><span>Open page #{selected.pageId}</span></a>
            <a className="btn btn--subtle btn--md" href={href(paths.sreAgent())}><span>All investigations</span></a>
          </div>
          <NoticeBox notice={actions.notice} />
        </Card>
      )}
      {id && !selected && !loading && (
        <EmptyState icon={Bot} title="Investigation not found">
          It is older than 30 days, belongs to another database, or was not recorded. <a href={href(paths.sreAgent())}>Show all investigations</a>
        </EmptyState>
      )}

      <div className="grid grid--main">
        <div className="stack">
          <Card title="Investigations" icon={Bot} subtitle="Newest first. Read as you, from the Eventhouse." flush>
            {ledger.view.state === 'disabled' && <EmptyState icon={Database} title="Live Eventhouse data is not connected">Connect live data to read the investigation ledger.</EmptyState>}
            {ledger.view.state === 'schema' && <NoticeBox notice={{ tone: 'danger', text: 'The ledger returned columns or values this app does not understand. Nothing is shown. Re-apply the reviewed fabric/sre-agent.kql.' }} />}
            {ledger.view.state === 'error' && <NoticeBox notice={{ tone: 'warning', text: ledger.view.message }} />}
            {loading && <p role="status" aria-busy="true" className="muted">Reading the investigation ledger...</p>}
            {ledger.view.state === 'ready' && !records.length && (
              <EmptyState icon={Bot} title="No investigations yet">Open a page and choose Investigate with SRE Agent. Each request is recorded here, including refused and unconfirmed ones.</EmptyState>
            )}
            {records.length > 0 && (
              <div className="table-wrap">
                <table className="table">
                  <caption className="sr-only">SRE Agent investigations</caption>
                  <thead>
                    <tr><th scope="col">Page</th><th scope="col">Scope</th><th scope="col">Status</th><th scope="col">Thread</th><th scope="col">Updated</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
                  </thead>
                  <tbody>
                    {records.map((item) => (
                      <tr key={item.investigationId} className={item.investigationId === id ? 'row--selected' : undefined}>
                        <td><a href={href(`/pages/${item.pageId}`)}>#{item.pageId}</a></td>
                        <td>{item.service ?? 'Cluster-wide'} <span className="muted small">{item.signal} · {item.level}</span></td>
                        <td><RecordBadge record={item} /><div className="muted small">{STATUS_LABEL[item.status].hint}</div></td>
                        <td><ThreadRef record={item} template={template} /></td>
                        <td><TimeAgo at={Date.parse(item.updatedAt)} now={now} /><div className="muted small">{utcText(item.updatedAt)}</div></td>
                        <td>
                          <a href={href(paths.sreAgent(item.investigationId))}>Details</a>
                          {item.threadId && canRefresh && <> · <button type="button" className="sre-select" disabled={actions.busy} onClick={() => void actions.refresh(item.investigationId)}>Refresh</button></>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
          {!selected && <NoticeBox notice={actions.notice} />}
          <Disclosure summary="KQL behind this table">
            <CodeBlock code={ledgerQuery()} title="KQL queryset · SreAgentInvestigations" />
          </Disclosure>
        </div>
        <div className="stack">
          <Readiness status={sre.status} connected={connected} />
          <Card title="Fabric agents" icon={Workflow} subtitle="Native links, found by name in this app workspace.">
            <ul className="sre-checks">
              <AgentRow title="Data Agent" description="Ask questions about the telemetry in natural language." link={sre.status?.dataAgent} />
              <AgentRow title="Operations Agent" description="Monitors the Eventhouse and recommends actions. Started only from the Fabric portal." link={sre.status?.operationsAgent} />
            </ul>
            <p className="muted small">Agents are configured by the reviewed setup script and confirmed in Fabric. The SRE Agent itself reads telemetry through a separate read-only connector.</p>
          </Card>
          <Card title="What accepted means" icon={Bot}>
            <p className="small">The SRE Agent trigger answers as soon as it creates a thread, so <Badge tone="info">Accepted, not complete</Badge> is only the start. Use refresh to follow the thread to <Badge tone="success">Completed</Badge> or <Badge tone="danger">Agent run failed</Badge>.</p>
            <p className="small muted">A request with an unknown outcome is never retried automatically. Check the SRE Agent portal and either link the thread you find or confirm a new request.</p>
          </Card>
        </div>
      </div>
    </>
  );
}
