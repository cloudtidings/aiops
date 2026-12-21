import { useState, type FormEvent } from 'react';
import { ArrowDown, ArrowUp, CalendarClock, Database, Plus, Save, Trash2 } from 'lucide-react';
import { getLiveClient } from '@telemetry';
import { HOUR, loadSchedules, MINUTE, saveSchedule, SCHEDULES_SCHEMA_KQL, type Layer, type Override, type Schedule, type User } from '@oncall';
import { Button, Card, CodeBlock, Crumbs, Disclosure, EmptyState, Field, LinkButton, ViewHeader } from '../components/ui';
import { useData, useOnCall } from '../lib/oncall';
import { href, navigate, paths } from '../lib/router';
import { useToast } from '../lib/toast';

const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const GRID = 30 * MINUTE;
const newLayer = (): Layer => ({
  id: `layer-${crypto.randomUUID()}`, name: '', rotationStart: new Date(Math.floor(Date.now() / GRID) * GRID).toISOString(),
  shiftHours: 24, memberIds: [],
});
const newOverride = (): Override => ({
  id: `override-${crypto.randomUUID()}`, userId: '', start: Math.ceil(Date.now() / GRID) * GRID,
  end: Math.ceil(Date.now() / GRID) * GRID + HOUR, note: '',
});
const blank = (): Schedule => ({ id: '', name: '', teamId: '', timezone: 'UTC', layers: [newLayer()], overrides: [] });
const utcTime = (value: string) => value ? Date.parse(`${value}Z`) : NaN;
function inputTime(value: string | number): string {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 16) : '';
}
function moved<T>(items: T[], index: number, direction: -1 | 1): T[] {
  const destination = index + direction;
  if (destination < 0 || destination >= items.length) return items;
  const result = [...items];
  [result[index], result[destination]] = [result[destination], result[index]];
  return result;
}

function OrderButtons({ label, index, total, onMove, onRemove, canRemove = true }: {
  label: string; index: number; total: number; onMove: (direction: -1 | 1) => void; onRemove: () => void; canRemove?: boolean;
}) {
  return <div className="flex">
    <Button aria-label={`Move ${label} up`} disabled={index === 0} icon={<ArrowUp size={14} />} onClick={() => onMove(-1)}>Move up</Button>
    <Button aria-label={`Move ${label} down`} disabled={index === total - 1} icon={<ArrowDown size={14} />} onClick={() => onMove(1)}>Move down</Button>
    <Button aria-label={`Remove ${label}`} disabled={!canRemove} icon={<Trash2 size={14} />} onClick={onRemove}>Remove</Button>
  </div>;
}

function RotationMembers({ ids, users, onChange, label }: { ids: string[]; users: User[]; onChange: (ids: string[]) => void; label: string }) {
  return <fieldset><legend>{label}</legend>
    <p className="muted small">Select people explicitly. Checked people are appended to the rotation; use the ordered list to change handoff order. No selection means unassigned.</p>
    {users.map((user) => <label className="field" key={user.id}><span><input type="checkbox" checked={ids.includes(user.id)} onChange={(event) => onChange(event.target.checked ? [...ids, user.id] : ids.filter((id) => id !== user.id))} /> {user.name} ({user.email})</span></label>)}
    <ol className="stack">{ids.map((id, index) => <li key={id}>
      <span>{users.find((user) => user.id === id)?.name ?? `Unavailable person: ${id}`}</span>
      <OrderButtons label={`${label} member ${index + 1}`} index={index} total={ids.length} onMove={(direction) => onChange(moved(ids, index, direction))} onRemove={() => onChange(ids.filter((candidate) => candidate !== id))} />
    </li>)}</ol>
  </fieldset>;
}

export function ScheduleSetup({ id }: { id: string | null }) {
  const { scheduleDirectory } = useData();
  const schedule = id ? scheduleDirectory.records.find((record) => record.id === id) : undefined;
  if (id && !schedule) return <EmptyState title={scheduleDirectory.loading ? 'Loading schedule' : 'Schedule is unavailable'}>
    {scheduleDirectory.error ?? 'Select a saved schedule or create one in schedule setup.'} <a href={href(paths.scheduleSetup())}>Open schedule setup</a>
  </EmptyState>;
  return <ScheduleEditor initial={schedule} />;
}

function ScheduleEditor({ initial }: { initial?: Schedule }) {
  const { model } = useOnCall();
  const { scheduleDirectory, teamDirectory } = useData();
  const [form, setForm] = useState<Schedule>(() => initial ?? blank());
  const [editing, setEditing] = useState(Boolean(initial));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const notify = useToast();
  const update = (patch: Partial<Schedule>) => setForm((value) => ({ ...value, ...patch }));
  const updateLayer = (id: string, patch: Partial<Layer>) => setForm((value) => ({
    ...value, layers: value.layers.map((layer) => layer.id === id ? { ...layer, ...patch } : layer),
  }));
  const updateOverride = (id: string, patch: Partial<Override>) => setForm((value) => ({
    ...value, overrides: value.overrides.map((override) => override.id === id ? { ...override, ...patch } : override),
  }));
  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try { await operation(); scheduleDirectory.refresh(); }
    catch (error) { setError(error instanceof Error ? error.message : 'Fabric could not save the schedule. Refresh and retry.'); }
    finally { setBusy(false); }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      if (teamDirectory.error) throw new Error('Resolve the team directory error before saving a schedule.');
      const saved = await saveSchedule(getLiveClient(), form, model, !editing);
      setForm(saved);
      setEditing(true);
      notify('Schedule saved in Eventhouse', 'Configuration and explicit assignments were read back from OnCallSchedules. No notification or external shift-generation flow was deployed.');
    });
  };
  return <>
    <Crumbs items={[{ label: 'Schedules', to: paths.schedules() }, { label: 'Schedule setup' }]} />
    <ViewHeader eyebrow="OnCallSchedules configuration" title="Set up schedules">
      Save real schedule definitions and explicitly assign roster people. Timelines are computed in this browser; saving does not write OnCallShifts or send notifications.
    </ViewHeader>
    {(error || scheduleDirectory.error) && <p role="alert" className="field__error">{error ?? scheduleDirectory.error}</p>}
    <Card title="Schedule table" icon={Database}>
      <p>{scheduleDirectory.loading ? 'Checking Eventhouse...' : scheduleDirectory.initialized ? 'OnCallSchedules is available.' : 'Initialize OnCallSchedules before saving schedules.'}</p>
      <p className="muted small">Initialization requires Database User/Admin. Saving requires database read access and Table Ingestor on OnCallSchedules. No roles are granted here.</p>
      <Button disabled={busy || scheduleDirectory.loading} onClick={() => void run(async () => {
        await getLiveClient().command(SCHEDULES_SCHEMA_KQL);
        if (!(await loadSchedules(getLiveClient())).initialized) throw new Error('Fabric has not confirmed the schedule table. Refresh before retrying.');
        notify('Schedule schema applied', 'No sample rotations or people were assigned.');
      })}>Initialize / upgrade schedule table</Button>
      <Disclosure summary="Schedule table schema"><CodeBlock code={SCHEDULES_SCHEMA_KQL} title="Eventhouse management command" /></Disclosure>
    </Card>
    <div className="grid grid--split">
      <Card title="Saved schedules" icon={CalendarClock}>
        <Button disabled={busy} onClick={() => { setForm(blank()); setEditing(false); setError(null); navigate(paths.scheduleSetup()); }}>New schedule</Button>
        <ul className="stack">{scheduleDirectory.records.map((schedule) => <li key={schedule.id}><LinkButton href={href(paths.scheduleSetup(schedule.id))}>{schedule.name} ({schedule.id})</LinkButton></li>)}</ul>
        {!scheduleDirectory.loading && !scheduleDirectory.records.length && <p className="muted">No schedules saved. No fictional rotations are loaded.</p>}
        <p className="muted small">Append-only revisions; the latest UpdatedAt wins. Coordinate concurrent edits. Schedule deletion is not supported.</p>
      </Card>
      <Card title={editing ? `Edit ${form.id}` : 'Create schedule'}>
        {!model.teams.length && <p role="alert">Create a real team first in <a href={href(paths.teamSetup())}>team setup</a>.</p>}
        <form className="stack" onSubmit={submit}>
          <Field label="Schedule ID" htmlFor="ss-id" hint="Stable lowercase ID using letters, numbers and hyphens; cannot change after creation.">
            <input id="ss-id" className="input" value={form.id} required maxLength={63} disabled={editing || busy} onChange={(event) => update({ id: event.target.value })} />
          </Field>
          <Field label="Schedule name" htmlFor="ss-name">
            <input id="ss-name" className="input" value={form.name} required maxLength={80} disabled={busy} onChange={(event) => update({ name: event.target.value })} />
          </Field>
          <Field label="Owning team" htmlFor="ss-team">
            <select id="ss-team" className="select" value={form.teamId} required disabled={busy} onChange={(event) => update({ teamId: event.target.value })}>
              <option value="">Select a saved team</option>
              {form.teamId && !model.teams.some((team) => team.id === form.teamId) && <option value={form.teamId}>Unavailable team: {form.teamId}</option>}
              {model.teams.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
            </select>
          </Field>
          <Field label="Time zone" htmlFor="ss-zone" hint="IANA time zone for coverage restrictions, for example UTC or America/Los_Angeles. Rotation anchors and override inputs below are UTC.">
            <input id="ss-zone" className="input" value={form.timezone} required disabled={busy} onChange={(event) => update({ timezone: event.target.value })} />
          </Field>
          <h3>Ordered rotation layers</h3>
          <p className="muted small">Later layers take precedence over earlier layers. Empty member lists remain unassigned. Timeline previews sample every 30 minutes, so time-zone coverage edges may be approximate.</p>
          {form.layers.map((layer, index) => <fieldset key={layer.id} disabled={busy} className="stack">
            <legend>Layer {index + 1}</legend>
            <OrderButtons label={`layer ${index + 1}`} index={index} total={form.layers.length} onMove={(direction) => update({ layers: moved(form.layers, index, direction) })} onRemove={() => update({ layers: form.layers.filter((candidate) => candidate.id !== layer.id) })} canRemove={form.layers.length > 1} />
            <Field label={`Layer ${index + 1} name`} htmlFor={`${layer.id}-name`}>
              <input id={`${layer.id}-name`} className="input" required maxLength={80} value={layer.name} onChange={(event) => updateLayer(layer.id, { name: event.target.value })} />
            </Field>
            <Field label={`Layer ${index + 1} rotation anchor (UTC)`} htmlFor={`${layer.id}-anchor`} hint="Member 1 starts at this anchor. The repeating rotation is projected both before and after the anchor; this is not an activation date.">
              <input id={`${layer.id}-anchor`} className="input" type="datetime-local" step={1800} required value={inputTime(layer.rotationStart)} onChange={(event) => {
                const time = utcTime(event.target.value);
                updateLayer(layer.id, { rotationStart: Number.isFinite(time) ? new Date(time).toISOString() : '' });
              }} />
            </Field>
            <Field label={`Layer ${index + 1} shift hours`} htmlFor={`${layer.id}-hours`} hint="Positive multiples of half an hour, for example 12, 24 or 168.">
              <input id={`${layer.id}-hours`} className="input" type="number" min={0.5} step={0.5} required value={layer.shiftHours} onChange={(event) => updateLayer(layer.id, { shiftHours: Number(event.target.value) })} />
            </Field>
            <RotationMembers label={`Layer ${index + 1} members`} ids={layer.memberIds} users={model.users} onChange={(memberIds) => updateLayer(layer.id, { memberIds })} />
            <label><input type="checkbox" checked={Boolean(layer.restriction)} onChange={(event) => updateLayer(layer.id, {
              restriction: event.target.checked ? { days: [0, 1, 2, 3, 4, 5, 6], startHour: 9, endHour: 17 } : undefined,
            })} /> Restrict layer {index + 1} coverage hours</label>
            {layer.restriction && <fieldset><legend>Layer {index + 1} coverage (schedule time zone)</legend>
              {DAYS.map((day, value) => <label key={day}><input type="checkbox" checked={layer.restriction!.days.includes(value)} onChange={(event) => {
                const restriction = layer.restriction;
                if (restriction) updateLayer(layer.id, { restriction: { ...restriction, days: event.target.checked ? [...restriction.days, value] : restriction.days.filter((day) => day !== value) } });
              }} /> {day} </label>)}
              <Field label={`Layer ${index + 1} coverage start hour`} htmlFor={`${layer.id}-from`}>
                <input id={`${layer.id}-from`} className="input" type="number" min={0} max={23} step={1} required value={layer.restriction.startHour} onChange={(event) => {
                  if (layer.restriction) updateLayer(layer.id, { restriction: { ...layer.restriction, startHour: Number(event.target.value) } });
                }} />
              </Field>
              <Field label={`Layer ${index + 1} coverage end hour`} htmlFor={`${layer.id}-to`} hint="End is exclusive; use 24 for midnight. For overnight coverage, add separate layers.">
                <input id={`${layer.id}-to`} className="input" type="number" min={1} max={24} step={1} required value={layer.restriction.endHour} onChange={(event) => {
                  if (layer.restriction) updateLayer(layer.id, { restriction: { ...layer.restriction, endHour: Number(event.target.value) } });
                }} />
              </Field>
            </fieldset>}
          </fieldset>)}
          <Button icon={<Plus size={14} />} disabled={busy} onClick={() => update({ layers: [...form.layers, newLayer()] })}>Add rotation layer</Button>
          <h3>Ordered overrides</h3>
          <p className="muted small">Overrides take precedence over layers; later overrides win when ranges overlap. Each person must be selected explicitly.</p>
          {form.overrides.map((override, index) => <fieldset key={override.id} disabled={busy} className="stack">
            <legend>Override {index + 1}</legend>
            <OrderButtons label={`override ${index + 1}`} index={index} total={form.overrides.length} onMove={(direction) => update({ overrides: moved(form.overrides, index, direction) })} onRemove={() => update({ overrides: form.overrides.filter((candidate) => candidate.id !== override.id) })} />
            <Field label={`Override ${index + 1} person`} htmlFor={`${override.id}-person`}>
              <select id={`${override.id}-person`} className="select" required value={override.userId} onChange={(event) => updateOverride(override.id, { userId: event.target.value })}>
                <option value="">Select a real roster person</option>
                {override.userId && !model.users.some((user) => user.id === override.userId) && <option value={override.userId}>Unavailable person: {override.userId}</option>}
                {model.users.map((user) => <option key={user.id} value={user.id}>{user.name} ({user.email})</option>)}
              </select>
            </Field>
            <Field label={`Override ${index + 1} start (UTC)`} htmlFor={`${override.id}-start`}>
              <input id={`${override.id}-start`} className="input" type="datetime-local" step={1800} required value={inputTime(override.start)} onChange={(event) => updateOverride(override.id, { start: utcTime(event.target.value) })} />
            </Field>
            <Field label={`Override ${index + 1} end (UTC)`} htmlFor={`${override.id}-end`}>
              <input id={`${override.id}-end`} className="input" type="datetime-local" step={1800} required value={inputTime(override.end)} onChange={(event) => updateOverride(override.id, { end: utcTime(event.target.value) })} />
            </Field>
            <Field label={`Override ${index + 1} note`} htmlFor={`${override.id}-note`}>
              <textarea id={`${override.id}-note`} className="textarea" rows={2} maxLength={500} value={override.note} onChange={(event) => updateOverride(override.id, { note: event.target.value })} />
            </Field>
          </fieldset>)}
          <Button disabled={busy} icon={<Plus size={14} />} onClick={() => update({ overrides: [...form.overrides, newOverride()] })}>Add override</Button>
          <Button type="submit" variant="primary" icon={<Save size={14} />} disabled={busy || !scheduleDirectory.initialized || !model.teams.length || Boolean(teamDirectory.error)}>{busy ? 'Saving...' : 'Save schedule to Eventhouse'}</Button>
        </form>
      </Card>
    </div>
  </>;
}
