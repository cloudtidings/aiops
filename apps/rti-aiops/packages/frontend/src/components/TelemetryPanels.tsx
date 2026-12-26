import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ArrowRight, Bell, MessagesSquare, Send, Sparkles, Zap } from 'lucide-react';
import { formatClock } from '../../../../../telemetry/client/format.ts';
import type { SourceLog } from '../lib/evidence';
import { SIGNAL_LABEL } from '../lib/fabric';
import { logPrompts, matchLogs, type Proposal } from '../lib/insights';
import { href, paths } from '../lib/router';
import { Reading } from './SourcePanel';
import { Button, Card, LinkButton } from './ui';

export function Condition({ proposal }: { proposal: Proposal }) {
  return <>{SIGNAL_LABEL[proposal.signal]} at or {proposal.below ? 'below' : 'above'} {proposal.threshold} over {proposal.windowMinutes} min</>;
}

export function Analysis({ proposals, analyze, previewReview }: {
  proposals: Proposal[] | null;
  analyze: () => void;
  previewReview?: (id: number) => void;
}) {
  const drafts = proposals?.filter((item) => previewReview || item.hasOtel) ?? [];
  const subtitle = previewReview
    ? proposals ? 'Simulated drafts. The 10-minute p95 is estimated from five-minute request buckets. No pages sent or rules published.'
      : 'Simulate a review of both sources to propose on-call Pages and Fabric Activator rules.'
    : proposals ? 'Estimates from published thresholds and recorded request buckets, not Activator runs. Multi-bucket p95 values are approximate. No pages or alerts created.'
      : 'Check recent requests against on-call thresholds to propose Pages and draft Activator rules. This is a local, rule-based analysis.';
  return (
    <Card className="analysis" icon={Sparkles} title={previewReview ? 'AI analysis' : 'Telemetry analysis'} subtitle={subtitle}
      actions={!proposals && (
        <Button variant="primary" onClick={analyze} icon={<Sparkles size={17} aria-hidden />}>Analyze telemetry</Button>
      )}>
      <div aria-live="polite">
        {proposals && (proposals.length ? (
          <div className="split proposals grid grid--split">
            <section>
              <h3><Bell size={16} aria-hidden /> Proposed Pages ({proposals.length})</h3>
              {proposals.map((item) => (
                <div key={item.id} className="proposal">
                  <span className="tag badge badge--info">P{item.priority}</span>
                  <div><strong>{item.title}</strong><p>{item.team} &middot; {item.observed} observed</p>
                    {!previewReview && !item.hasOtel && <p>Mirror only. No recent OTELTraces for this service.</p>}
                  </div>
                  {previewReview ? (
                    <Button size="sm" onClick={() => previewReview(item.id)} aria-label={`Review ${item.service} with SRE`}>Review with SRE</Button>
                  ) : item.pageId != null ? (
                    <LinkButton size="sm" href={href(paths.page(item.pageId))} aria-label={`Review ${item.service} with SRE`}>Review with SRE</LinkButton>
                  ) : <LinkButton size="sm" href={href(paths.rule(item.id))}>Review monitor</LinkButton>}
                </div>
              ))}
            </section>
            <section>
              <h3><Zap size={16} aria-hidden /> Draft Activator rules ({drafts.length})</h3>
              {drafts.map((item) => (
                <div key={item.id} className="proposal">
                  <div><strong>{item.service}: <Condition proposal={item} /></strong>
                    <p>{item.source} &middot; {previewReview ? `Notify ${item.team} in Teams` : 'Review OTELTraces and recipients before saving'}</p>
                  </div>
                  {!previewReview && <LinkButton size="sm" href={href(paths.ruleNew(item.id))}>Review draft</LinkButton>}
                </div>
              ))}
            </section>
          </div>
        ) : <p>{previewReview ? 'No sample signals crossed an alert threshold.'
          : 'No recent requests with a measurable alert threshold breach. Missing or low-volume data does not confirm service health.'}</p>)}
      </div>
    </Card>
  );
}

export function LogTrail({ rows }: { rows: SourceLog[] }) {
  return (
    <ol className="trail">
      {rows.map((row, index) => (
        <li key={`${row.source}-${row.t}-${index}`}>
          <div className="muted"><time dateTime={row.t}>{formatClock(row.t, false)}</time> UTC &middot; {row.source} &middot; {row.service}</div>
          <Reading row={row} />
          {row.traceId && <div className="small muted">Trace <code>{row.traceId}</code></div>}
        </li>
      ))}
    </ol>
  );
}

export function LogConversation({ logs, questions, ask, clear, nativeLink, preview = false }: {
  logs: SourceLog[];
  questions: string[];
  ask: (question: string) => void;
  clear?: () => void;
  nativeLink?: ReactNode;
  preview?: boolean;
}) {
  const [input, setInput] = useState('');
  const conversation = useRef<HTMLDivElement>(null);
  const answers = useMemo(() => questions.map((question) => matchLogs(logs, question)), [logs, questions]);
  const prompts = useMemo(() => logPrompts(logs), [logs]);
  useEffect(() => {
    const chat = conversation.current;
    if (chat) chat.scrollTop = chat.scrollHeight;
  }, [questions]);

  return (
    <div className="split agent grid grid--main">
      <Card icon={MessagesSquare} title="Log conversation"
        actions={clear && questions.length > 0 && <Button size="sm" onClick={clear}>Clear conversation</Button>}
        subtitle={preview ? 'Simulated replies from sample logs only. Questions stay in this tab.'
          : 'Search the logs already loaded in this tab. Matches update with the data. Nothing is sent to an agent.'}>
        <div className="conversation" role="log" ref={conversation} aria-label={preview ? 'Sample log conversation' : 'Log conversation'} tabIndex={0}>
          <p>Search by service, severity, message or trace ID.</p>
          {!logs.length && <p>No logs loaded for this window. Refresh telemetry or check the sources in Settings.</p>}
          {questions.map((question, index) => {
            const rows = answers[index];
            return (
              <div key={index}>
                <p className="question">{question}</p>
                <strong>{preview ? 'Data Agent' : 'Local log search'}</strong>
                {rows.length ? (
                  <>
                    <p>{rows.length} matching log {rows.length === 1 ? 'entry' : 'entries'}{rows.length > 20 ? ', latest 20 shown' : ''}, in time order.</p>
                    <LogTrail rows={rows.slice(-20)} />
                  </>
                ) : <p>No matching {preview ? 'sample' : 'loaded'} logs. Try a different service or term.</p>}
              </div>
            );
          })}
        </div>
        <form onSubmit={(event) => { event.preventDefault(); ask(input); setInput(''); }}>
          <input className="input" aria-label={preview ? 'Ask about sample logs' : 'Ask about the logs'} placeholder="Ask about the logs..." maxLength={256}
            autoComplete="off" value={input} onChange={(event) => setInput(event.target.value)} />
          <Button type="submit" variant="primary" disabled={!input.trim() || !logs.length} icon={<Send size={16} aria-hidden />}>Ask</Button>
        </form>
      </Card>
      <div className="stack">
        <Card title="Try a question" icon={Sparkles} className="prompts">
          {prompts.map((question) => (
            <Button key={question} disabled={!logs.length} onClick={() => ask(question)}>{question}<ArrowRight size={15} aria-hidden /></Button>
          ))}
        </Card>
        {nativeLink}
      </div>
    </div>
  );
}
