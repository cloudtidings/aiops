import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Activity, ArrowRight, Bell, Bot, ChartNoAxesCombined, Clock3, Cloud, Database, FlaskConical,
  GitFork, ListChecks, MessagesSquare, RotateCcw, Workflow,
} from 'lucide-react';
import { SourcePanel } from './components/SourcePanel';
import { Analysis, Condition, LogConversation, LogTrail } from './components/TelemetryPanels';
import { Button, Card } from './components/ui';
import type { Proposal } from './lib/insights';
import { analyzeTelemetry, eventhouse, findLogs, logs, mirror, sample, traceId } from './lib/preview';
import { href, navigate, useHash } from './lib/router';
import './styles/preview.css';

const sections = [
  { path: '/', name: 'Telemetry', title: 'Telemetry overview', icon: ChartNoAxesCombined },
  { path: '/data-agent', name: 'Data Agent', title: 'Fabric Data Agent', icon: MessagesSquare },
  { path: '/sre-agent', name: 'SRE Agent', title: 'SRE Agent handoff', icon: Bot },
];
const shortTrace = traceId.slice(0, 8);
const traceQuestion = `What happened on trace ${shortTrace}?`;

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
              previewReview={(id) => { setSelectedId(id); navigate('/sre-agent'); }} />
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
        {section?.path === '/data-agent' && <LogConversation preview logs={logs} questions={questions} ask={ask} />}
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
