import { useState } from 'react';
import { CalendarClock, CircleAlert, Plus, Users, Workflow } from 'lucide-react';
import { stepResponders } from '@oncall';
import { NewPageDialog } from '../components/dialogs';
import { EscalationFlow, targetSummary } from '../components/flow';
import { PageTable, PagingFlowSteps } from '../components/oncall';
import { AvatarStack, Card, CapabilityList, Command, CommandBar, Crumbs, Disclosure, EmptyState, ViewHeader } from '../components/ui';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';

export function EscalationsList() {
  const { model, lk, now } = useOnCall();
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
                <th scope="col">Preview: step 1 targets</th>
                <th scope="col" className="num">
                  Pages, 7 days
                </th>
              </tr>
            </thead>
            <tbody>
              {model.policies.map((policy) => {
                const team = lk.teams.get(policy.teamId);
                const first = stepResponders(policy.steps[0], now, 0, 0, lk).userIds;
                const used = model.pages.filter((page) => page.policyId === policy.id && page.triggeredAt >= now - 7 * 86_400_000).length;
                return (
                  <tr key={policy.id}>
                    <td data-label="Policy">
                      <a href={href(paths.escalation(policy.id))} className="strong-link">
                        {policy.name}
                      </a>
                      <span className="cell-sub">Saved configuration; flow execution simulated</span>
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
                    <td data-label="Step 1 now">
                      <AvatarStack users={first.map((userId) => lk.users.get(userId))} size={24} />
                    </td>
                    <td data-label="Pages, 7 days" className="num">
                      {used}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>
      <Card title="Policy configuration and execution" icon={Workflow}>
        <p>Policy records and steps are persisted in Eventhouse. Target resolution and page timelines remain simulations; saving a policy does not create flows, send notifications or change native Activator actions.</p>
      </Card>
    </>
  );
}

export function EscalationDetail({ id }: { id: string }) {
  const { model, lk, now } = useOnCall();
  const [creating, setCreating] = useState(false);
  const policy = lk.policies.get(id);
  if (!policy) {
    return (
      <>
        <Crumbs items={[{ label: 'Escalations', to: paths.escalations() }, { label: id }]} />
        <EmptyState icon={Workflow} title={`Escalation flow ${id} does not exist`}>
          <a href={href(paths.escalations())}>Back to escalations</a>
        </EmptyState>
      </>
    );
  }
  const team = lk.teams.get(policy.teamId);
  const pages = model.pages.filter((page) => page.policyId === policy.id);
  const live = pages.find((page) => page.status === 'triggered' && page.currentStep !== null);

  return (
    <>
      <Crumbs items={[{ label: 'Escalations', to: paths.escalations() }, { label: policy.name }]} />
      <ViewHeader eyebrow="Saved escalation policy · simulated execution" title={policy.name}>
        {policy.steps.length} steps, repeats {policy.repeat} time{policy.repeat === 1 ? '' : 's'}, {policy.resolveAfterExhausted ? 'resolves the page when exhausted' : 'leaves the page open when exhausted'}.
      </ViewHeader>
      <CommandBar label="Escalation commands">
        <Command icon={Workflow} label="Edit policy" primary href={href(paths.policySetup(policy.id))} />
        <Command icon={Plus} label={`Page ${team?.name ?? 'team'}`} disabled={!team} onClick={() => setCreating(true)} />
        <Command icon={Users} label="Team" href={href(paths.team(policy.teamId))} />
        <Command icon={CalendarClock} label="Schedules" href={href(paths.schedules())} />
      </CommandBar>

      <div className="grid grid--main">
        <Card title="Simulated escalation" icon={Workflow} subtitle={live ? `Highlighting the simulated run for page #${live.id}` : 'Preview targets resolved at the current time'}>
          <EscalationFlow policy={policy} lk={lk} now={now} currentStep={live?.currentStep} pageId={live?.id ?? 0} />
        </Card>
        <div className="stack">
          <Card title="Recent alerts that used it" icon={CircleAlert} flush actions={<a href={href(paths.pages(team?.name ?? ''))}>All</a>}>
            <ul className="mini-pages">
              {pages.slice(0, 8).map((page) => (
                <li key={page.id}>
                  <a href={href(paths.page(page.id))}>
                    <span className={`dot dot--${page.status}`} aria-hidden />
                    <span className="mini-pages__id">#{page.id}</span>
                    <span className="mini-pages__title">{page.title}</span>
                    <span className="sr-only">, {page.status}</span>
                  </a>
                </li>
              ))}
              {!pages.length && <li className="muted">No pages yet</li>}
            </ul>
          </Card>
          <Card title="Proposed external execution (not deployed)" icon={Workflow}>
            <CapabilityList ids={['escalation', 'assignment', 'repeat', 'ack-timeout']} />
            <Disclosure summary="The paging flow, step by step" icon={Workflow}>
              <PagingFlowSteps />
            </Disclosure>
          </Card>
        </div>
      </div>
      {live && (
        <Card title="Simulated run" icon={CircleAlert} flush>
          <PageTable pages={[live]} caption="Simulated run" />
        </Card>
      )}
      {creating && <NewPageDialog teamId={policy.teamId} onClose={() => setCreating(false)} />}
    </>
  );
}
