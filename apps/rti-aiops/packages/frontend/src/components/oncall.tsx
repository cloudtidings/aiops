import type { ReactNode } from 'react';
import { Database, RefreshCw } from 'lucide-react';
import { duration, type Lookup, type Page, type PageEvent } from '@oncall';
import { utc } from '../lib/fabric';
import { useData, useOnCall } from '../lib/oncall';
import { href, navigate, paths } from '../lib/router';
import { Avatar, AvatarStack, Button, EmptyState, StatusBadge, TimeAgo, UrgencyBadge } from './ui';

export function PageAvailability() {
  const { pageDirectory: { error, refresh, loading } } = useData();
  if (!error) return <p role="status">Loading page records from Eventhouse...</p>;
  return (
    <div className="callout" role="alert">
      <Database size={18} aria-hidden />
      <div><strong>Page history unavailable</strong><p>{error}</p></div>
      <Button size="sm" disabled={loading} icon={<RefreshCw size={14} aria-hidden />} onClick={refresh}>Retry</Button>
    </div>
  );
}

export function PageTable({ pages, empty = 'No pages match', caption, showTeam = true }: { pages: Page[]; empty?: string; caption: string; showTeam?: boolean }) {
  const { now, lk, pagesReady } = useOnCall();
  if (!pagesReady) return <PageAvailability />;
  if (!pages.length) return <EmptyState title={empty} />;
  return (
    <div className="table-wrap">
      <table className="table table--cards table--pages">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Status</th>
            <th scope="col">Urgency</th>
            <th scope="col">Page</th>
            {showTeam && <th scope="col">Team</th>}
            <th scope="col">Assigned to</th>
            <th scope="col">Triggered</th>
            <th scope="col" className="num">Duration</th>
          </tr>
        </thead>
        <tbody>
          {pages.map((page) => {
            const team = lk.teams.get(page.teamId);
            const end = page.resolvedAt ?? Math.max(now, page.triggeredAt);
            return (
              <tr key={page.id} className="row-link" onClick={(event) => (event.target as HTMLElement).closest('a') || navigate(paths.page(page.id))}>
                <td data-label="Status">
                  <StatusBadge status={page.status} />
                  {page.snoozedUntil && page.snoozedUntil > now && <span className="cell-sub">Snoozed until {utc(page.snoozedUntil)}</span>}
                </td>
                <td data-label="Urgency"><UrgencyBadge urgency={page.urgency} /></td>
                <td data-label="Page" className="cell-page">
                  <a href={href(paths.page(page.id))} className="page-link">
                    <span className="page-link__id">#{page.id}</span>
                    <span className="page-link__title">{page.title}</span>
                  </a>
                  <span className="cell-sub">{page.source === 'monitor' ? `Rule #${page.monitorId} · ${page.service ?? 'cluster'}` : 'Manual page'}</span>
                </td>
                {showTeam && (
                  <td data-label="Team">
                    <span className="team-chip">
                      <span className="team-chip__dot" style={{ background: team?.color }} aria-hidden />
                      {team?.name ?? page.teamId}
                    </span>
                  </td>
                )}
                <td data-label="Assigned to">
                  {page.responderIds.length ? <AvatarStack users={page.responderIds.map((id) => lk.users.get(id))} size={22} /> : 'Team'}
                </td>
                <td data-label="Triggered"><TimeAgo at={page.triggeredAt} now={now} /></td>
                <td data-label="Duration" className="num">
                  {duration(end - page.triggeredAt)}
                  {page.status !== 'resolved' && <span className="cell-sub"> open</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function eventTitle(event: PageEvent, page: Page, lk: Lookup) {
  switch (event.kind) {
    case 'triggered': return page.source === 'manual' ? 'Page created' : `Page recorded for rule #${page.monitorId}`;
    case 'acknowledged': return 'Acknowledged';
    case 'resolved': return 'Resolved';
    case 'snoozed': return event.until ? `Snoozed until ${utc(event.until)}` : 'Snoozed';
    case 'reassigned': {
      const target = event.teamId ? lk.teams.get(event.teamId)?.name ?? event.teamId
        : event.userIds?.map((id) => lk.users.get(id)?.name ?? id).join(', ');
      return `Reassigned to ${target}`;
    }
    case 'commented': return 'Comment';
    case 'incident_declared': return `Incident ID recorded: ${page.incidentId}`;
    default: return event.kind;
  }
}

export function Timeline({ page }: { page: Page }) {
  const { lk } = useOnCall();
  return (
    <ol className="timeline">
      {page.events.map((event, index) => {
        const actor = event.actorId && lk.users.get(event.actorId);
        const tone = event.kind === 'triggered' ? 'danger' : event.kind === 'acknowledged' ? 'warning' : event.kind === 'resolved' ? 'success' : 'neutral';
        return (
          <li key={index} className={`timeline__item timeline__item--${tone}`}>
            <div className="timeline__time">
              <time dateTime={new Date(event.at).toISOString()} title={utc(event.at)}>{new Date(event.at).toISOString().slice(11, 19)} UTC</time>
              <span>{index === 0 ? 'T+0' : `T+${duration(event.at - page.triggeredAt)}`}</span>
            </div>
            <div className="timeline__dot" aria-hidden />
            <div className="timeline__body">
              <div className="timeline__head">
                <span className="actor actor--user">{actor ? <><Avatar user={actor} size={20} />{actor.name}</> : event.actorId}</span>
                <span className="timeline__title">{eventTitle(event, page, lk)}</span>
              </div>
              {event.text && <p className="timeline__detail">{event.text}</p>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function KeyValue({ items }: { items: [ReactNode, ReactNode][] }) {
  return (
    <dl className="kv">
      {items.map(([key, value], index) => (
        <div key={index} className="kv__row">
          <dt>{key}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
