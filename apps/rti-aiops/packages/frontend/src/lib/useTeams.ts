import { useMemo } from 'react';
import type { TelemetryState } from '@telemetry';
import { loadTeams, teamFromRecord } from '@oncall';
import { useDirectory } from './useDirectory';

export function useTeams(telemetry: TelemetryState) {
  const directory = useDirectory(telemetry, loadTeams);
  const teams = useMemo(() => directory.records.map(teamFromRecord), [directory.records]);
  return { ...directory, teams };
}
