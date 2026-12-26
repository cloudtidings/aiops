import { AlarmClock, Bell, Bot, Contact, Mail, MessageSquare, Phone, RefreshCw, Smartphone, Sparkles, UserCog } from 'lucide-react';
import { DAY, dateTime, duration, shiftsFor, type Channel, type NotificationRule, type Urgency } from '@oncall';
import { MirrorTroubleshooting } from '../components/MirrorTroubleshooting';
import { Button, Card, CodeBlock, Disclosure, LinkButton, Person, ViewHeader } from '../components/ui';
import { CHANNEL_FABRIC } from '../lib/fabric';
import { useData, useOnCall } from '../lib/oncall';
import { rayfinOptions } from '../lib/rayfin';
import { href, paths } from '../lib/router';
import { useSreStatus } from '../lib/sreAgent';
import { agentSetupCommand, gateOf, readinessChecks } from '../lib/sreGate';

const CHANNEL_ICON: Record<Channel, typeof Bell> = { push: Bell, chat: MessageSquare, email: Mail, sms: Smartphone, voice: Phone };

function RuleList({ rules, urgency }: { rules: NotificationRule[]; urgency: Urgency }) {
  if (!rules.length) return <p className="muted">No saved preferences.</p>;
  return (
    <ol className="prefs" aria-label={`${urgency === 'high' ? 'High' : 'Low'} urgency notification rules`}>
      {[...rules]
        .sort((a, b) => a.delayMinutes - b.delayMinutes)
        .map((rule, index) => {
          const Icon = CHANNEL_ICON[rule.channel];
          return (
            <li key={`${rule.channel}-${rule.delayMinutes}-${index}`} className="prefs__row">
              <span className="prefs__when">{rule.delayMinutes ? `After ${rule.delayMinutes} min` : 'Immediately'}</span>
              <span className="prefs__icon" aria-hidden>
                <Icon size={14} />
              </span>
              <span className="prefs__what">
                <strong>{CHANNEL_FABRIC[rule.channel]}</strong>
              </span>
            </li>
          );
        })}
    </ol>
  );
}

function AgentSetup() {
  const { liveAlerts: session } = useOnCall();
  const { status, error, loading, refresh } = useSreStatus(session.connected);
  const gate = gateOf({ configured: session.configured, connected: session.connected, status, error });
  const missing = status?.missing ?? [];
  const command = agentSetupCommand(missing, import.meta.env.VITE_ENTRA_TENANT_ID, rayfinOptions.workspaceId, rayfinOptions.projectId);
  return (
    <Card title="Agent setup" icon={Bot} subtitle="Checks the SRE Agent function without calling the HTTP trigger."
      actions={session.connected && <Button disabled={loading} icon={<RefreshCw size={14} aria-hidden />} onClick={() => void refresh()}>Check again</Button>}>
      {gate.kind === 'unavailable' && <p>Deploy the app with Rayfin to check agent settings.</p>}
      {gate.kind === 'signin' && <>
        {session.error && <p role="alert" className="field__error">{session.error}</p>}
        <Button disabled={session.loading} onClick={() => void session.connect()}>Sign in to Fabric</Button>
      </>}
      {(loading || gate.kind === 'loading') && <p role="status">Checking the deployed function...</p>}
      {'message' in gate && <p role="alert">{gate.message}</p>}
      {gate.kind === 'unconfigured' && (
        <>
          <p>Missing or invalid settings: <code className="wrap">{missing.join(', ')}</code>.</p>
          <p>To finish without redeploying, run the <code>--stage integrate</code> command printed by the installer. With your approval, it can register a dedicated caller, grant thread access on this agent and fill missing settings.</p>
          {missing.includes('SRE_OPERATORS') && <p>For <code>SRE_OPERATORS</code>, enter approved Fabric sign-in emails separated by commas. An @domain entry allows everyone in that domain.</p>}
          {(missing.includes('SRE_TRIGGER_URL') || missing.includes('SRE_TRIGGER_REVIEW_VERIFIED')) &&
            <p>Check Automation &gt; HTTP triggers in the <a href="https://sre.azure.com" target="_blank" rel="noreferrer">SRE Agent portal</a>. Guided setup reads the URL. For manual repair, paste the approved Trigger URL only at the masked prompt.</p>}
          {command ? <CodeBlock title="App owner: manual repair from the repository root" language="PowerShell" code={command}
            note="Enter values only in the masked terminal. Verify the target item before saving. Allow a few minutes, then check again." />
            : <p role="alert">Cannot verify the deployment IDs or setting names. Check the active Rayfin item and follow docs/sre-agent.md.</p>}
        </>
      )}
      {status && <ul className="sre-checks">{readinessChecks(status).filter((check) => check.ok !== null).map((check) =>
        <li key={check.label}><strong>{check.label}</strong> {check.detail}</li>)}</ul>}
      {!loading && !error && status?.setupCheck && <p>Installer check: <code>{status.setupCheck}</code>. Select <strong>Check again</strong> when prompted by setup. The code lasts five minutes.</p>}
      <p className="small"><a href={href(paths.sreAgent())}>SRE Agent investigations</a> require a recorded alert page. These checks do not confirm trigger permissions or execution.</p>
    </Card>
  );
}

export function Settings() {
  const { me, model, lk, now, liveAlerts } = useOnCall();
  const { bundle, scheduleDirectory, teamDirectory } = useData();
  const shifts = shiftsFor(me.id, model.schedules, now, now + 14 * DAY).slice(0, 6);
  const prefsKql = `OnCallRoster
| where UserId == '${me.id}'
| summarize arg_max(UpdatedAt, *) by UserId
| project Name, Email, TimeZone, Preferences`;

  return (
    <>
      <ViewHeader eyebrow="Alerts · On-call · Azure Monitor mirror · your profile" title="Settings" actions={(
        <>
          <LinkButton variant="primary" icon={<Sparkles size={16} aria-hidden />} href={href(paths.ruleRecommendations())}>
            Create Activator alert with AI
          </LinkButton>
          <LinkButton className="wrap" icon={<Sparkles size={16} aria-hidden />} href={href(paths.onCallRecommendations())}>
            Recommend pages and escalations with AI
          </LinkButton>
        </>
      )}>
        Find unusual errors, latency and traffic in OTELTraces. Review suggested alerts, pages and escalation policies before saving.
        {' '}<a href={href(paths.ruleNew())}>Create an alert manually</a>
      </ViewHeader>

      <MirrorTroubleshooting key={liveAlerts.connected ? liveAlerts.email : 'signed-out'} session={liveAlerts} inventory={bundle?.mirrorInventory} />
      <AgentSetup key={liveAlerts.connected ? liveAlerts.email : 'signed-out'} />

      <div className="grid grid--main">
        <div className="stack">
          <Card title="High urgency" icon={Bell} subtitle="Saved roster preferences, not active notification actions">
            <RuleList rules={me.preferences.high} urgency="high" />
          </Card>
          <Card title="Low urgency" icon={Bell} subtitle="Saved roster preferences, not active notification actions">
            <RuleList rules={me.preferences.low} urgency="low" />
          </Card>
          <Card title="Your shifts" icon={AlarmClock} subtitle="Calculated from saved schedules for the next 14 days (UTC). No reminders are sent.">
            {scheduleDirectory.error || !scheduleDirectory.initialized ? (
              <p className="muted">{scheduleDirectory.loading ? 'Loading schedules...' : 'Schedules are unavailable.'}</p>
            ) : shifts.length ? (
              <ul className="shifts">
                {shifts.map((shift) => {
                  const schedule = lk.schedules.get(shift.scheduleId);
                  const live = shift.start <= now && shift.end > now;
                  return (
                    <li key={`${shift.scheduleId}-${shift.start}`}>
                      <span className="shifts__when">
                        <strong>{dateTime(shift.start)}</strong>
                        <span className="muted small">for {duration(shift.end - shift.start)}</span>
                      </span>
                      <a href={href(paths.schedule(shift.scheduleId))}>{schedule?.name}</a>
                      <span className={`badge ${live ? 'badge--success' : 'badge--outline'}`}>{live ? 'On call now' : 'Upcoming'}</span>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="muted">No shifts in the next 14 days.</p>
            )}
          </Card>
        </div>
        <div className="stack">
          <Card title="Profile" icon={UserCog}>
            <Person user={me} size={40} sub={me.title} />
            <ul className="contacts">
              <li>
                <Mail size={14} aria-hidden />
                <span>
                  <strong>{me.email}</strong>
                  <span className="muted small">Outlook and Teams (Microsoft Entra ID account)</span>
                </span>
              </li>
              <li>
                <Smartphone size={14} aria-hidden />
                <span>
                  <strong>{me.phone || 'Not configured'}</strong>
                  <span className="muted small">SMS and voice require a separately configured contact and delivery integration</span>
                </span>
              </li>
              <li>
                <Contact size={14} aria-hidden />
                <span>
                  <strong>{me.timezone}</strong>
                  <span className="muted small">Roster time zone</span>
                </span>
              </li>
            </ul>
            <p className="small">
              {teamDirectory.error || !teamDirectory.initialized ? 'Team membership unavailable.' : me.teamIds.length ? 'Member of ' : 'No team assigned. Signing in does not assign an on-call shift.'}
              {me.teamIds.map((teamId, index) => (
                <span key={teamId}>
                  {index > 0 && ', '}
                  <a href={href(paths.team(teamId))}>{lk.teams.get(teamId)?.name}</a>
                </span>
              ))}
            </p>
            <Disclosure summary="Your OnCallRoster row">
              <CodeBlock code={prefsKql} title="KQL queryset · oncall" />
            </Disclosure>
          </Card>
          <Card title="Notification delivery">
            <p>Review native Teams and email actions in <a href={href(paths.rules())}>Activator rules</a>. Recording a page or changing a schedule does not send messages.</p>
          </Card>
        </div>
      </div>
    </>
  );
}
