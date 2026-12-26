import { useEffect, useState } from 'react';
import { SERVICES } from '@oncall';
import { formatStamp, getLiveClient } from '@telemetry';
import { analyzeTraceSeries, MAX_ANALYSIS_AGE, MIN_TRAINING_BUCKETS, RECOMMENDATIONS_KQL } from './alertRecommendations';
import { useData, useOnCall } from './oncall';

export function useTraceAnalysis() {
  const { liveConfigured, mode, needsConnect } = useData();
  const { me, now } = useOnCall();
  const [analysis, setAnalysis] = useState<ReturnType<typeof analyzeTraceSeries>>();
  const [failure, setFailure] = useState<string>();
  const [revision, setRevision] = useState(0);
  const available = liveConfigured && mode === 'live' && !needsConnect;

  useEffect(() => {
    if (!available) return;
    const controller = new AbortController();
    setAnalysis(undefined);
    setFailure(undefined);
    async function load() {
      try {
        const rows = await getLiveClient().query(RECOMMENDATIONS_KQL, controller.signal);
        if (!controller.signal.aborted) setAnalysis(analyzeTraceSeries(rows, Date.now()));
      } catch (error) {
        if (!controller.signal.aborted) {
          setFailure(error instanceof Error ? error.message : 'Unable to analyze OTELTraces. Check Eventhouse access and try again.');
        }
      }
    }
    void load();
    return () => controller.abort();
  }, [available, me.id, revision]);

  const error = !available ? 'Connect live Eventhouse data to analyze OTELTraces. Snapshots are not used.'
    : analysis && now - analysis.asOf > MAX_ANALYSIS_AGE ? 'The analysis has expired. Analyze again for current recommendations.'
      : failure;
  const busy = !error && !analysis;
  const status = !analysis ? 'Checking errors, p95 latency and request rates...'
    : !analysis.evaluated ? `Not enough recent OTELTraces data. Each signal needs at least ${MIN_TRAINING_BUCKETS} earlier five-minute samples and one in the last hour. Errors and latency require 40 requests per sample. Supported services: ${SERVICES.join(', ')}.`
      : `Checked ${analysis.evaluated} service signal${analysis.evaluated === 1 ? '' : 's'} through ${formatStamp(new Date(analysis.asOf).toISOString(), false)} UTC.`;
  return { available, busy, error, status, analysis: error ? undefined : analysis, refresh: () => setRevision((value) => value + 1) };
}
