import { createRoot } from 'react-dom/client';
import { buildBundle } from '../../../../telemetry/bundle.mjs';
import { telemetryOverview } from '../src/lib/evidence';
import { SignalTimeline, SourceCoverage } from '../src/components/SourcePanel';
import '../src/styles/tokens.css';
import '../src/styles/app.css';

const t = (minute: number) => `2026-11-04T08:0${minute}:00.000Z`;
const bundle = buildBundle({
  generatedAt: t(5), windowMinutes: 60, combined: true, spans: [],
  requestSummaries: ['OTELTraces', 'AppRequests'].map(source => ({
    t: t(1), source, service: 'test', requests: 10, errors: 1, p95: 30,
  })),
  logs: ['OTELLogs', 'ContainerLogV2'].map((source, i) => ({
    ts: t(3 + i), source, severity: 'WARN', service: 'test', body: 'Test message ' + 'long'.repeat(150),
  })),
  metrics: [{ t: t(2), name: 'duration', service: 'test', avgValue: 10, unit: 'ms' }],
});
const inventory = {
  state: 'ready',
  registered: ['AppRequests', 'ContainerLogV2', 'InsightsMetrics', 'AppMetrics', 'Heartbeat', 'Other_CL'],
  failed: ['AppMetrics'],
  samples: [
    { source: 'InsightsMetrics', t: t(3), service: 'test', signal: 'CPU', metricRecords: 45 },
    { source: 'Other_CL', t: t(0), service: 'test', signal: 'Other record' },
  ],
};
const overview = telemetryOverview({
  ...bundle, mirrorInventory: inventory,
  signalCounts: [
    { source: 'OTELTraces', t: t(1), records: 10, errors: 1, synthetic: 10 },
    { source: 'OTELLogs', t: t(3), records: 120000, errors: 0, unclassified: 1 },
    { source: 'ContainerLogV2', t: t(4), records: 80, errors: 1, unclassified: 3 },
    { source: 'OTELMetrics', t: t(2), records: 1200 },
  ],
});
createRoot(document.querySelector('#root')!).render(<>
  <h1>Local component check - test records</h1>
  <SourceCoverage overview={overview!} />
  <SignalTimeline overview={overview!} />
</>);
