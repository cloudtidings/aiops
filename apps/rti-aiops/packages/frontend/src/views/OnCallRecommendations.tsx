import { useState } from 'react';
import { Bell, RefreshCw, Workflow } from 'lucide-react';
import type { EscalationPolicy } from '@oncall';
import { NewPageDialog } from '../components/dialogs';
import { targetSummary } from '../components/flow';
import { PageAvailability } from '../components/oncall';
import { Button, Card, Crumbs, LinkButton, UrgencyBadge, ViewHeader } from '../components/ui';
import { useData, useOnCall } from '../lib/oncall';
import { recommendOnCall, type PageRecommendation } from '../lib/onCallRecommendations';
import { href, paths } from '../lib/router';
import { useTraceAnalysis } from '../lib/useTraceAnalysis';
import { PolicyEditor } from './PolicySetup';

export function OnCallRecommendations() {
  const { model, lk, now, pagesReady } = useOnCall();
  const { pageDirectory, teamDirectory, policyDirectory, scheduleDirectory } = useData();
  const { available, busy, error, status, analysis, refresh } = useTraceAnalysis();
  const [page, setPage] = useState<PageRecommendation>();
  const [policy, setPolicy] = useState<EscalationPolicy>();
  const teamsReady = teamDirectory.initialized && !teamDirectory.error && model.teams.length > 0;
  const results = analysis?.recommendations.length ? recommendOnCall(analysis.recommendations, model, now) : null;

  if (policy) return <PolicyEditor recommendation={{ draft: policy, onClose: () => setPolicy(undefined) }} />;

  return (
    <>
      <Crumbs items={[{ label: 'Settings', to: paths.settings() }, { label: 'On-call recommendations' }]} />
      <ViewHeader eyebrow="On-call · OTELTraces" title="AI-recommended pages and escalations" actions={(
        <Button disabled={!available || busy} icon={<RefreshCw size={14} aria-hidden />} onClick={() => {
          refresh();
          pageDirectory.refresh();
          teamDirectory.refresh();
          policyDirectory.refresh();
          scheduleDirectory.refresh();
        }}>Analyze again</Button>
      )}>
        Eventhouse and a local nearest-neighbor model compare the last hour with the previous 23 hours.
        Review changes flagged by both before acting. Analysis never creates records or sends notifications.
      </ViewHeader>
      {error ? <p role="alert" className="field__error">{error}</p> : (
        <p role="status" aria-busy={busy}>{status}
          {analysis && analysis.evaluated > 0 && !results && ' No anomalies matched both checks. No pages or policies suggested. This does not establish service health.'}
        </p>
      )}
      {results && (
        <div className="grid grid--split">
          <Card title="Pages" icon={Bell} subtitle="One manual page per service. Check whether the issue is still active.">
            {!pagesReady && <PageAvailability />}
            {!teamsReady && <p><a href={href(paths.teamSetup())}>Check saved teams</a> before creating pages.</p>}
            {results.pages.map((item) => (
              <article className="oncall-recommendation" key={item.service}>
                <strong>{item.title}</strong>
                <p className="small muted">{item.description}</p>
                {pagesReady && (item.existing ? (
                  <LinkButton size="sm" href={href(paths.page(item.existing.id))}>Review {item.existing.status} page #{item.existing.id}</LinkButton>
                ) : teamsReady && (
                  <>
                    <div><UrgencyBadge urgency={item.urgency} /> {item.team?.name ?? 'No unique owner. Choose a team in the draft.'}</div>
                    <Button size="sm" variant="primary" onClick={() => setPage(item)}>Review page</Button>
                  </>
                ))}
              </article>
            ))}
          </Card>
          <Card title="Escalations" icon={Workflow} subtitle="One policy per affected team. Saving a policy does not assign it or start a flow.">
            {policyDirectory.error || scheduleDirectory.error ? (
              <p role="alert">Cannot check existing policies or schedules. Resolve the configuration error above and analyze again.</p>
            ) : (policyDirectory.loading && !policyDirectory.initialized) || (scheduleDirectory.loading && !scheduleDirectory.initialized) ? (
              <p role="status">Checking policies and schedules...</p>
            ) : !policyDirectory.initialized ? (
              <p><a href={href(paths.policySetup())}>Initialize the policy table</a> to review escalation drafts.</p>
            ) : (
              <>
                {results.pages.some((item) => !item.team) && (
                  <p><a href={href(paths.teamSetup())}>Assign a unique owning team</a> to recommend a policy for each unassigned service.</p>
                )}
                {results.escalations.map(({ team, services, existing, draft }) => (
                  <article className="oncall-recommendation" key={team.id}>
                    <strong>{team.name} · {services.join(', ')}</strong>
                    {existing ? (
                      <>
                        <p>{team.escalationPolicyId ? 'Already assigned' : 'Saved but not assigned'}: <a href={href(paths.escalation(existing.id))}>{existing.name}</a></p>
                        {!team.escalationPolicyId && <LinkButton size="sm" href={href(paths.teamSetup())}>Link in team setup</LinkButton>}
                      </>
                    ) : draft ? (
                      <>
                        <p className="small muted">No saved policy. Suggested steps if nobody acknowledges:</p>
                        <ol className="mini-steps">
                          {draft.steps.map((step, index) => (
                            <li key={step.id}><span className="mini-steps__n">{index + 1}</span>
                              {targetSummary(step, lk)} · wait {step.escalateAfterMinutes} min
                            </li>
                          ))}
                        </ol>
                        <Button size="sm" variant="primary" onClick={() => { setPolicy(draft); window.scrollTo(0, 0); }}>Review policy</Button>
                      </>
                    ) : team.escalationPolicyId ? (
                      <p>The assigned policy is unavailable. <a href={href(paths.teamSetup())}>Check the team link</a>.</p>
                    ) : (
                      <p>No confirmed responders. <a href={href(paths.teamSetup())}>Check team members</a> or <a href={href(paths.scheduleSetup())}>configure a schedule</a>.</p>
                    )}
                  </article>
                ))}
              </>
            )}
          </Card>
        </div>
      )}
      {page && <NewPageDialog recommendation={page} onClose={() => setPage(undefined)} />}
    </>
  );
}
