import { useState, type FormEvent } from 'react';
import { Database, Save, Users } from 'lucide-react';
import { getLiveClient } from '@telemetry';
import { loadTeams, parseTeamServices, saveTeam, TEAMS_SCHEMA_KQL, type TeamRecord } from '@oncall';
import { Button, Card, CodeBlock, Crumbs, Disclosure, Field, ViewHeader } from '../components/ui';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';
import { useToast } from '../lib/toast';

const blank = (): TeamRecord => ({ id: '', name: '', handle: '', chatChannel: '', escalationPolicyId: '', services: [], memberIds: [] });

export function TeamSetup() {
  const { model } = useOnCall();
  const { teamDirectory, policyDirectory } = useData();
  const [form, setForm] = useState<TeamRecord>(blank);
  const [servicesText, setServicesText] = useState('');
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const notify = useToast();
  const update = (patch: Partial<TeamRecord>) => setForm((value) => ({ ...value, ...patch }));
  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try { await operation(); teamDirectory.refresh(); }
    catch (error) { setError(error instanceof Error ? error.message : 'Fabric could not save the team. Refresh and retry.'); }
    finally { setBusy(false); }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      if (!editing && teamDirectory.records.some((team) => team.id === form.id)) throw new Error('This team ID already exists. Select it from Saved teams to edit it.');
      const services = parseTeamServices(servicesText);
      const saved = await saveTeam(getLiveClient(), { ...form, services }, model.users.map((user) => user.id), model.policies.map((policy) => policy.id), !editing);
      setForm(saved);
      setServicesText(saved.services.join(', '));
      setEditing(true);
      notify('Team saved in Eventhouse', 'The saved row was read back from OnCallTeams.');
    });
  };
  return (
    <>
      <Crumbs items={[{ label: 'Teams', to: paths.teams() }, { label: 'Setup' }]} />
      <ViewHeader eyebrow="Eventhouse configuration" title="Set up OnCallTeams">
        Create and edit real teams. Membership is stored in OnCallTeams.MemberIds, not inferred from fictional people or sign-in.
      </ViewHeader>
      {(error || teamDirectory.error) && <p className="field__error" role="alert">{error ?? teamDirectory.error}</p>}
      <Card title="Table setup" icon={Database}>
        <p>{teamDirectory.loading ? 'Checking Eventhouse...' : teamDirectory.initialized ? 'OnCallTeams is available.' : 'OnCallTeams is not initialized. Initialize it before saving a team.'}</p>
        <p className="muted small">Initialization creates or extends the schema without replacing rows. It requires Database User/Admin. Saving requires Table Ingestor and database read access. No roles are granted by this page.</p>
        <Button disabled={busy || teamDirectory.loading} onClick={() => void run(async () => {
          await getLiveClient().command(TEAMS_SCHEMA_KQL);
          if (!(await loadTeams(getLiveClient())).initialized) throw new Error('Fabric has not confirmed the team table. Refresh before retrying.');
          notify('Team schema applied', 'OnCallTeams is ready for real team records; no sample teams were inserted.');
        })}>Initialize / upgrade OnCallTeams</Button>
        <Disclosure summary="Table schema"><CodeBlock code={TEAMS_SCHEMA_KQL} title="Eventhouse management command" /></Disclosure>
      </Card>
      <div className="grid grid--split">
        <Card title="Saved teams" icon={Users}>
          <Button disabled={busy} onClick={() => { setForm(blank()); setServicesText(''); setEditing(false); setError(null); }}>New team</Button>
          <ul className="stack">
            {teamDirectory.records.map((team) => <li key={team.id}><Button disabled={busy} onClick={() => { setForm(team); setServicesText(team.services.join(', ')); setEditing(true); setError(null); }}>{team.name} ({team.id})</Button></li>)}
          </ul>
          {!teamDirectory.loading && !teamDirectory.records.length && <p className="muted">No real teams have been configured yet.</p>}
          <p className="muted small">Saves append profile revisions; the latest UpdatedAt wins. Coordinate concurrent edits. Deleting teams is not part of this page.</p>
        </Card>
        <Card title={editing ? `Edit ${form.id}` : 'Create team'}>
          <form className="stack" onSubmit={submit}>
            <Field label="Team ID" htmlFor="ts-id" hint="Stable lowercase ID, such as checkout. It cannot change after creation.">
              <input id="ts-id" className="input" value={form.id} disabled={editing || busy} required maxLength={63} onChange={(event) => update({ id: event.target.value })} />
            </Field>
            <Field label="Name" htmlFor="ts-name"><input id="ts-name" className="input" value={form.name} disabled={busy} required maxLength={80} onChange={(event) => update({ name: event.target.value })} /></Field>
            <Field label="On-call handle" htmlFor="ts-handle" hint="Without @, for example oncall-checkout.">
              <input id="ts-handle" className="input" value={form.handle} disabled={busy} required maxLength={63} onChange={(event) => update({ handle: event.target.value })} />
            </Field>
            <Field label="Chat channel" htmlFor="ts-chat"><input id="ts-chat" className="input" value={form.chatChannel} disabled={busy} maxLength={100} onChange={(event) => update({ chatChannel: event.target.value })} /></Field>
            <Field label="Escalation policy" htmlFor="ts-policy" hint="Links a saved Eventhouse policy. Saving a team does not deploy a Power Automate flow.">
              <select id="ts-policy" className="select" value={form.escalationPolicyId} disabled={busy} onChange={(event) => update({ escalationPolicyId: event.target.value })}>
                <option value="">Not configured</option>
                {form.escalationPolicyId && !model.policies.some((policy) => policy.id === form.escalationPolicyId) && <option value={form.escalationPolicyId}>Unavailable policy: {form.escalationPolicyId}</option>}
                {model.policies.map((policy) => <option key={policy.id} value={policy.id}>{policy.name}</option>)}
              </select>
            </Field>
            <a href={href(paths.policySetup())}>Create or edit escalation policies</a>
            {!policyDirectory.loading && !policyDirectory.initialized && !policyDirectory.error && <p className="muted small">The policy table is not initialized. You can save the team with no policy and configure one next.</p>}
            <Field label="Owned services" htmlFor="ts-services" hint="Editable service.name values, separated by commas or new lines. Clear the list to remove ownership. This does not extend the built-in alert signal catalog.">
              <textarea id="ts-services" className="textarea" rows={3} value={servicesText} disabled={busy} placeholder="checkout, payment, catalog-api" onChange={(event) => setServicesText(event.target.value)} />
            </Field>
            <fieldset disabled={busy}><legend>Members from OnCallRoster</legend>
              {model.users.map((user) => <label key={user.id} className="field"><span><input type="checkbox" checked={form.memberIds.includes(user.id)} onChange={(event) => update({ memberIds: event.target.checked ? [...form.memberIds, user.id] : form.memberIds.filter((value) => value !== user.id) })} /> {user.name} ({user.email})</span></label>)}
            </fieldset>
            <Button type="submit" variant="primary" icon={<Save size={14} />} disabled={busy || !teamDirectory.initialized}>{busy ? 'Saving...' : 'Save team to Eventhouse'}</Button>
          </form>
        </Card>
      </div>
    </>
  );
}
