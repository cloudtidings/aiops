import { useState, type FormEvent } from 'react';
import { ArrowDown, ArrowUp, Database, Plus, Save, Trash2, Workflow } from 'lucide-react';
import { getLiveClient } from '@telemetry';
import { loadPolicies, POLICIES_SCHEMA_KQL, savePolicy, type EscalationPolicy, type EscalationStep, type TargetRef } from '@oncall';
import { Button, Card, CodeBlock, Crumbs, Disclosure, EmptyState, Field, LinkButton, ViewHeader } from '../components/ui';
import { useData, useOnCall } from '../lib/oncall';
import { href, navigate, paths } from '../lib/router';
import { useToast } from '../lib/toast';

const newStep = (): EscalationStep => ({ id: `step-${crypto.randomUUID()}`, escalateAfterMinutes: 10, assignment: 'notify-all', targets: [] });
const blank = (): EscalationPolicy => ({ id: '', name: '', teamId: '', steps: [newStep()], repeat: 0, resolveAfterExhausted: false });
const targetKey = (target: TargetRef) => `${target.kind}:${target.id}`;

export function PolicySetup({ id }: { id: string | null }) {
  const { policyDirectory } = useData();
  const policy = id ? policyDirectory.records.find((record) => record.id === id) : undefined;
  if (id && !policy) return <EmptyState title={policyDirectory.loading ? 'Loading policy' : 'Policy is unavailable'}>
    {policyDirectory.error ?? 'Select a saved policy or create one in policy setup.'} <a href={href(paths.policySetup())}>Open policy setup</a>
  </EmptyState>;
  return <PolicyEditor initial={policy} />;
}

export function PolicyEditor({ initial, recommendation }: {
  initial?: EscalationPolicy;
  recommendation?: { draft: EscalationPolicy; onClose: () => void };
}) {
  const { model } = useOnCall();
  const { policyDirectory, teamDirectory } = useData();
  const [form, setForm] = useState<EscalationPolicy>(() => initial ?? recommendation?.draft ?? blank());
  const [editing, setEditing] = useState(Boolean(initial));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const notify = useToast();
  const update = (patch: Partial<EscalationPolicy>) => setForm((value) => ({ ...value, ...patch }));
  const updateStep = (id: string, patch: Partial<EscalationStep>) => setForm((value) => ({
    ...value, steps: value.steps.map((step) => step.id === id ? { ...step, ...patch } : step),
  }));
  const moveStep = (index: number, direction: -1 | 1) => setForm((value) => {
    const steps = [...value.steps];
    const destination = index + direction;
    if (destination < 0 || destination >= steps.length) return value;
    [steps[index], steps[destination]] = [steps[destination], steps[index]];
    return { ...value, steps };
  });
  const targets: { target: TargetRef; label: string }[] = [
    ...model.users.map((user) => ({ target: { kind: 'user' as const, id: user.id }, label: `${user.name} (${user.email})` })),
    ...model.teams.map((team) => ({ target: { kind: 'team' as const, id: team.id }, label: `Team: ${team.name}` })),
    ...model.schedules.map((schedule) => ({ target: { kind: 'schedule' as const, id: schedule.id }, label: `Saved schedule: ${schedule.name}` })),
  ];
  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try { await operation(); policyDirectory.refresh(); }
    catch (error) { setError(error instanceof Error ? error.message : 'Fabric could not save the policy. Refresh and retry.'); }
    finally { setBusy(false); }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      if (teamDirectory.error) throw new Error('Resolve the team directory error before saving a policy.');
      if (recommendation && (model.teams.find((team) => team.id === form.teamId)?.escalationPolicyId
        || model.policies.some((policy) => policy.teamId === form.teamId))) {
        throw new Error('This team already has a policy. Return to recommendations and review it before creating another.');
      }
      const saved = await savePolicy(getLiveClient(), form, model, !editing);
      setForm(saved);
      setEditing(true);
      notify('Policy saved in Eventhouse', 'The policy and ordered steps were read back from OnCallEscalationPolicies. No external flow was deployed.');
      recommendation?.onClose();
    });
  };
  return <>
    <Crumbs items={[{ label: 'Escalations', to: paths.escalations() }, { label: 'Policy setup' }]} />
    <ViewHeader eyebrow="Eventhouse configuration" title={recommendation ? 'Review recommended escalation policy' : 'Set up escalation policies'}
      actions={recommendation && <Button disabled={busy} onClick={recommendation.onClose}>Back to recommendations</Button>}>
      Persisted configuration only. Saving policies does not deploy Power Automate flows, assign shifts, send notifications or change enabled Activator alerts.
    </ViewHeader>
    {(error || policyDirectory.error) && <p className="field__error" role="alert">{error ?? policyDirectory.error}</p>}
    {!recommendation && <Card title="Policy table" icon={Database}>
      <p>{policyDirectory.loading ? 'Checking Eventhouse...' : policyDirectory.initialized ? 'OnCallEscalationPolicies is available.' : 'Initialize OnCallEscalationPolicies before saving policies.'}</p>
      <p className="muted small">Initialization requires Database User/Admin. Saving requires database read access and Table Ingestor on OnCallEscalationPolicies. No roles are granted here.</p>
      <Button disabled={busy || policyDirectory.loading} onClick={() => void run(async () => {
        await getLiveClient().command(POLICIES_SCHEMA_KQL);
        if (!(await loadPolicies(getLiveClient())).initialized) throw new Error('Fabric has not confirmed the policy table. Refresh before retrying.');
        notify('Policy schema applied', 'No sample policies were inserted.');
      })}>Initialize / upgrade policy table</Button>
      <Disclosure summary="Policy table schema"><CodeBlock code={POLICIES_SCHEMA_KQL} title="Eventhouse management command" /></Disclosure>
    </Card>}
    <div className={recommendation ? 'stack' : 'grid grid--split'}>
      {!recommendation && <Card title="Saved policies" icon={Workflow}>
        <Button disabled={busy} onClick={() => { setForm(blank()); setEditing(false); setError(null); navigate(paths.policySetup()); }}>New policy</Button>
        <ul className="stack">
          {policyDirectory.records.map((policy) => <li key={policy.id}><LinkButton href={href(paths.policySetup(policy.id))}>{policy.name} ({policy.id})</LinkButton></li>)}
        </ul>
        {!policyDirectory.loading && !policyDirectory.records.length && <p className="muted">No saved policies. Fictional templates are not loaded in this app.</p>}
        <p className="muted small">Append-only revisions; the latest UpdatedAt wins. Coordinate concurrent edits. Policy deletion is not supported.</p>
      </Card>}
      <Card title={editing ? `Edit ${form.id}` : 'Create policy'}>
        {!model.teams.length && <p role="alert">Create a real team first in <a href={href(paths.teamSetup())}>team setup</a>, then return here.</p>}
        <form className="stack" onSubmit={submit}>
          <Field label="Policy ID" htmlFor="ps-id" hint="Stable lowercase ID using letters, numbers and hyphens; cannot change after creation.">
            <input id="ps-id" className="input" value={form.id} required maxLength={63} disabled={editing || busy} onChange={(event) => update({ id: event.target.value })} />
          </Field>
          <Field label="Policy name" htmlFor="ps-name">
            <input id="ps-name" className="input" value={form.name} required maxLength={80} disabled={busy} onChange={(event) => update({ name: event.target.value })} />
          </Field>
          <Field label="Owning team" htmlFor="ps-team">
            <select id="ps-team" className="select" value={form.teamId} required disabled={busy} onChange={(event) => update({ teamId: event.target.value })}>
              <option value="">Select a saved team</option>
              {form.teamId && !model.teams.some((team) => team.id === form.teamId) && <option value={form.teamId}>Unavailable team: {form.teamId}</option>}
              {model.teams.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
            </select>
          </Field>
          <Field label="Additional repeat cycles" htmlFor="ps-repeat" hint="0 runs the ordered steps once. Repeats are additional passes.">
            <input id="ps-repeat" className="input" type="number" min={0} max={2147483647} step={1} required value={form.repeat} disabled={busy} onChange={(event) => update({ repeat: Number(event.target.value) })} />
          </Field>
          <label><input type="checkbox" checked={form.resolveAfterExhausted} disabled={busy} onChange={(event) => update({ resolveAfterExhausted: event.target.checked })} /> Resolve when all steps and repeats are exhausted (policy setting only)</label>
          <h3>Ordered escalation steps</h3>
          <p className="muted small">Schedule targets use saved OnCallSchedules definitions and explicit assignments. This app saves the policy but does not execute it.</p>
          <a href={href(paths.scheduleSetup())}>Create or edit schedule targets</a>
          {form.steps.map((step, index) => <fieldset key={step.id} disabled={busy} className="stack">
            <legend>Step {index + 1}</legend>
            <div className="flex">
              <Button aria-label={`Move step ${index + 1} up`} disabled={index === 0 || busy} icon={<ArrowUp size={14} />} onClick={() => moveStep(index, -1)}>Move up</Button>
              <Button aria-label={`Move step ${index + 1} down`} disabled={index === form.steps.length - 1 || busy} icon={<ArrowDown size={14} />} onClick={() => moveStep(index, 1)}>Move down</Button>
              <Button aria-label={`Remove step ${index + 1}`} disabled={form.steps.length === 1 || busy} icon={<Trash2 size={14} />} onClick={() => update({ steps: form.steps.filter((candidate) => candidate.id !== step.id) })}>Remove</Button>
            </div>
            <Field label={`Step ${index + 1} wait (minutes)`} htmlFor={`${step.id}-wait`}>
              <input id={`${step.id}-wait`} className="input" type="number" min={1} step={1} max={Number.MAX_SAFE_INTEGER} required value={step.escalateAfterMinutes} onChange={(event) => updateStep(step.id, { escalateAfterMinutes: Number(event.target.value) })} />
            </Field>
            <Field label={`Step ${index + 1} assignment`} htmlFor={`${step.id}-assignment`}>
              <select id={`${step.id}-assignment`} className="select" value={step.assignment} onChange={(event) => updateStep(step.id, { assignment: event.target.value === 'round-robin' ? 'round-robin' : 'notify-all' })}>
                <option value="notify-all">Notify all targets</option><option value="round-robin">Round robin</option>
              </select>
            </Field>
            <fieldset><legend>Step {index + 1} targets</legend>
              {targets.map(({ target, label }) => <label className="field" key={targetKey(target)}><span><input type="checkbox" checked={step.targets.some((selected) => targetKey(selected) === targetKey(target))} onChange={(event) => updateStep(step.id, {
                targets: event.target.checked ? [...step.targets, target] : step.targets.filter((selected) => targetKey(selected) !== targetKey(target)),
              })} /> {label}</span></label>)}
              {step.targets.filter((selected) => !targets.some(({ target }) => targetKey(target) === targetKey(selected))).map((target) => <p role="alert" key={targetKey(target)}>Unavailable target: {targetKey(target)} <Button onClick={() => updateStep(step.id, { targets: step.targets.filter((selected) => targetKey(selected) !== targetKey(target)) })}>Remove target</Button></p>)}
            </fieldset>
          </fieldset>)}
          <Button icon={<Plus size={14} />} disabled={busy} onClick={() => update({ steps: [...form.steps, newStep()] })}>Add escalation step</Button>
          <Button type="submit" variant="primary" icon={<Save size={14} />} disabled={busy || !policyDirectory.initialized || !model.teams.length || Boolean(teamDirectory.error || policyDirectory.error)}>{busy ? 'Saving...' : 'Save policy to Eventhouse'}</Button>
        </form>
      </Card>
    </div>
  </>;
}
