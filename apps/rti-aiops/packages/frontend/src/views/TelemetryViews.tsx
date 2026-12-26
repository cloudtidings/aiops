import { useEffect, useMemo, useState } from 'react';
import { MessagesSquare, RefreshCw, Workflow } from 'lucide-react';
import { formatStamp } from '@telemetry';
import type { AgentLink } from '../../../functions/src/sre-contract.ts';
import { WorkloadPanels } from '../components/SourcePanel';
import { AgentRow } from '../components/sre';
import { Analysis, LogConversation } from '../components/TelemetryPanels';
import { Button, Card, EmptyState, ViewHeader } from '../components/ui';
import { sourcePanels } from '../lib/evidence';
import { liveLogs, liveProposals, sharedTrace } from '../lib/insights';
import { useData, useOnCall } from '../lib/oncall';
import { href, navigate, paths } from '../lib/router';
import { callSre } from '../lib/sreAgent';

function NativeDataAgent() {
  const { liveAlerts } = useOnCall();
  const { configured, connected } = liveAlerts;
  const [link, setLink] = useState<AgentLink>();
  const [error, setError] = useState<string>();
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!connected) return;
    let active = true;
    setLink(undefined);
    setError(undefined);
    async function lookup() {
      try {
        const result = await callSre({ operation: 'dataAgentLink' });
        if (!result.ok) throw new Error(result.message);
        if (result.operation !== 'dataAgentLink' || !result.link) throw new Error('Unexpected Data Agent response.');
        if (active) setLink(result.link);
      } catch (failure) {
        if (active) setError(failure instanceof Error ? failure.message : 'Could not find the Data Agent in Fabric.');
      }
    }
    void lookup();
    return () => { active = false; };
  }, [connected, revision]);

  return (
    <Card title="Fabric Data Agent" icon={Workflow} subtitle="Open the native agent in Fabric to ask questions beyond the loaded logs.">
      {!configured ? <p>Deploy with Rayfin to look up the workspace agent.</p>
        : !connected ? (
          <>
            {liveAlerts.error && <p role="alert" className="field__error">{liveAlerts.error}</p>}
            <Button disabled={liveAlerts.loading} onClick={() => void liveAlerts.connect()}>Sign in to Fabric</Button>
          </>
        ) : link ? (
          <ul className="sre-checks">
            <AgentRow title="Data Agent" link={link} description="Local questions and log entries are not forwarded." />
          </ul>
        ) : error ? <p role="alert" className="field__error">{error}</p>
          : <p role="status">Looking up the workspace agent...</p>}
      {connected && (error || (link && link.state !== 'found')) && (
        <Button onClick={() => setRevision((value) => value + 1)}>Retry lookup</Button>
      )}
    </Card>
  );
}

export function TelemetryViews({ page }: { page: 'telemetry' | 'dataAgent' }) {
  const { bundle, mode, needsConnect, error, loading, refresh } = useData();
  const { model, liveAlerts } = useOnCall();
  const [analyzed, setAnalyzed] = useState(false);
  const [questions, setQuestions] = useState<string[]>([]);
  const logs = useMemo(() => bundle ? liveLogs(bundle) : [], [bundle]);
  const trace = useMemo(() => sharedTrace(logs), [logs]);
  const panels = useMemo(() => bundle && sourcePanels(bundle), [bundle]);
  const proposals = useMemo(() => analyzed && bundle && !error ? liveProposals(model, bundle) : null, [analyzed, model, bundle, error]);

  function ask(question: string) {
    if (!question.trim()) return;
    setQuestions((previous) => [...previous.slice(-7), question.trim()]);
    navigate(paths.dataAgent());
  }

  if (mode !== 'live' || needsConnect || bundle?.source !== 'live') {
    return <EmptyState title="Connect live Eventhouse data">These views do not use snapshot or preview data.</EmptyState>;
  }
  return (
    <>
      <ViewHeader eyebrow="Real-Time Intelligence" title={page === 'telemetry' ? 'Telemetry overview' : 'Data Agent'}
        actions={<Button disabled={loading} icon={<RefreshCw size={14} aria-hidden />} onClick={refresh}>Refresh telemetry</Button>}>
        {bundle.windowMinutes}-minute window ending {formatStamp(bundle.generatedAt, false)} UTC.
        {page === 'dataAgent' ? ` ${logs.length.toLocaleString()} logs loaded.`
          : panels?.mirror ? ' Each source counts its own requests. Monitor history counts matches once, preferring OpenTelemetry.'
            : ' OpenTelemetry only. The Azure Monitor mirror was not queried.'}
      </ViewHeader>
      {error && <p role="alert" className="field__error">Showing the last available telemetry. {error}</p>}
      {page === 'dataAgent' ? (
        <LogConversation logs={logs} questions={questions} ask={ask} clear={() => setQuestions([])}
          nativeLink={<NativeDataAgent key={liveAlerts.email} />} />
      ) : panels ? (
        <>
          {!error && (model.monitorStatus.length
            ? <Analysis proposals={proposals} analyze={() => setAnalyzed(true)} />
            : <p>No active alert thresholds loaded. <a href={href(paths.rules())}>Connect to Fabric and check saved rules</a> or <a href={href(paths.ruleRecommendations())}>analyze OTELTraces for recommendations</a>.</p>)}
          <WorkloadPanels panels={panels} />
          {trace && (
            <Card icon={Workflow} title={`Shared trace ${trace.slice(0, 8)}`} subtitle="This trace ID appears in both OpenTelemetry and mirrored logs."
              actions={<Button icon={<MessagesSquare size={16} aria-hidden />} onClick={() => ask(`What happened on trace ${trace}?`)}>Trace in Data Agent</Button>}>
              {null}
            </Card>
          )}
        </>
      ) : <EmptyState title="No workload inputs">Refresh telemetry to load per-source request data.</EmptyState>}
    </>
  );
}
