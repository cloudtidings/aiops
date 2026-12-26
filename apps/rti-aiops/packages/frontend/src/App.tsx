import { useEffect, type ReactNode } from 'react';
import { CloudOff, RefreshCw } from 'lucide-react';
import { Shell } from './components/shell';
import { Button } from './components/ui';
import { OnCallProvider, useData, useOnCall } from './lib/oncall';
import { parseHash, useHash, type Route } from './lib/router';
import { ToastProvider } from './lib/toast';
import { Analytics } from './views/Analytics';
import { EscalationDetail, EscalationsList } from './views/Escalations';
import { NotFound } from './views/NotFound';
import { OnCallRecommendations } from './views/OnCallRecommendations';
import { Overview } from './views/Overview';
import { PageDetail } from './views/PageDetail';
import { PagesList } from './views/Pages';
import { RuleBuilder } from './views/RuleBuilder';
import { RuleRecommendations } from './views/RuleRecommendations';
import { RuleDetail, RulesList } from './views/Rules';
import { ScheduleDetail, SchedulesList } from './views/Schedules';
import { ScheduleSetup } from './views/ScheduleSetup';
import { Settings } from './views/Settings';
import { SreAgent } from './views/SreAgent';
import { TeamDetail, TeamsList } from './views/Teams';
import { TeamSetup } from './views/TeamSetup';
import { TelemetryViews } from './views/TelemetryViews';
import { PolicySetup } from './views/PolicySetup';

const APP_TITLE = 'On-Call · Fabric Real-Time Intelligence';

function useRouteTitle(route: Route): string {
  const { onCall } = useData();
  if (route.name === 'sreAgent') return 'SRE Agent';
  if (!onCall) throw new Error('Route title used before the on-call model loaded');
  const { model, lk } = onCall;
  switch (route.name) {
    case 'overview':
      return 'Overview';
    case 'telemetry':
      return 'Telemetry overview';
    case 'dataAgent':
      return 'Data Agent';
    case 'pages':
      return 'Pages';
    case 'page': {
      const page = model.pages.find((item) => item.id === route.id);
      return page ? `#${page.id} ${page.title}` : `Page #${route.id}`;
    }
    case 'teams':
      return 'Teams';
    case 'teamSetup':
      return 'Team setup';
    case 'team':
      return lk.teams.get(route.id)?.name ?? 'Team';
    case 'schedules':
      return 'Schedules';
    case 'scheduleSetup':
      return 'Schedule setup';
    case 'schedule':
      return lk.schedules.get(route.id)?.name ?? 'Schedule';
    case 'escalations':
      return 'Escalations';
    case 'policySetup':
      return 'Escalation policy setup';
    case 'escalation':
      return lk.policies.get(route.id)?.name ?? 'Escalation flow';
    case 'rules':
      return 'Activator rules';
    case 'ruleRecommendations':
      return 'AI-recommended alerts';
    case 'rule':
      return model.monitors.find((item) => item.id === route.id)?.name ?? 'Activator rule';
    case 'ruleNew':
      return 'New alert rule';
    case 'ruleEdit':
      return `Edit ${model.monitors.find((item) => item.id === route.id)?.name ?? 'alert rule'}`;
    case 'analytics':
      return 'Analytics';
    case 'settings':
      return 'Settings';
    case 'onCallRecommendations':
      return 'AI-recommended pages and escalations';
    case 'notFound':
      return 'Not found';
  }
}

function View({ route }: { route: Route }) {
  const title = useRouteTitle(route);
  const { me, liveAlerts } = useOnCall();

  useEffect(() => {
    document.title = `${title} · ${APP_TITLE}`;
  }, [title]);

  switch (route.name) {
    case 'overview':
      return <Overview />;
    case 'telemetry':
    case 'dataAgent':
      return <TelemetryViews key={me.id} page={route.name} />;
    case 'pages':
      return <PagesList key={route.q} q={route.q} />;
    case 'page':
      return <PageDetail key={route.id} id={route.id} />;
    case 'teams':
      return <TeamsList />;
    case 'teamSetup':
      return <TeamSetup />;
    case 'team':
      return <TeamDetail key={route.id} id={route.id} />;
    case 'schedules':
      return <SchedulesList />;
    case 'scheduleSetup':
      return <ScheduleSetup key={route.id ?? 'new-schedule'} id={route.id} />;
    case 'schedule':
      return <ScheduleDetail key={route.id} id={route.id} />;
    case 'escalations':
      return <EscalationsList />;
    case 'policySetup':
      return <PolicySetup key={route.id ?? 'new-policy'} id={route.id} />;
    case 'escalation':
      return <EscalationDetail key={route.id} id={route.id} />;
    case 'rules':
      return <RulesList />;
    case 'ruleRecommendations':
      return <RuleRecommendations key={`${me.id}:${liveAlerts.email}`} />;
    case 'rule':
      return <RuleDetail key={route.id} id={route.id} />;
    case 'ruleNew':
      return <RuleBuilder key={`new-${route.from ?? ''}`} fromId={route.from} />;
    case 'ruleEdit':
      return <RuleBuilder key={`edit-${route.id}`} editId={route.id} />;
    case 'analytics':
      return <Analytics />;
    case 'sreAgent':
      return <SreAgent id={route.id} />;
    case 'settings':
      return <Settings />;
    case 'onCallRecommendations':
      return <OnCallRecommendations key={me.id} />;
    case 'notFound':
      return <NotFound path={route.path} />;
  }
}

function Gate({ children }: { children: ReactNode }) {
  const { onCall, loading, error, refresh, directory, needsConnect, liveConfigured, connecting, connect, mode } = useData();
  if (onCall) return <>{children}</>;
  if (needsConnect || (!loading && mode !== 'live') || directory.error) {
    return (
      <div className="gate" role="alert">
        <CloudOff size={28} aria-hidden />
        <h1>{directory.error ? 'On-call roster is not available' : 'Connect your Fabric identity'}</h1>
        <p className="muted">{directory.error ?? error ?? 'Live Eventhouse authentication is required. Signing in saves your name and sign-in address in OnCallRoster; fictional people are not used.'}</p>
        <p className="muted small">Connecting registers your Entra name and sign-in address in OnCallRoster. It does not assign you to a team or shift.</p>
        {liveConfigured && needsConnect ? (
          <Button variant="primary" disabled={connecting} onClick={() => void connect()}>Connect live data</Button>
        ) : (
          <Button variant="primary" onClick={() => { directory.refresh(); refresh(); }}>Try again</Button>
        )}
        {!liveConfigured && <p className="muted">Configure the public Entra and Eventhouse settings for this deployment to enable the real-user roster.</p>}
      </div>
    );
  }
  if (error && !loading) {
    return (
      <div className="gate" role="alert">
        <CloudOff size={28} aria-hidden />
        <h1>Eventhouse data is not available</h1>
        <p className="muted">{error}</p>
        <Button variant="primary" icon={<RefreshCw size={14} aria-hidden />} onClick={refresh}>
          Try again
        </Button>
      </div>
    );
  }
  return (
    <div className="gate gate--loading" aria-busy="true" aria-live="polite">
      <span className="sr-only">Loading on-call data from the Eventhouse</span>
      <div className="skeleton skeleton--title" />
      <div className="skeleton-row">
        {[0, 1, 2, 3].map((index) => (
          <div key={index} className="skeleton skeleton--kpi" />
        ))}
      </div>
      <div className="skeleton skeleton--card" />
    </div>
  );
}

function Routed() {
  const hash = useHash();
  const { route, path } = parseHash(hash);

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [path]);

  return (
    <Shell route={route} path={path}>
      <Gate><View route={route} /></Gate>
    </Shell>
  );
}

export function App() {
  return (
    <ToastProvider>
      <OnCallProvider>
        <Routed />
      </OnCallProvider>
    </ToastProvider>
  );
}
