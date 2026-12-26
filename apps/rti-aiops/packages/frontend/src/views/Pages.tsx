import { useMemo, useState } from 'react';
import { Download, Plus, RefreshCw, Search, UserCheck } from 'lucide-react';
import { pagesQuery, type Page, type PageStatus, type Urgency } from '@oncall';
import { NewPageDialog } from '../components/dialogs';
import { PageAvailability, PageTable } from '../components/oncall';
import { Card, CodeBlock, Command, CommandBar, Disclosure, Segmented, ViewHeader } from '../components/ui';
import { downloadCsv } from '../lib/fabric';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';

type StatusFilter = 'all' | PageStatus;
type UrgencyFilter = 'all' | Urgency;

function exportPages(pages: Page[]) {
  const rows = [['PageId', 'Status', 'Urgency', 'Title', 'TeamId', 'Service', 'TriggeredAt', 'AcknowledgedAt', 'ResolvedAt', 'Responders']];
  for (const page of pages) {
    rows.push([
      String(page.id),
      page.status,
      page.urgency,
      page.title,
      page.teamId,
      page.service ?? '',
      new Date(page.triggeredAt).toISOString(),
      page.acknowledgedAt ? new Date(page.acknowledgedAt).toISOString() : '',
      page.resolvedAt ? new Date(page.resolvedAt).toISOString() : '',
      page.responderIds.join(' '),
    ]);
  }
  downloadCsv('oncall-pages.csv', rows);
}

export function PagesList({ q }: { q: string }) {
  const { model, lk, pagesReady } = useOnCall();
  const { pageDirectory, teamDirectory } = useData();
  const [status, setStatus] = useState<StatusFilter>('all');
  const [urgency, setUrgency] = useState<UrgencyFilter>('all');
  const [teamId, setTeamId] = useState('all');
  const [mine, setMine] = useState(false);
  const [query, setQuery] = useState(q);
  const [creating, setCreating] = useState(false);
  const me = model.currentUserId;

  const base = useMemo(() => {
    const text = query.trim().toLowerCase().replace(/^#/, '');
    return model.pages.filter((page) => {
      if (urgency !== 'all' && page.urgency !== urgency) return false;
      if (teamId !== 'all' && page.teamId !== teamId) return false;
      if (mine && !page.responderIds.includes(me) && page.acknowledgedBy !== me && page.events[0]?.actorId !== me) return false;
      if (!text) return true;
      const team = lk.teams.get(page.teamId);
      return String(page.id).includes(text) || page.title.toLowerCase().includes(text) || (page.service ?? '').includes(text) || (team?.name.toLowerCase().includes(text) ?? false);
    });
  }, [model.pages, urgency, teamId, mine, me, query, lk]);
  const pages = status === 'all' ? base : base.filter((page) => page.status === status);
  const count = (value: PageStatus) => base.filter((page) => page.status === value).length;
  if (!pagesReady) return <PageAvailability />;

  return (
    <>
      <ViewHeader eyebrow="Eventhouse · last 30 days" title="Pages">
        Pages created in OnCallPages and their recorded actions. Activator notifications do not automatically create pages.
      </ViewHeader>
      <CommandBar label="Page commands" end={<Command icon={RefreshCw} label="Refresh" disabled={pageDirectory.loading} onClick={pageDirectory.refresh} />}>
        <Command icon={Plus} label="New page" primary disabled={!model.teams.length || !!teamDirectory.error} onClick={() => setCreating(true)} />
        <Command icon={Download} label="Export CSV" disabled={!pages.length} onClick={() => exportPages(pages)} />
      </CommandBar>
      {!model.teams.length && !teamDirectory.error && !teamDirectory.loading && <p><a href={href(paths.teamSetup())}>Set up a team</a> to create a page.</p>}

      <div className="filters" role="search" aria-label="Filter pages">
        <Segmented
          label="Status"
          value={status}
          onChange={setStatus}
          options={[
            { value: 'all', label: 'All', count: base.length },
            { value: 'triggered', label: 'Triggered', count: count('triggered') },
            { value: 'acknowledged', label: 'Acknowledged', count: count('acknowledged') },
            { value: 'resolved', label: 'Resolved', count: count('resolved') },
          ]}
        />
        <label className="filter">
          <span>Urgency</span>
          <select className="select select--sm" value={urgency} onChange={(event) => setUrgency(event.target.value as UrgencyFilter)}>
            <option value="all">All</option>
            <option value="high">High</option>
            <option value="low">Low</option>
          </select>
        </label>
        <label className="filter">
          <span>Team</span>
          <select className="select select--sm" value={teamId} onChange={(event) => setTeamId(event.target.value)}>
            <option value="all">All teams</option>
            {model.teams.map((team) => (
              <option key={team.id} value={team.id}>
                {team.name}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="toggle" aria-pressed={mine} onClick={() => setMine((value) => !value)}>
          <UserCheck size={14} aria-hidden />
          My pages
        </button>
        <label className="filter filter--search">
          <Search size={14} aria-hidden />
          <span className="sr-only">Search</span>
          <input className="input input--sm" type="search" value={query} placeholder="Number, title, service or team" onChange={(event) => setQuery(event.target.value)} />
        </label>
      </div>

      <Card flush>
        <div className="table-meta" aria-live="polite">
          {pages.length} of {model.pages.length} pages
        </div>
        <PageTable pages={pages} caption="Pages" empty={model.pages.length ? 'No pages match these filters' : 'No pages recorded in the last 30 days'} />
      </Card>

      <Disclosure summary="Page history query">
        <CodeBlock code={pagesQuery()} title="Eventhouse · page and action records" note="The app checks both schemas, replays the saved actions in revision order and then applies the list filters." />
      </Disclosure>
      {creating && <NewPageDialog onClose={() => setCreating(false)} />}
    </>
  );
}
