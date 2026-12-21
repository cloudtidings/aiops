import { useCallback, useEffect, useState } from 'react';
import { getLiveClient, type TelemetryState } from '@telemetry';
import { registerRoster, rosterUser, ROSTER_QUERY_KQL, type Roster } from '@oncall';

export function useRoster(telemetry: TelemetryState) {
  const [roster, setRoster] = useState<Roster | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const available = telemetry.liveConfigured && telemetry.mode === 'live' && !telemetry.needsConnect;

  useEffect(() => {
    setRoster(null);
    setError(null);
    if (!available) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    const client = getLiveClient();
    let currentUserId: string | null = null;
    let pending = false;
    const load = async () => {
      if (pending) return;
      pending = true;
      setLoading(true);
      try {
        const request = {
          query: (kql: string) => client.query(kql, controller.signal),
          command: (kql: string) => client.command(kql, controller.signal),
        };
        const next = currentUserId
          ? { currentUserId, users: (await request.query(ROSTER_QUERY_KQL)).map(rosterUser) }
          : await registerRoster(request, Intl.DateTimeFormat().resolvedOptions().timeZone);
        if (!next.users.some((user) => user.id === next.currentUserId)) throw new Error('Your profile is missing from OnCallRoster. Refresh to register again.');
        if (!controller.signal.aborted) {
          currentUserId = next.currentUserId;
          setRoster(next);
          setError(null);
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setRoster(null);
          setError(error instanceof Error ? error.message : 'OnCallRoster could not be loaded. Refresh to retry.');
        }
      } finally {
        pending = false;
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void load(); }, 30_000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [available, revision]);

  return { roster: available ? roster : null, error, loading, refresh };
}
