import { useEffect, useState } from 'react';
import { RefreshCw, Sparkles } from 'lucide-react';
import { DISPLAY_UNIT, SERVICES } from '@oncall';
import { formatStamp, getLiveClient } from '@telemetry';
import { LiveAlertsConnection } from '../components/live-alerts';
import { Button, Card, Crumbs, LinkButton, ViewHeader } from '../components/ui';
import { analyzeTraceSeries, MIN_TRAINING_BUCKETS, RECOMMENDATIONS_KQL, relatedAlert, type Recommendation } from '../lib/alertRecommendations';
import { SIGNAL_LABEL } from '../lib/fabric';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';
import { RuleBuilder } from './RuleBuilder';

type Analysis = ReturnType<typeof analyzeTraceSeries>;

export function RuleRecommendations() {
  const { liveConfigured, mode, needsConnect } = useData();
  const { liveAlerts, model, me } = useOnCall();
  const [analysis, setAnalysis] = useState<Analysis>();
  const [error, setError] = useState<string>();
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<Recommendation>();
  const available = liveConfigured && mode === 'live' && !needsConnect;
  const canCompare = liveAlerts.connected && liveAlerts.listed && !liveAlerts.loading && !liveAlerts.error;
  const busy = available && !analysis && !error;

  useEffect(() => {
    if (!available) return;
    const controller = new AbortController();
    setAnalysis(undefined);
    setError(undefined);
    async function load() {
      try {
        const rows = await getLiveClient().query(RECOMMENDATIONS_KQL, controller.signal);
        if (!controller.signal.aborted) setAnalysis(analyzeTraceSeries(rows, Date.now()));
      } catch (failure) {
        if (!controller.signal.aborted) {
          setError(failure instanceof Error ? failure.message : 'Unable to analyze OTELTraces. Check Eventhouse access and try again.');
        }
      }
    }
    void load();
    return () => controller.abort();
  }, [available, me.id, revision]);

  if (selected && available) {
    return <RuleBuilder recommendation={selected} onCancel={() => setSelected(undefined)} />;
  }
  return (
    <>
      <Crumbs items={[{ label: 'Settings', to: paths.settings() }, { label: 'Activator recommendations' }]} />
      <ViewHeader eyebrow="Activator · OTELTraces" title="AI-recommended alerts" actions={(
        <Button icon={<RefreshCw size={14} aria-hidden />} disabled={!available || busy} onClick={() => {
          setRevision((version) => version + 1);
          if (liveAlerts.connected) void liveAlerts.refresh();
        }}>Analyze again</Button>
      )}>
        Eventhouse checks the last 24 hours of server spans. A nearest-neighbor model in this tab checks the last hour against earlier five-minute samples.
        Only signals flagged by both are shown. No alerts or messages are sent by this analysis.
      </ViewHeader>
      <LiveAlertsConnection />
      <Card title="Alert recommendations" icon={Sparkles}
        subtitle="Compare with this app's running and stopped Fabric rules before creating a new one.">
        {!available ? <p role="alert">Connect live Eventhouse data to analyze OTELTraces. Snapshots are not used.</p>
          : error ? <p role="alert" className="field__error">{error}</p>
            : busy ? <p role="status" aria-busy="true">Checking errors, p95 latency and request rates...</p>
              : analysis && (
                <>
                  {!analysis.evaluated ? (
                    <p role="status">Not enough recent OTELTraces data. Each signal needs at least {MIN_TRAINING_BUCKETS} earlier five-minute samples and one in the last hour.
                      {' '}Errors and latency require 40 requests per sample. Supported services: {SERVICES.join(', ')}.</p>
                  ) : (
                    <p role="status">
                      Checked {analysis.evaluated} service signals through {formatStamp(new Date(analysis.asOf).toISOString(), false)} UTC.
                      {!analysis.recommendations.length && ' Neither a new rule nor a change is suggested. This does not establish service health.'}
                    </p>
                  )}
                  {analysis.recommendations.length > 0 && !canCompare && (
                    <p className="muted">Sign in and load Fabric rules to check for related alerts and review drafts.</p>
                  )}
                  {analysis.recommendations.map((item) => {
                    const existing = canCompare && relatedAlert(liveAlerts.rules, item);
                    const unit = DISPLAY_UNIT[item.signal];
                    return (
                      <div key={`${item.service}-${item.signal}-${item.comparison}`} className="proposal">
                        <div>
                          <strong>{item.service}: {SIGNAL_LABEL[item.signal]} at or {item.comparison} {item.alert} {unit} over 5 min</strong>
                          <p>Observed {item.observed} {unit} vs. {Number(item.expected.toFixed(2))} {unit} expected at {formatStamp(new Date(item.time).toISOString(), false)} UTC.
                            {' '}Local model trained on {item.trainingSize} samples.</p>
                          {existing && <p>Related {existing.authored?.enabled ? 'running' : 'stopped'} alert: {existing.name}. Review its window and threshold.</p>}
                        </div>
                        {existing ? <LinkButton href={href(paths.rule(existing.id))}>Review existing alert</LinkButton>
                          : !model.teams.length ? <LinkButton href={href(paths.teamSetup())}>Set up a team</LinkButton>
                            : <Button variant="primary" disabled={!canCompare} onClick={() => { setSelected(item); window.scrollTo(0, 0); }}>Review draft</Button>}
                      </div>
                    );
                  })}
                </>
              )}
        <p className="small"><a href={href(paths.ruleNew())}>Create an alert manually</a></p>
      </Card>
    </>
  );
}
