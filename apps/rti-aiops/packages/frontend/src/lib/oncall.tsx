import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { getLiveClient, useTelemetry, type TelemetryState } from '@telemetry';
import {
  checkPageWriteAccess, DAY, historyOf, liveOnCall, loadPages, loadPolicies, loadSchedules, lookup, savePage,
  type EscalationPolicy, type History, type Lookup, type Monitor, type OnCallModel,
  type Page, type PageTable, type PageWrite, type Schedule, type User,
} from '@oncall';
import { useLiveAlerts } from './liveAlerts';
import { useRoster } from './useRoster';
import { useTeams } from './useTeams';
import { useDirectory } from './useDirectory';

export interface OnCall {
  model: OnCallModel;
  lk: Lookup;
  now: number;
  me: User;
  pagesReady: boolean;
  rules: Monitor[];
  saveRule: (rule: Monitor) => Promise<Monitor>;
  liveAlerts: ReturnType<typeof useLiveAlerts>;
  history: History;
  span: string;
}

function spanOf(history: History, now: number): string {
  if (!history.points.length) return 'the available history';
  const start = Math.max(0, now - Date.parse(history.points[0].t));
  return start < DAY ? `the last ${Math.ceil(start / 60_000)} minutes` : `the last ${(start / DAY).toFixed(1)} days`;
}

export interface DataState extends TelemetryState {
  onCall: OnCall | null;
  directory: ReturnType<typeof useRoster>;
  teamDirectory: ReturnType<typeof useTeams>;
  policyDirectory: ReturnType<typeof useDirectory<EscalationPolicy>>;
  scheduleDirectory: ReturnType<typeof useDirectory<Schedule>>;
  pageDirectory: ReturnType<typeof useDirectory<Page>>;
}

const DataContext = createContext<DataState | null>(null);

export function OnCallProvider({ children }: { children: ReactNode }) {
  const telemetry = useTelemetry({ minutes: 60, refreshMs: 30_000, requireDelegated: true });
  const directory = useRoster(telemetry);
  const teamDirectory = useTeams(telemetry);
  const policyDirectory = useDirectory(telemetry, loadPolicies);
  const scheduleDirectory = useDirectory(telemetry, loadSchedules);
  const pageDirectory = useDirectory(telemetry, loadPages);
  const pagesReady = pageDirectory.initialized && !pageDirectory.error;
  const roster = directory.roster;
  const liveAlerts = useLiveAlerts();
  const history = useMemo(() => (telemetry.bundle?.source === 'live' ? historyOf(telemetry.bundle) : null), [telemetry.bundle]);
  const model = useMemo(() => (history && telemetry.bundle && roster ? liveOnCall(Date.parse(telemetry.bundle.generatedAt), history, roster, {
    teams: teamDirectory.teams, policies: policyDirectory.records, schedules: scheduleDirectory.records,
    monitors: liveAlerts.rules, pages: pagesReady ? pageDirectory.records : [],
  }) : null), [history, telemetry.bundle, roster, teamDirectory.teams, policyDirectory.records, scheduleDirectory.records,
    liveAlerts.rules, pagesReady, pageDirectory.records]);
  const lk = useMemo(() => (model ? lookup(model) : null), [model]);
  const [now, setNow] = useState(Date.now);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(timer);
  }, []);

  const onCall = useMemo<OnCall | null>(() => {
    if (!model || !lk || !history) return null;
    const me = lk.users.get(model.currentUserId);
    if (!me) throw new Error('The signed-in user is missing from OnCallRoster.');
    return { model, lk, now, me, pagesReady, rules: model.monitors, saveRule: liveAlerts.save, liveAlerts, history, span: spanOf(history, now) };
  }, [model, lk, now, pagesReady, history, liveAlerts]);

  const value = { ...telemetry, onCall, directory, teamDirectory, policyDirectory, scheduleDirectory, pageDirectory };
  return <DataContext.Provider value={value}>{children}</DataContext.Provider>;
}

export function useData(): DataState {
  const value = useContext(DataContext);
  if (!value) throw new Error('useData must be used inside OnCallProvider');
  return value;
}

export function useOnCall(): OnCall {
  const value = useData().onCall;
  if (!value) throw new Error('useOnCall used before the on-call model loaded');
  return value;
}

export function usePageWrite(table: PageTable) {
  const { me, pagesReady } = useOnCall();
  const { pageDirectory } = useData();
  const saving = useRef(false);
  const request = useRef<{ key: string; id: string; change: PageWrite } | null>(null);
  const [access, setAccess] = useState<{ actor: string; table: PageTable; issue: string | null }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    setAccess(undefined);
    if (!pagesReady) return;
    const controller = new AbortController();
    const update = (issue: string | null) => {
      if (!controller.signal.aborted) setAccess({ actor: me.id, table, issue });
    };
    void checkPageWriteAccess((kql) => getLiveClient().command(kql, controller.signal), table).then(
      () => update(null),
      (failure) => update(failure instanceof Error ? failure.message : `Cannot verify write access to ${table}. Refresh to retry.`),
    );
    return () => controller.abort();
  }, [me.id, pagesReady, table]);
  const checked = pagesReady && access?.actor === me.id && access.table === table;
  const canWrite = checked && !access.issue;
  const submit = async (change: PageWrite) => {
    if (saving.current) return;
    saving.current = true;
    setBusy(true);
    setError('');
    try {
      if (!canWrite || (change.kind === 'triggered') !== (table === 'OnCallPages')) throw new Error('Cannot verify page write access. Refresh before saving.');
      // Preserve the submitted revision and request ID across ambiguous failures and polling.
      const key = JSON.stringify([me.id, change.kind === 'triggered' ? change : { ...change, page: change.page.id }]);
      if (request.current?.key !== key) request.current = { key, id: crypto.randomUUID(), change };
      const id = await savePage(getLiveClient(), me.id, request.current.change, request.current.id);
      request.current = null;
      pageDirectory.refresh();
      return id;
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Page save failed. Refresh and review the page before retrying.');
    } finally {
      saving.current = false;
      setBusy(false);
    }
  };
  return { submit, busy, canWrite, checking: !checked, error: access?.issue || error };
}
