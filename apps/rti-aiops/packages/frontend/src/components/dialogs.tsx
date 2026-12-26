import { useState, type ReactNode } from 'react';
import { SNOOZE_MINUTES, type Page, type PageWrite, type Urgency } from '@oncall';
import { useOnCall, usePageWrite } from '../lib/oncall';
import type { PageRecommendation } from '../lib/onCallRecommendations';
import { navigate, paths } from '../lib/router';
import { useToast } from '../lib/toast';
import { Button, Dialog, Field, Segmented } from './ui';

function PageDialog({ title, description, label, change, disabled, children, onClose }: {
  title: string; description: string; label: string; change: PageWrite; disabled?: boolean; children: ReactNode; onClose: () => void;
}) {
  const { submit, busy, canWrite, checking, error } = usePageWrite(change.kind === 'triggered' ? 'OnCallPages' : 'OnCallPageEvents');
  const [revision] = useState(change.kind === 'triggered' ? 0 : change.page.events.length);
  const changed = change.kind !== 'triggered' && change.page.events.length !== revision;
  const notify = useToast();
  const save = async () => {
    if (disabled || busy || changed || !canWrite) return;
    const id = await submit(change);
    if (id === undefined) return;
    notify(`Page #${id} saved`, 'Eventhouse confirmed the record.');
    onClose();
    if (change.kind === 'triggered') navigate(paths.page(id));
  };
  return (
    <Dialog title={title} description={description} onClose={() => { if (!busy) onClose(); }} onSubmit={save}
      footer={<>
        <Button disabled={busy} onClick={onClose}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={!canWrite || changed || busy || disabled}>{busy ? 'Saving...' : label}</Button>
      </>}>
      <fieldset disabled={busy} style={{ display: 'contents' }}>{children}</fieldset>
      {checking && <p role="status">Checking Eventhouse write access...</p>}
      {changed && <p role="alert">The page changed. Close this dialog and review the timeline before continuing.</p>}
      {error && <p role="alert" className="field__error">{error}</p>}
    </Dialog>
  );
}

export function NewPageDialog({ onClose, teamId, recommendation }: { onClose: () => void; teamId?: string; recommendation?: PageRecommendation }) {
  const { model, lk } = useOnCall();
  const [team, setTeam] = useState(recommendation ? recommendation.team?.id ?? '' : teamId ?? model.teams[0]?.id ?? '');
  const [urgency, setUrgency] = useState<Urgency>(recommendation?.urgency ?? 'high');
  const [title, setTitle] = useState(recommendation?.title ?? '');
  const [description, setDescription] = useState(recommendation?.description ?? '');
  const existing = recommendation && model.pages.find((page) => page.service === recommendation.service && page.status !== 'resolved');
  return (
    <PageDialog title={recommendation ? `Review page for ${recommendation.service}` : 'New page'} label="Create page" onClose={onClose}
      description="Save a shared page in OnCallPages. Creating a page does not send notifications or start an escalation."
      disabled={!!existing || !lk.teams.has(team) || !title.trim()}
      change={{ kind: 'triggered', teamId: team, title: title.trim(), text: description.trim(), urgency, service: recommendation?.service }}>
      {existing && <p role="alert">Page #{existing.id} is already open for this service. Close this draft and review the page.</p>}
      <Field label="Team" htmlFor="np-team">
        <select id="np-team" className="select" required value={team} onChange={(event) => setTeam(event.target.value)}>
          {!lk.teams.has(team) && <option value="">Choose a saved team</option>}
          {model.teams.map((item) => <option key={item.id} value={item.id}>{item.name} (@{item.handle})</option>)}
        </select>
      </Field>
      <Field label="Urgency">
        <Segmented label="Urgency" value={urgency} onChange={setUrgency} options={[{ value: 'high', label: 'High' }, { value: 'low', label: 'Low' }]} />
      </Field>
      <Field label="Title" htmlFor="np-title">
        <input id="np-title" className="input" autoFocus required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} placeholder="What needs attention?" />
      </Field>
      <Field label="Description" htmlFor="np-desc">
        <textarea id="np-desc" className="textarea" rows={3} maxLength={4000} value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Context for the responder" />
      </Field>
    </PageDialog>
  );
}

type ActionProps = { page: Page; onClose: () => void };

export function ReassignDialog({ page, onClose }: ActionProps) {
  const { model } = useOnCall();
  const otherTeams = model.teams.filter((team) => team.id !== page.teamId);
  const otherUsers = model.users.filter((user) => !page.responderIds.includes(user.id));
  const [kind, setKind] = useState<'team' | 'user'>(otherTeams.length ? 'team' : 'user');
  const [teamId, setTeamId] = useState(otherTeams[0]?.id ?? '');
  const [userId, setUserId] = useState(otherUsers[0]?.id ?? '');
  const [comment, setComment] = useState('');
  const targets = kind === 'team' ? otherTeams : otherUsers;
  const id = kind === 'team' ? teamId : userId;
  return (
    <PageDialog title={`Reassign #${page.id}`} label="Reassign" onClose={onClose}
      description="Reopen the page as triggered for the new owner. This records the assignment without notifying anyone."
      disabled={!targets.some((target) => target.id === id)}
      change={{ kind: 'reassigned', page, target: kind, id, text: comment.trim() }}>
      <Field label="Reassign to">
        <Segmented label="Reassign to" value={kind} onChange={setKind} options={[{ value: 'team', label: 'Another team' }, { value: 'user', label: 'A person' }]} />
      </Field>
      <Field label={kind === 'team' ? 'Team' : 'Person'} htmlFor="ra-target">
        <select id="ra-target" className="select" value={id} onChange={(event) => (kind === 'team' ? setTeamId : setUserId)(event.target.value)}>
          {!targets.some((target) => target.id === id) && <option value="">Select another {kind}</option>}
          {targets.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        {!targets.length && <p className="muted">No other {kind === 'team' ? 'teams' : 'people'} available.</p>}
      </Field>
      <Field label="Comment (optional)" htmlFor="ra-comment">
        <textarea id="ra-comment" className="textarea" rows={2} maxLength={4000} value={comment} onChange={(event) => setComment(event.target.value)} />
      </Field>
    </PageDialog>
  );
}

export function SnoozeDialog({ page, onClose }: ActionProps) {
  const [minutes, setMinutes] = useState(30);
  return (
    <PageDialog title={`Snooze #${page.id}`} label="Snooze" onClose={onClose}
      description="Record a snooze from the time Eventhouse saves the event. External alerts are not paused."
      change={{ kind: 'snoozed', page, minutes }}>
      <Field label="Snooze for" htmlFor="sn-minutes">
        <select id="sn-minutes" className="select" value={minutes} onChange={(event) => setMinutes(Number(event.target.value))} autoFocus>
          {SNOOZE_MINUTES.map((value) => <option key={value} value={value}>{value} minutes</option>)}
        </select>
      </Field>
    </PageDialog>
  );
}

export function IncidentDialog({ page, onClose }: ActionProps) {
  const [incident, setIncident] = useState('');
  return (
    <PageDialog title="Record incident ID" label="Save reference" onClose={onClose}
      description="Record an existing incident ID on this page. The app does not create or verify an external ticket."
      disabled={!incident.trim()} change={{ kind: 'incident_declared', page, incidentId: incident.trim(), text: '' }}>
      <Field label="Existing incident ID" htmlFor="inc-id">
        <input id="inc-id" className="input" required maxLength={100} value={incident} onChange={(event) => setIncident(event.target.value)} autoFocus />
      </Field>
    </PageDialog>
  );
}

export function CommentDialog({ page, onClose }: ActionProps) {
  const [text, setText] = useState('');
  return (
    <PageDialog title={`Comment on #${page.id}`} label="Add comment" onClose={onClose}
      description="Comments are shared in OnCallPageEvents." disabled={!text.trim()} change={{ kind: 'commented', page, text: text.trim() }}>
      <Field label="Comment" htmlFor="cm-text">
        <textarea id="cm-text" className="textarea" rows={4} maxLength={4000} value={text} onChange={(event) => setText(event.target.value)} autoFocus />
      </Field>
    </PageDialog>
  );
}
