import { useMemo, useState } from 'react';
import { Activity, Bell, CodeXml, Copy, Pause, Pencil, Play, Plus, Trash2, Upload, Zap } from 'lucide-react';
import { dateTime, evaluateMonitors, formatMonitorValue, reflexDefinition, type Monitor } from '@oncall';
import { MonitorChart, StateStrip } from '../components/charts';
import { LiveAlertsConnection } from '../components/live-alerts';
import { KeyValue, PageTable } from '../components/oncall';
import {
  Button, Card, CodeBlock, Command, CommandBar, CommandDivider, Crumbs, Dialog, Disclosure,
  EmptyState, Segmented, ViewHeader,
} from '../components/ui';
import { ruleKql, SIGNAL_LABEL } from '../lib/fabric';
import { alertError } from '../lib/liveAlerts';
import { useOnCall } from '../lib/oncall';
import { href, navigate, paths } from '../lib/router';
import { useToast } from '../lib/toast';

function thresholds(monitor: Monitor) {
  if (monitor.signal === 'no_data') return `No data for ${monitor.alert} min`;
  const sign = monitor.comparison === 'below' ? '< ' : '';
  return `${monitor.warn !== null ? `Warn ${sign}${formatMonitorValue(monitor, monitor.warn)} · ` : ''}Alert ${sign}${formatMonitorValue(monitor, monitor.alert)}`;
}

function RuleState({ enabled }: { enabled: boolean }) {
  return <span className={`badge ${enabled ? 'badge--info' : 'badge--neutral'}`}>{enabled ? 'Running in Fabric' : 'Stopped in Fabric'}</span>;
}

export function RulesList() {
  const { rules, lk, liveAlerts } = useOnCall();
  const [state, setState] = useState<'all' | 'running' | 'stopped'>('all');
  const running = rules.filter((rule) => rule.authored?.enabled).length;
  const monitors = rules.filter((rule) => state === 'all' || rule.authored?.enabled === (state === 'running'));

  return (
    <>
      <ViewHeader eyebrow="Activator" title="Activator rules">
        Alerts managed by this app in Fabric. Open Activator for actual run history and notification delivery.
      </ViewHeader>
      <LiveAlertsConnection />
      <CommandBar label="Rule commands">
        <Command icon={Plus} label="New alert rule" primary href={href(paths.ruleNew())} />
        <Command icon={Zap} label="Review recommendations" href={href(paths.ruleRecommendations())} />
        <Command icon={Bell} label="Pages" href={href(paths.pages())} />
      </CommandBar>
      {liveAlerts.connected && liveAlerts.listed && !liveAlerts.error && <>
        <div className="filters">
          <Segmented label="Rule state" value={state} onChange={setState} options={[
            { value: 'all', label: 'All', count: rules.length },
            { value: 'running', label: 'Running', count: running },
            { value: 'stopped', label: 'Stopped', count: rules.length - running },
          ]} />
        </div>
        <Card flush>
          {monitors.length ? (
            <div className="table-wrap">
              <table className="table table--cards">
                <caption className="sr-only">Activator rules</caption>
                <thead>
                  <tr>
                    <th scope="col">State</th>
                    <th scope="col">Rule</th>
                    <th scope="col">Team</th>
                    <th scope="col">Thresholds</th>
                    <th scope="col">History</th>
                  </tr>
                </thead>
                <tbody>
                  {monitors.map((monitor) => {
                    const authored = monitor.authored;
                    const team = lk.teams.get(monitor.teamId);
                    if (!authored?.fabric) return null;
                    return (
                      <tr key={monitor.id} className="row-link" onClick={(event) => (event.target as HTMLElement).closest('a') || navigate(paths.rule(monitor.id))}>
                        <td data-label="State"><RuleState enabled={authored.enabled} /></td>
                        <td data-label="Rule">
                          <a href={href(paths.rule(monitor.id))} className="strong-link">{monitor.name}</a>
                          <span className="cell-sub">{SIGNAL_LABEL[monitor.signal]} · {monitor.service ?? 'cluster'} · P{monitor.priority}</span>
                        </td>
                        <td data-label="Team">{team?.name ?? monitor.teamId}</td>
                        <td data-label="Thresholds" className="small">{thresholds(monitor)}</td>
                        <td data-label="History"><a href={authored.fabric.url} target="_blank" rel="noreferrer">Fabric history</a></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState icon={Plus} title={rules.length ? 'No rules in this state' : 'No saved alerts for this app'}>
              <a href={href(paths.ruleNew())}>Create an alert rule</a> and save it directly to your Fabric workspace.
            </EmptyState>
          )}
        </Card>
      </>}
    </>
  );
}

function DeleteDialog({ monitor, onClose }: { monitor: Monitor; onClose: () => void }) {
  const { liveAlerts } = useOnCall();
  const notify = useToast();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <Dialog
      title="Delete this rule?"
      onClose={() => { if (!busy) onClose(); }}
      onSubmit={async () => {
        if (busy) return;
        setBusy(true);
        setError(null);
        try {
          await liveAlerts.remove(monitor);
          notify('Rule deleted', 'The Activator item and its actions have been removed from Fabric.', 'info');
          onClose();
          navigate(paths.rules());
        } catch (error) {
          setError(alertError(error));
        } finally {
          setBusy(false);
        }
      }}
      description={`Delete "${monitor.name}" from Fabric? Its live rules and actions will be removed for everyone.`}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button type="submit" variant="primary" className="btn--danger" disabled={busy}>
            {busy ? 'Deleting...' : 'Delete rule'}
          </Button>
        </>
      }
    >
      <p className="small">This cannot be undone.</p>
      {error && <p className="field__error" role="alert">{error}</p>}
    </Dialog>
  );
}

export function RuleDetail({ id }: { id: number }) {
  const { model, lk, now, saveRule, history } = useOnCall();
  const notify = useToast();
  const [deleting, setDeleting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const monitor = model.monitors.find((item) => item.id === id);
  const authored = monitor?.authored;
  const status = useMemo(() => monitor && evaluateMonitors([monitor], history, model.now).status[0], [monitor, history, model.now]);
  if (!monitor || !authored?.fabric) {
    return (
      <>
        <Crumbs items={[{ label: 'Activator rules', to: paths.rules() }, { label: String(id) }]} />
        <LiveAlertsConnection />
        <EmptyState icon={Zap} title={`Rule ${id} is not loaded`}>
          Sign in and refresh Fabric rules. <a href={href(paths.rules())}>Back to Activator rules</a>
        </EmptyState>
      </>
    );
  }
  const fabric = authored.fabric;
  const team = lk.teams.get(monitor.teamId);
  const rules = reflexDefinition(monitor, { workspaceId: fabric.workspaceId, databaseItemId: '' }, team?.name ?? monitor.teamId,
    { start: authored.enabled, placeholderRecipient: '', now }).rules.filter((rule) => !rule.placeholder);
  const pages = model.pages.filter((page) => page.monitorId === monitor.id);
  const openKql = () => {
    const details = document.getElementById('rule-kql');
    if (details instanceof HTMLDetailsElement) {
      details.open = true;
      details.scrollIntoView({ behavior: 'smooth', block: 'center' });
      details.querySelector('summary')?.focus();
    }
  };
  const toggle = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const saved = await saveRule({ ...monitor, authored: { ...authored, enabled: !authored.enabled, updatedAt: Date.now() } });
      notify(saved.authored?.enabled ? 'Alert started in Fabric' : 'Alert stopped in Fabric', 'Fabric confirmed the updated configuration.');
    } catch (error) {
      setError(alertError(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Crumbs items={[{ label: 'Activator rules', to: paths.rules() }, { label: monitor.name }]} />
      <ViewHeader eyebrow={`Activator · rule ${monitor.id}`} title={monitor.name}>
        <RuleState enabled={authored.enabled} />
        <a href={href(paths.team(monitor.teamId))} className="team-chip">{team?.name ?? monitor.teamId}</a>
        <span className="muted">{SIGNAL_LABEL[monitor.signal]} · {monitor.service ?? 'cluster-wide'} · {monitor.env} · P{monitor.priority}</span>
      </ViewHeader>
      <LiveAlertsConnection />
      {error && <p className="field__error" role="alert">{error}</p>}
      <CommandBar label="Rule commands" end={<Command icon={Trash2} label="Delete" disabled={busy} onClick={() => setDeleting(true)} />}>
        <Command icon={Pencil} label="Edit" primary href={href(paths.ruleEdit(monitor.id))} />
        <Command icon={authored.enabled ? Pause : Play} label={busy ? 'Updating Fabric...' : authored.enabled ? 'Stop in Fabric' : 'Start in Fabric'} disabled={busy} onClick={() => void toggle()} />
        <Command icon={Copy} label="Duplicate" href={href(paths.ruleNew(monitor.id))} />
        <CommandDivider />
        <Command icon={Upload} label="Open in Activator" href={fabric.url} external />
        <Command icon={CodeXml} label="KQL" onClick={openKql} />
      </CommandBar>
      <div className="grid grid--main">
        <div className="stack">
          <Card title="Threshold preview" icon={Activity} subtitle={`Estimate from Eventhouse request history, not an execution record · ${thresholds(monitor)}`}>
            {status?.points.length ? monitor.signal === 'no_data' ? <StateStrip points={status.points} now={model.now} /> : <MonitorChart monitor={monitor} points={status.points} now={model.now} /> : <EmptyState title="No measurements in the last 24 hours" />}
          </Card>
          <Card title="Configured rules" icon={Zap} subtitle="Scheduled KQL on OTELTraces · 5-minute evaluation interval">
            <ul className="arules">
              {rules.map((rule) => (
                <li key={rule.name} className="arule">
                  <strong>{rule.name}</strong>
                  <p className="arule__cond">{rule.condition}</p>
                  <p>{rule.action === 'Teams' ? `Teams: ${authored.actions.teams?.recipients.join(', ')}` : `Email: ${authored.actions.email?.to.join(', ')}`}</p>
                </li>
              ))}
            </ul>
          </Card>
          <Disclosure summary="KQL behind the rule" id="rule-kql" defaultOpen>
            <CodeBlock code={ruleKql(monitor)} title={`Activator KQL source · ${monitor.name}`} />
          </Disclosure>
        </div>
        <div className="stack">
          <Card title="Native actions" icon={Bell}>
            <p>Native Teams and email actions do not write pages in Eventhouse.</p>
            <a href={fabric.url} target="_blank" rel="noreferrer">Open Activator for execution history and delivery errors</a>
          </Card>
          <Card title="Saved in Fabric">
            <KeyValue items={[['Created', `${dateTime(authored.createdAt)} UTC`], ['Updated', `${dateTime(authored.updatedAt)} UTC`]]} />
          </Card>
          <Card title="Pages referencing this rule" subtitle="Last 30 days" flush>
            <PageTable pages={pages} caption={`Pages referencing ${monitor.name}`} empty="No recorded pages for this rule" />
          </Card>
        </div>
      </div>
      {deleting && <DeleteDialog monitor={monitor} onClose={() => setDeleting(false)} />}
    </>
  );
}
