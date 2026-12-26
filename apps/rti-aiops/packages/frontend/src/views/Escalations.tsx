import { useState } from 'react';
import { CalendarClock, CircleAlert, Plus, Users, Workflow } from 'lucide-react';
import { DAY } from '@oncall';
import { NewPageDialog } from '../components/dialogs';
import { targetSummary } from '../components/flow';
import { PageAvailability, PageTable } from '../components/oncall';
import { Card, Command, CommandBar, Crumbs, EmptyState, ViewHeader } from '../components/ui';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';

export function EscalationsList() {
  const { model, lk, now, pagesReady } = useOnCall();
  const { policyDirectory } = useData();
  return (
    <>
      <ViewHeader eyebrow="OnCallEscalationPolicies table" title="Escalations">
        Real saved policy configuration and ordered steps. External Power Automate execution is not deployed by this app.
      </ViewHeader>
      <CommandBar label="Escalation commands">
        <Command icon={Plus} label="Create / edit policies" primary href={href(paths.policySetup())} />
      </CommandBar>
      {policyDirectory.error && <p role="alert" className="field__error">{policyDirectory.error}</p>}
      {!pagesReady && <PageAvailability />}
      {!policyDirectory.loading && !policyDirectory.error && !model.policies.length && <p className="muted">{policyDirectory.initialized ? 'No escalation policies have been saved.' : 'The policy table is not initialized. Open policy setup to initialize it.'}</p>}
      <Card flush>
        <div className="table-wrap">
          <table className="table table--cards">
            <caption className="sr-only">Escalation policies</caption>
            <thead>
              <tr>
                <th scope="col">Policy</th>
                <th scope="col">Edit</th>
                <th scope="col">Team</th>
                <th scope="col">Steps</th>
                <th scope="col" className="num">
                  Pages, 7 days
                </th>
              </tr>
            </thead>
            <tbody>
              {model.policies.map((policy) => {
                const team = lk.teams.get(policy.teamId);
                const used = model.pages.filter((page) => page.policyId === policy.id && page.triggeredAt >= now - 7 * DAY).length;
                return (
                  <tr key={policy.id}>
                    <td data-label="Policy">
                      <a href={href(paths.escalation(policy.id))} className="strong-link">
                        {policy.name}
                      </a>
                      <span className="cell-sub">Saved configuration</span>
                    </td>
                    <td data-label="Edit"><a href={href(paths.policySetup(policy.id))}>Edit policy</a></td>
                    <td data-label="Team">
                      <a href={href(paths.team(policy.teamId))} className="team-chip">
                        <span className="team-chip__dot" style={{ background: team?.color }} aria-hidden />
                        {team?.name}
                      </a>
                    </td>
                    <td data-label="Steps">
                      <ol className="mini-steps mini-steps--inline">
                        {policy.steps.map((step, index) => (
                          <li key={step.id}>
                            <span className="mini-steps__n">{index + 1}</span>
                            <span>
                              {targetSummary(step, lk)} <span className="muted">· {step.escalateAfterMinutes} min</span>
                            </span>
                          </li>
                        ))}
                      </ol>
                      <span className="cell-sub">
                        Repeat {policy.repeat}×, then {policy.resolveAfterExhausted ? 'resolve' : 'stay open'}
                      </span>
                    </td>
                    <td data-label="Pages, 7 days" className="num">
                      {pagesReady ? used : 'Unavailable'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>
      <Card title="Policy configuration and execution" icon={Workflow}>
        <p>Counts include only pages that record this policy ID. Saving a policy does not create flows, send notifications or change native Activator actions.</p>
      </Card>
    </>
  );
}

export function EscalationDetail({ id }: { id: string }) {
  const { model, lk, pagesReady } = useOnCall();
  const [creating, setCreating] = useState(false);
  const policy = lk.policies.get(id);
  if (!policy) {
    return (
      <>
        <Crumbs items={[{ label: 'Escalations', to: paths.escalations() }, { label: id }]} />
        <EmptyState icon={Workflow} title={`Escalation policy ${id} is not loaded`}>
          <a href={href(paths.escalations())}>Back to escalations</a>
        </EmptyState>
      </>
    );
  }
  const team = lk.teams.get(policy.teamId);
  const pages = model.pages.filter((page) => page.policyId === policy.id);

  return (
    <>
      <Crumbs items={[{ label: 'Escalations', to: paths.escalations() }, { label: policy.name }]} />
      <ViewHeader eyebrow="Saved escalation policy · configuration only" title={policy.name}>
        {policy.steps.length} steps, repeats {policy.repeat} time{policy.repeat === 1 ? '' : 's'}, {policy.resolveAfterExhausted ? 'resolves the page when exhausted' : 'leaves the page open when exhausted'}.
      </ViewHeader>
      <CommandBar label="Escalation commands">
        <Command icon={Workflow} label="Edit policy" primary href={href(paths.policySetup(policy.id))} />
        <Command icon={Plus} label="New team page" disabled={!team || !pagesReady} onClick={() => setCreating(true)} />
        <Command icon={Users} label="Team" href={href(paths.team(policy.teamId))} />
        <Command icon={CalendarClock} label="Schedules" href={href(paths.schedules())} />
      </CommandBar>

      <div className="grid grid--main">
        <Card title="Configured steps" icon={Workflow} subtitle="Creating a team page does not run the policy or send notifications.">
          <ol className="mini-steps">
            {policy.steps.map((step, index) => (
              <li key={step.id}>
                <span className="mini-steps__n">{index + 1}</span>
                <span>{targetSummary(step, lk)} · {step.assignment} · wait {step.escalateAfterMinutes} min</span>
              </li>
            ))}
          </ol>
        </Card>
        <Card title="Pages referencing this policy" subtitle="Last 30 days" icon={CircleAlert} flush>
          <PageTable pages={pages} caption="Pages referencing this policy" empty="No pages reference this policy in the last 30 days" />
        </Card>
      </div>
      {creating && <NewPageDialog teamId={policy.teamId} onClose={() => setCreating(false)} />}
    </>
  );
}
