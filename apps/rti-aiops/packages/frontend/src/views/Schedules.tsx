import { useMemo, useState } from 'react';
import { CalendarClock, CalendarRange, ChevronLeft, ChevronRight, Download, Layers, RotateCcw, UserCog } from 'lucide-react';
import { DAY, dateTime, HOUR, SCHEDULES_SCHEMA_KQL, scheduleView, shiftAround, toIcs, type Layer, type Lookup, type Schedule } from '@oncall';
import { Gantt } from '../components/gantt';
import { AvatarStack, Button, Card, CapabilityList, CodeBlock, Command, CommandBar, Crumbs, Disclosure, EmptyState, Person, Segmented, ViewHeader, toneOf } from '../components/ui';
import { downloadFile, utc } from '../lib/fabric';
import { useData, useOnCall } from '../lib/oncall';
import { href, paths } from '../lib/router';
import { daysText } from './Teams';

type Zoom = '1d' | '1w' | '2w';
const SPAN: Record<Zoom, number> = { '1d': DAY, '1w': 7 * DAY, '2w': 14 * DAY };

const startOfDay = (t: number) => Math.floor(t / DAY) * DAY;

function WeekStrip({ schedule, now, lk }: { schedule: Schedule; now: number; lk: Lookup }) {
  const from = startOfDay(now);
  const to = from + 7 * DAY;
  const { final } = useMemo(() => scheduleView(schedule, from, to), [schedule, from, to]);
  const pct = (t: number) => ((t - from) / (to - from)) * 100;
  return (
    <div className="weekstrip" role="img" aria-label={`Next 7 days: ${final.map((segment) => `${lk.users.get(segment.userId)?.name} ${dateTime(segment.start)} to ${dateTime(segment.end)}`).join('; ')}`}>
      {final.map((segment) => {
        const tone = toneOf(segment.userId);
        return <span key={`${segment.userId}-${segment.start}`} className="weekstrip__seg" style={{ left: `${pct(segment.start)}%`, width: `${pct(segment.end) - pct(segment.start)}%`, background: tone.solid }} title={`${lk.users.get(segment.userId)?.name}: ${utc(segment.start)} to ${utc(segment.end)}`} />;
      })}
      <span className="weekstrip__now" style={{ left: `${pct(now)}%` }} />
    </div>
  );
}

export function SchedulesList() {
  const { model, lk, now } = useOnCall();
  const { scheduleDirectory } = useData();
  const firstSchedule = model.schedules[0];
  return (
    <>
      <ViewHeader eyebrow="OnCallSchedules table" title="Schedules">
        Real saved definitions with explicit roster assignments. Shift timelines are computed in the browser; external shift generation and notifications are not deployed.
      </ViewHeader>
      <CommandBar label="Schedule commands">
        <Command icon={CalendarClock} label="Create / edit schedules" primary href={href(paths.scheduleSetup())} />
        {firstSchedule && <Command icon={CalendarRange} label="Open first schedule" primary href={href(paths.schedule(firstSchedule.id))} />}
        <Command icon={UserCog} label="Teams" href={href(paths.teams())} />
      </CommandBar>
      {!firstSchedule && !scheduleDirectory.loading && !scheduleDirectory.error && <EmptyState icon={CalendarClock} title="No schedules configured">
        Open Create / edit schedules to initialize OnCallSchedules and save your team's rotations. Creating a team does not automatically assign people to shifts.
      </EmptyState>}
      {!scheduleDirectory.loading && !scheduleDirectory.initialized && !scheduleDirectory.error && <p className="muted">OnCallSchedules is not initialized. Open schedule setup to create the table.</p>}
      {firstSchedule && <Card flush>
        <div className="table-wrap">
          <table className="table table--cards">
            <caption className="sr-only">Schedules</caption>
            <thead>
              <tr>
                <th scope="col">Schedule</th>
                <th scope="col">Team</th>
                <th scope="col">On call now</th>
                <th scope="col">Next</th>
                <th scope="col">Next 7 days</th>
              </tr>
            </thead>
            <tbody>
              {model.schedules.map((schedule) => {
                const team = lk.teams.get(schedule.teamId);
                const { current, next } = shiftAround(schedule, now);
                return (
                  <tr key={schedule.id}>
                    <td data-label="Schedule">
                      <a href={href(paths.schedule(schedule.id))} className="strong-link">
                        {schedule.name}
                      </a>
                      <span className="cell-sub">
                        {schedule.layers.length} layer{schedule.layers.length === 1 ? '' : 's'} · {schedule.timezone}
                      </span>
                    </td>
                    <td data-label="Team">
                      <a href={href(paths.team(schedule.teamId))} className="team-chip">
                        <span className="team-chip__dot" style={{ background: team?.color }} aria-hidden />
                        {team?.name}
                      </a>
                    </td>
                    <td data-label="On call now">{current ? <Person user={lk.users.get(current.userId)} size={24} sub={`until ${dateTime(current.end)}`} /> : <span className="muted">Nobody</span>}</td>
                    <td data-label="Next">{next ? <Person user={lk.users.get(next.userId)} size={24} sub={`from ${dateTime(next.start)}`} /> : <span className="muted">-</span>}</td>
                    <td data-label="Next 7 days" className="cell-strip">
                      <WeekStrip schedule={schedule} now={now} lk={lk} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>}
      <Card title="Proposed scheduling integration (not deployed)" icon={CalendarClock}>
        <CapabilityList ids={['schedules', 'overrides', 'calendar', 'handover']} />
      </Card>
    </>
  );
}

function layerText(layer: Layer) {
  const shift = layer.shiftHours === 168 ? 'Weekly' : layer.shiftHours === 24 ? 'Daily' : `${layer.shiftHours}-hour`;
  return `${shift} handoff from ${utc(Date.parse(layer.rotationStart))}`;
}

export function ScheduleDetail({ id }: { id: string }) {
  const { model, lk, now } = useOnCall();
  const [zoom, setZoom] = useState<Zoom>('1w');
  const [offset, setOffset] = useState(0);
  const schedule = lk.schedules.get(id);
  if (!schedule) {
    return (
      <>
        <Crumbs items={[{ label: 'Schedules', to: paths.schedules() }, { label: id }]} />
        <EmptyState icon={CalendarClock} title={`Schedule ${id} does not exist`}>
          <a href={href(paths.schedules())}>Back to schedules</a>
        </EmptyState>
      </>
    );
  }
  const span = SPAN[zoom];
  const base = zoom === '1d' ? startOfDay(now) : startOfDay(now) - DAY;
  const from = base + offset * span;
  const to = from + span;
  const team = lk.teams.get(schedule.teamId);
  const { current, next } = shiftAround(schedule, now);
  const exportIcs = () => {
    const view = scheduleView(schedule, startOfDay(now), startOfDay(now) + 14 * DAY);
    downloadFile(`${schedule.id}.ics`, toIcs(schedule, view.final, model.users, model.now), 'text/calendar');
  };
  const shiftsKql = `OnCallSchedules
| where ScheduleId == '${schedule.id}'
| summarize arg_max(UpdatedAt, *) by ScheduleId
| project ScheduleId, Name, TeamId, TimeZone, Layers, Overrides`;

  return (
    <>
      <Crumbs items={[{ label: 'Schedules', to: paths.schedules() }, { label: schedule.name }]} />
      <ViewHeader eyebrow={`Schedule · ${team?.name ?? schedule.teamId}`} title={schedule.name}>
        {schedule.layers.length} layer{schedule.layers.length === 1 ? '' : 's'}, {schedule.overrides.length} override{schedule.overrides.length === 1 ? '' : 's'}, time zone {schedule.timezone}.
      </ViewHeader>
      <CommandBar
        label="Schedule commands"
        end={
          <Segmented
            label="Zoom"
            value={zoom}
            onChange={(value) => {
              setZoom(value);
              setOffset(0);
            }}
            options={[
              { value: '1d', label: '1 day' },
              { value: '1w', label: '1 week' },
              { value: '2w', label: '2 weeks' },
            ]}
          />
        }
      >
        <Command icon={CalendarClock} label="Edit schedule" href={href(paths.scheduleSetup(schedule.id))} />
        <Command icon={Download} label="Export .ics" primary onClick={exportIcs} title="Final schedule for the next 14 days" />
        <Command icon={UserCog} label="Team" href={href(paths.team(schedule.teamId))} />
      </CommandBar>

      <div className="kpis kpis--2">
        <div className="kpi">
          <div className="kpi__label">On call now</div>
          <div className="kpi__person">{current ? <Person user={lk.users.get(current.userId)} size={32} sub={`until ${utc(current.end)}`} /> : 'Nobody'}</div>
        </div>
        <div className="kpi">
          <div className="kpi__label">Next handoff</div>
          <div className="kpi__person">{next ? <Person user={lk.users.get(next.userId)} size={32} sub={`from ${utc(next.start)}`} /> : 'None scheduled'}</div>
        </div>
      </div>

      <Card
        title="Timeline"
        icon={CalendarRange}
        subtitle={`${dateTime(from)} to ${dateTime(to)} UTC`}
        actions={
          <div className="pager">
            <Button size="sm" variant="subtle" aria-label="Previous range" icon={<ChevronLeft size={16} aria-hidden />} onClick={() => setOffset((value) => value - 1)} />
            <Button size="sm" variant="subtle" icon={<RotateCcw size={14} aria-hidden />} onClick={() => setOffset(0)} disabled={offset === 0}>
              Today
            </Button>
            <Button size="sm" variant="subtle" aria-label="Next range" icon={<ChevronRight size={16} aria-hidden />} onClick={() => setOffset((value) => value + 1)} />
          </div>
        }
      >
        <Gantt schedule={schedule} from={from} to={to} now={now} lk={lk} />
        <p className="muted small">Later layers win over earlier ones; overrides win over every layer. Times in UTC, sampled every 30 minutes.</p>
      </Card>

      <div className="grid grid--split">
        <Card title="Layers" icon={Layers}>
          <ol className="layers">
            {schedule.layers.map((layer, index) => (
              <li key={layer.id}>
                <div className="layers__head">
                  <strong>
                    Layer {index + 1}: {layer.name}
                  </strong>
                  <span className="muted small">{layerText(layer)}</span>
                </div>
                <div className="layers__members">
                  <AvatarStack users={layer.memberIds.map((userId) => lk.users.get(userId))} size={24} max={8} />
                  <span className="small">Rotation: {layer.memberIds.map((userId) => lk.users.get(userId)?.name.split(' ')[0] ?? userId).join(' → ')}</span>
                </div>
                {layer.restriction && (
                  <div className="small muted">
                    Restriction: {daysText(layer.restriction.days)}, {String(layer.restriction.startHour).padStart(2, '0')}:00 to {String(layer.restriction.endHour).padStart(2, '0')}:00 {schedule.timezone}
                  </div>
                )}
              </li>
            ))}
          </ol>
        </Card>
        <Card title="Overrides" icon={UserCog} subtitle="Explicit overrides in OnCallSchedules take precedence over rotation layers">
          {schedule.overrides.length ? (
            <ul className="people">
              {schedule.overrides.map((item) => (
                <li key={item.id}>
                  <Person user={lk.users.get(item.userId)} size={26} sub={`${dateTime(item.start)} to ${dateTime(item.end)} UTC (${Math.round((item.end - item.start) / HOUR)} h)`} />
                  <span className="small muted">{item.note}</span>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState title="No overrides">Add an explicitly assigned override in schedule setup.</EmptyState>
          )}
        </Card>
      </div>

      <Card title="Saved schedule configuration" icon={CalendarClock} subtitle="Definitions persist in OnCallSchedules. Previews and calendar exports are computed locally; no OnCallShifts materialization or notification flow is deployed.">
        <CodeBlock code={shiftsKql} title="KQL queryset · saved schedule" />
        <Disclosure summary="Eventhouse table definitions">
          <CodeBlock code={SCHEDULES_SCHEMA_KQL} title="KQL database · schedule definitions" note="Only the schedule table is shown. See fabric/oncall.kql for the complete app schema." />
        </Disclosure>
      </Card>
    </>
  );
}
