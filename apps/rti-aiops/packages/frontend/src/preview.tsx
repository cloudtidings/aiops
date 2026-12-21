import { StrictMode, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Activity, ArrowRight, Bell, Bot, ChartNoAxesCombined, Clock3, Cloud, Database, FlaskConical,
  GitFork, ListChecks, MessagesSquare, RotateCcw, Send, Sparkles, Workflow, Zap, type LucideIcon,
} from 'lucide-react';
import { formatClock, formatPercent } from '../../../../telemetry/client/format.ts';
import { Button, Card } from './components/ui';
import { SIGNAL_LABEL } from './lib/fabric';
import { analyzeTelemetry, eventhouse, findLogs, mirror, sample, traceId, type Proposal, type SampleRow } from './lib/preview';
import { href, navigate, useHash } from './lib/router';
import './styles/preview.css';

const sections = [
  { path: '/', name: 'Telemetry', title: 'Telemetry overview', icon: ChartNoAxesCombined },
  { path: '/data-agent', name: 'Data Agent', title: 'Fabric Data Agent', icon: MessagesSquare },
  { path: '/sre-agent', name: 'SRE Agent', title: 'SRE Agent handoff', icon: Bot },
];
const shortTrace = traceId.slice(0, 8);
const traceQuestion = `What happened on trace ${shortTrace}?`;

function Reading({ row }: { row: SampleRow }) {
  if ('requests' in row) return <>{row.errors} of {row.requests} failed <span className="detail">p95 {row.p95} ms</span></>;
  if ('body' in row) return <><span className={`level ${row.severity}`}>{row.severity}</span> {row.body}</>;
  return <>{row.name} <span className="detail">{row.value} {row.unit}</span></>;
}

function SourcePanel({ title, icon, rows }: { title: string; icon: LucideIcon; rows: SampleRow[] }) {
  const buckets = rows.filter((row) => 'requests' in row);
  const requests = buckets.reduce((total, row) => total + row.requests, 0);
  const errors = buckets.reduce((total, row) => total + row.errors, 0);
  return (
    <Card title={title} icon={icon} actions={<span className="muted">{rows.length} rows</span>} flush>
      <dl className="stats">
        <div><dt>Requests</dt><dd>{requests.toLocaleString()}</dd></div>
        <div><dt>Failed</dt><dd>{errors}</dd></div>
        <div><dt>Error rate</dt><dd>{formatPercent(errors / requests, 1)}</dd></div>
      </dl>
      <div className="table-wrap" tabIndex={0} role="region" aria-label={`${title} sample data`}>
        <table aria-label={title}>
          <thead><tr><th scope="col">UTC</th><th scope="col">Table</th><th scope="col">Service</th><th scope="col">Signal</th></tr></thead>
          <tbody>
            {rows.map((row) => (
              <tr key={`${row.source}-${row.t}`}>
                <td><time dateTime={row.t}>{formatClock(row.t, false)}</time></td>
                <td><code>{row.source}</code></td>
                <td>{row.service}</td>
                <td><Reading row={row} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Condition({ proposal }: { proposal: Proposal }) {
  return <>{SIGNAL_LABEL[proposal.signal]} at or above {proposal.threshold} over {proposal.windowMinutes} min</>;
}

function Analysis({ proposals, analyze, review }: {
  proposals: Proposal[] | null;
  analyze: () => void;
  review: (id: number) => void;
}) {
  return (
    <Card className="analysis" icon={Sparkles} title="AI analysis"
      subtitle={proposals
        ? 'Simulated drafts. The 10-minute p95 is estimated from five-minute request buckets. No pages sent or rules published.'
        : 'Simulate a review of both sources to propose on-call Pages and Fabric Activator rules.'}
      actions={!proposals && (
        <Button variant="primary" onClick={analyze} icon={<Sparkles size={17} aria-hidden />}>Analyze telemetry</Button>
      )}>
      <div aria-live="polite">
        {proposals && (proposals.length ? (
          <div className="split proposals">
            <section>
              <h3><Bell size={16} aria-hidden /> Proposed Pages ({proposals.length})</h3>
              {proposals.map((item) => (
                <div key={item.id} className="proposal">
                  <span className="tag">P{item.priority}</span>
                  <div><strong>{item.title}</strong><p>{item.team} &middot; {item.observed} observed</p></div>
                  <Button size="sm" onClick={() => review(item.id)} aria-label={`Review ${item.service} with SRE`}>Review with SRE</Button>
                </div>
              ))}
            </section>
            <section>
              <h3><Zap size={16} aria-hidden /> Draft Activator rules ({proposals.length})</h3>
              {proposals.map((item) => (
                <div key={item.id} className="proposal">
                  <div><strong>{item.service}: <Condition proposal={item} /></strong>
                    <p>{item.source} &middot; Notify {item.team} in Teams</p>
                  </div>
                </div>
              ))}
            </section>
          </div>
        ) : <p>No sample signals crossed an alert threshold.</p>)}
      </div>
    </Card>
  );
}

function LogTrail({ rows }: { rows: ReturnType<typeof findLogs> }) {
  return (
    <ol className="trail">
      {rows.map((row) => (
        <li key={`${row.source}-${row.t}`}>
          <div className="muted"><time dateTime={row.t}>{formatClock(row.t, false)}</time> UTC &middot; {row.source} &middot; {row.service}</div>
          <Reading row={row} />
        </li>
      ))}
    </ol>
  );
}

function DataAgent({ questions, ask }: { questions: string[]; ask: (question: string) => void }) {
  const [input, setInput] = useState('');
  const conversation = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const chat = conversation.current;
    if (chat) chat.scrollTop = chat.scrollHeight;
  }, [questions]);

  return (
    <div className="split agent">
      <Card icon={MessagesSquare} title="Log conversation" subtitle="Simulated replies from sample logs only. Questions stay in this tab.">
        <div className="conversation" role="log" ref={conversation} aria-label="Sample log conversation" tabIndex={0}>
          <p>Search by service, severity, message or trace ID. I can match entries across the mirror and Eventhouse.</p>
          {questions.map((question, index) => {
            const rows = findLogs(question);
            return (
              <div key={index}>
                <p className="question">{question}</p>
                <strong>Data Agent</strong>
                {rows.length ? (
                  <>
                    <p>{rows.length} matching log {rows.length === 1 ? 'entry' : 'entries'}, in time order.</p>
                    <LogTrail rows={rows} />
                  </>
                ) : <p>No matching sample logs. Try a service like checkout or a term like timeout.</p>}
              </div>
            );
          })}
        </div>
        <form onSubmit={(event) => { event.preventDefault(); ask(input); setInput(''); }}>
          <input aria-label="Ask about sample logs" placeholder="Ask about the logs..." value={input} onChange={(event) => setInput(event.target.value)} />
          <Button type="submit" variant="primary" disabled={!input.trim()} icon={<Send size={16} aria-hidden />}>Ask</Button>
        </form>
      </Card>
      <Card title="Try a question" icon={Sparkles} className="prompts">
        {['Show checkout errors', traceQuestion, 'Show warnings from Azure Monitor', 'Find payment timeouts'].map((question) => (
          <Button key={question} onClick={() => ask(question)}>{question}<ArrowRight size={15} aria-hidden /></Button>
        ))}
      </Card>
    </div>
  );
}

function SreHandoff({ proposals, selectedId, select, reviewed, investigate, inspect }: {
  proposals: Proposal[];
  selectedId: number | undefined;
  select: (id: number) => void;
  reviewed: number[];
  investigate: (id: number) => void;
  inspect: () => void;
}) {
  const page = proposals.find((item) => item.id === selectedId) ?? proposals[0];
  if (!page) {
    return (
      <Card title="Start with a proposed Page" icon={Bell}>
        <p>Analyze the telemetry sample, then choose a Page to review with the simulated SRE Agent.</p>
        <a href={href('/')}>Go to telemetry <ArrowRight size={15} aria-hidden /></a>
      </Card>
    );
  }
  const hasFindings = reviewed.includes(page.id);
  return (
    <div className="split agent">
      <Card title="Investigation preview" icon={Bot} subtitle="Review only. No Azure SRE Agent thread is created and no one is paged.">
        <label>Proposed Page
          <select value={page.id} onChange={(event) => select(Number(event.target.value))}>
            {proposals.map((item) => <option key={item.id} value={item.id}>P{item.priority} - {item.title}</option>)}
          </select>
        </label>
        <dl className="context">
          <dt>Owner</dt><dd>{page.team}</dd>
          <dt>Signal</dt><dd>{page.source} &middot; {page.observed} observed</dd>
          <dt>Draft rule</dt><dd><Condition proposal={page} /></dd>
          <dt>Trace ID</dt><dd><code>{traceId}</code></dd>
        </dl>
        <Button variant="primary" icon={<ListChecks size={17} aria-hidden />} onClick={() => investigate(page.id)} disabled={hasFindings}>
          Simulate investigation
        </Button>
        <div role="status">
          {hasFindings && (
            <div className="finding">
              <h3>Simulated SRE findings</h3>
              <p>The payment authorization timed out two seconds before checkout returned HTTP 504 on the same trace. A downstream delay is possible, but one trace cannot establish the cause.</p>
              <strong>Next check for {page.team}</strong>
              <p>{page.service === 'payment'
                ? 'Compare authorization span durations with payment provider latency during the second five-minute bucket.'
                : 'Check other failed checkout traces for the same payment timeout and compare the retry counts.'}</p>
            </div>
          )}
        </div>
      </Card>
      <Card title={`Trace ${shortTrace}`} icon={GitFork} subtitle="Evidence from both sources">
        <LogTrail rows={findLogs(traceId)} />
        <Button onClick={inspect} icon={<MessagesSquare size={16} aria-hidden />}>Inspect in Data Agent</Button>
      </Card>
    </div>
  );
}

function Preview() {
  const hash = useHash() || href('/');
  const section = sections.find((item) => href(item.path) === hash);
  const [proposals, setProposals] = useState<Proposal[] | null>(null);
  const [selectedId, setSelectedId] = useState<number>();
  const [reviewed, setReviewed] = useState<number[]>([]);
  const [questions, setQuestions] = useState<string[]>([]);

  useEffect(() => {
    document.title = `${section?.name ?? 'Not found'} | RTI AIOps preview`;
    window.scrollTo(0, 0);
  }, [section]);

  function ask(question: string) {
    if (!question.trim()) return;
    setQuestions((history) => [...history, question.trim()]);
    navigate('/data-agent');
  }

  function reset() {
    setQuestions([]);
    setProposals(null);
    setSelectedId(undefined);
    setReviewed([]);
    navigate('/');
  }

  const inspect = () => ask(traceQuestion);
  return (
    <>
      <header className="masthead">
        <div className="container">
          <div className="brand"><Activity size={23} aria-hidden /> RTI AIOps</div>
          <nav aria-label="Preview">
            {sections.map(({ path, name, icon: Icon }) => (
              <a key={path} href={href(path)} aria-current={section?.path === path ? 'page' : undefined}>
                <Icon size={17} aria-hidden /> {name}
              </a>
            ))}
          </nav>
          <span className="tag"><FlaskConical size={15} aria-hidden /> Sample data</span>
          <Button variant="subtle" size="sm" icon={<RotateCcw size={15} aria-hidden />} onClick={reset}>Reset</Button>
        </div>
      </header>
      <main className="container">
        <div className="heading">
          <h1>{section?.title ?? 'Page not found'}</h1>
          <span><Clock3 size={16} aria-hidden /> 18 Jun 2026 &middot; 14:00 - 14:10 UTC</span>
        </div>
        {section?.path === '/' && (
          <>
            <Analysis proposals={proposals} analyze={() => setProposals(analyzeTelemetry(sample))}
              review={(id) => { setSelectedId(id); navigate('/sre-agent'); }} />
            <div className="split">
              <SourcePanel title="Azure Monitor mirror" icon={Cloud} rows={mirror} />
              <SourcePanel title="OpenTelemetry Eventhouse" icon={Database} rows={eventhouse} />
            </div>
            <Card className="linked" icon={Workflow} title={`Shared trace ${shortTrace}`}
              subtitle="Follow the payment timeout through to the checkout failure."
              actions={<Button onClick={inspect} icon={<MessagesSquare size={16} aria-hidden />}>Trace in Data Agent</Button>}>
              {null}
            </Card>
          </>
        )}
        {section?.path === '/data-agent' && <DataAgent questions={questions} ask={ask} />}
        {section?.path === '/sre-agent' && (
          <SreHandoff proposals={proposals ?? []} selectedId={selectedId} select={setSelectedId} inspect={inspect}
            reviewed={reviewed} investigate={(id) => setReviewed([...reviewed, id])} />
        )}
        {!section && <a href={href('/')}>Return to telemetry</a>}
        <footer>Rayfin preview &middot; Sample data and simulated agents only. No live alerts, messages or cloud changes.</footer>
      </main>
    </>
  );
}

createRoot(document.getElementById('root')!).render(<StrictMode><Preview /></StrictMode>);
