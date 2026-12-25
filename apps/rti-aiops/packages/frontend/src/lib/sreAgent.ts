import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { getLiveClient, type TelemetryState } from '@telemetry';
import type { InvestigationContext, InvestigationRecord, SreRequest, SreResponse, SreStatus } from '../../../functions/src/sre-contract.ts';
import { rayfinClient } from './rayfin';
import { LEDGER_TABLE, ledgerQuery, parseLedgerRows } from './sreLedger';
import { describeResponse, type Notice } from './sreNotice';

/** The browser could not learn the function's answer, so the server may or may not have acted. */
export class SreCallError extends Error {
  constructor(message: string, readonly outcomeUnknown: boolean) {
    super(message);
    this.name = 'SreCallError';
  }
}

export async function callSre(request: SreRequest): Promise<SreResponse> {
  if (!rayfinClient) throw new SreCallError('Rayfin is not configured for this deployment.', false);
  if (!rayfinClient.auth.getSession()?.isAuthenticated) throw new SreCallError('Sign in to Fabric before using the SRE Agent.', false);
  let output: unknown;
  try {
    output = await rayfinClient.functions.sreAgent.invoke({ request: JSON.stringify(request) }, { timeoutMs: 90_000 });
  } catch {
    throw new SreCallError('The SRE Agent function did not answer. The request may still have been processed.', request.operation !== 'status' && request.operation !== 'dataAgentLink');
  }
  let result: unknown = output;
  if (typeof output === 'string') {
    try {
      result = JSON.parse(output);
    } catch {
      result = null;
    }
  }
  if (!result || typeof result !== 'object' || typeof (result as { ok?: unknown }).ok !== 'boolean') {
    throw new SreCallError('The SRE Agent function returned an unexpected response.', request.operation !== 'status' && request.operation !== 'dataAgentLink');
  }
  return result as SreResponse;
}

export const investigate = (context: InvestigationContext, confirmAttempt?: number) => callSre({ operation: 'investigate', context, ...(confirmAttempt === undefined ? {} : { confirmAttempt }) });
export const refreshInvestigation = (investigationId: string) => callSre({ operation: 'refresh', investigationId });
export const linkThread = (investigationId: string, threadId: string) => callSre({ operation: 'record', investigationId, threadId });

/** Function status. Asks only when the signed-in session exists. */
export function useSreStatus(enabled: boolean) {
  const [status, setStatus] = useState<SreStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const generation = useRef(0);
  const refresh = useCallback(async () => {
    const current = ++generation.current;
    if (!enabled) {
      setStatus(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const response = await callSre({ operation: 'status' });
      if (current !== generation.current) return;
      if (response.ok && response.operation === 'status') {
        setStatus(response.status);
        setError(null);
      } else {
        setStatus(null);
        setError(response.ok ? 'Unexpected status response.' : response.message);
      }
    } catch (failure) {
      if (current === generation.current) {
        setStatus(null);
        setError(failure instanceof Error ? failure.message : 'The SRE Agent status could not be read.');
      }
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, [enabled]);
  useEffect(() => {
    void refresh();
    return () => { generation.current++; };
  }, [refresh]);
  return { status, error, loading, refresh };
}

export type LedgerView =
  | { state: 'disabled' }
  | { state: 'loading'; records: InvestigationRecord[] }
  | { state: 'ready'; records: InvestigationRecord[] }
  | { state: 'schema'; records: InvestigationRecord[] }
  | { state: 'error'; message: string; records: InvestigationRecord[] };

/** Reads the ledger as the signed-in viewer. Writes only ever happen in the function. */
export function useSreLedger(telemetry: TelemetryState, filter?: { pageId: number; triggeredAt: number }, pollMs = 0) {
  const available = telemetry.liveConfigured && telemetry.mode === 'live' && !telemetry.needsConnect;
  const [view, setView] = useState<LedgerView>({ state: 'disabled' });
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const key = filter ? `${filter.pageId}:${filter.triggeredAt}` : 'all';
  const kql = useMemo(() => ledgerQuery(filter), [key]);

  useEffect(() => {
    if (!available) {
      setView({ state: 'disabled' });
      return;
    }
    const controller = new AbortController();
    const client = getLiveClient();
    const load = async () => {
      setView((current) => ({ state: 'loading', records: current.state === 'disabled' ? [] : current.records }));
      try {
        const rows = await client.query(kql, controller.signal);
        if (controller.signal.aborted) return;
        const records = parseLedgerRows(rows);
        setView(records ? { state: 'ready', records } : { state: 'schema', records: [] });
      } catch (failure) {
        if (controller.signal.aborted) return;
        const detail = failure instanceof Error && /HTTP 400/.test(failure.message)
          ? `The ${LEDGER_TABLE} table could not be read. Apply fabric/sre-agent.kql to the AIops database, then refresh.`
          : failure instanceof Error ? failure.message : 'The investigation ledger could not be read.';
        setView((current) => ({ state: 'error', message: detail, records: current.state === 'disabled' ? [] : current.records }));
      }
    };
    void load();
    const timer = pollMs > 0 ? window.setInterval(() => { if (document.visibilityState === 'visible') void load(); }, pollMs) : 0;
    return () => { controller.abort(); if (timer) window.clearInterval(timer); };
  }, [available, kql, revision, pollMs]);

  return { view, refresh };
}

/** One in-flight SRE request at a time, so a double click can never send two. */
export function useSreActions(onChanged: () => void) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const inFlight = useRef(false);
  const run = useCallback(async (action: () => Promise<SreResponse>): Promise<Notice | null> => {
    if (inFlight.current) return null;
    inFlight.current = true;
    setBusy(true);
    try {
      const next = describeResponse(await action());
      setNotice(next);
      return next;
    } catch (failure) {
      const unknown = failure instanceof SreCallError && failure.outcomeUnknown;
      const message = failure instanceof Error ? failure.message : 'The SRE Agent request failed.';
      const next: Notice = { tone: unknown ? 'warning' : 'danger', text: unknown ? `${message} Refresh the ledger before trying again; nothing is retried automatically.` : message };
      setNotice(next);
      return next;
    } finally {
      inFlight.current = false;
      setBusy(false);
      onChanged();
    }
  }, [onChanged]);
  return {
    busy, notice, clear: useCallback(() => setNotice(null), []),
    start: (context: InvestigationContext, confirmAttempt?: number) => run(() => investigate(context, confirmAttempt)),
    refresh: (investigationId: string) => run(() => refreshInvestigation(investigationId)),
    link: (investigationId: string, threadId: string) => run(() => linkThread(investigationId, threadId)),
  };
}