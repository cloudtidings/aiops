import { useCallback, useEffect, useMemo, useState } from 'react';
import { getLiveClient, type TelemetryState } from '@telemetry';
import type { RosterClient } from '@oncall';

export function useDirectory<T>(telemetry: TelemetryState, loader: (client: RosterClient) => Promise<{ initialized: boolean; records: T[] }>) {
  const [records, setRecords] = useState<T[]>([]);
  const [initialized, setInitialized] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => {
    setLoading(true);
    setInitialized(false);
    setRevision((value) => value + 1);
  }, []);
  const available = telemetry.liveConfigured && telemetry.mode === 'live' && !telemetry.needsConnect;
  useEffect(() => {
    if (!available) {
      setRecords([]);
      setInitialized(false);
      setLoading(false);
      setError(null);
      return;
    }
    const controller = new AbortController();
    const client = getLiveClient();
    let pending = false;
    const load = async () => {
      if (pending) return;
      pending = true;
      setLoading(true);
      try {
        const result = await loader({
          query: (kql) => client.query(kql, controller.signal),
          command: (kql) => client.command(kql, controller.signal),
        });
        if (!controller.signal.aborted) {
          setRecords(result.records);
          setInitialized(result.initialized);
          setError(null);
        }
      } catch (error) {
        if (!controller.signal.aborted) setError(error instanceof Error ? error.message : 'Eventhouse configuration could not be loaded. Refresh and retry.');
      } finally {
        pending = false;
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void load(); }, 30_000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [available, revision, loader]);
  const visibleRecords = useMemo(() => available && initialized && !error ? records : [], [available, initialized, error, records]);
  return { records: visibleRecords, initialized, loading, error, refresh };
}
