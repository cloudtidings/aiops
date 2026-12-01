import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { RefObject } from 'react';
import { datadogSites } from '../../../shared/migration';
import type { DatadogCredentials, GaugeMapping, MigrationPlan, MigrationResponse, SourceSelection, SourceSummary } from '../../../shared/migration';
import { createMigrationWorkflow, safeFabricUrl } from './migrationWorkflow';
import { migrationConfigured, migrationTransport } from './migrationTransport';

const newMapping = () => ({ id: crypto.randomUUID(), sourceMetric: '', targetMetric: '' });
type Workflow = ReturnType<typeof createMigrationWorkflow>;
export function DatadogMigration() {
  const [open, setOpen] = useState(false);
  return <section className="migration-entry" aria-labelledby="datadog-migration-title">
    <header><div><h2 id="datadog-migration-title">Migrate Datadog artifacts</h2><p>Preview a limited conversion, then opt in to create new native Fabric dashboards and stopped alerts.</p></div>
      <button type="button" aria-expanded={open} aria-controls="datadog-migration-workflow" onClick={() => setOpen(value => !value)}>{open ? 'Close & clear keys' : 'Connect & migrate'}</button>
    </header>
    {open && <div id="datadog-migration-workflow"><MigrationWorkflow/></div>}
  </section>;
}

function MigrationWorkflow() {
  const [workflow] = useState(() => createMigrationWorkflow(migrationTransport));
  const state = useSyncExternalStore(workflow.subscribe, workflow.getSnapshot);
  const [credentials, setCredentials] = useState<DatadogCredentials>({ site: 'datadoghq.com', apiKey: '', applicationKey: '' });
  const [selection, setSelection] = useState<SourceSelection[]>([]);
  const [databaseId, setDatabaseId] = useState('');
  const [mappings, setMappings] = useState<(GaugeMapping & { id: string })[]>(() => [newMapping()]);
  const [email, setEmail] = useState('');
  const [verified, setVerified] = useState(false);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    void migrationTransport.initialize().catch(() => { /* Explicit Connect provides safe error recovery. */ });
    return () => workflow.disconnect();
  }, [workflow]);
  function invalidate() { workflow.invalidate(); }
  function updateCredentials(next: DatadogCredentials) {
    setCredentials(next); workflow.invalidate(true); setSelection([]);
  }
  function disconnect() {
    workflow.disconnect();
    setCredentials({ site: 'datadoghq.com', apiKey: '', applicationKey: '' });
    setSelection([]);
  }
  const busy = !!state.busy;
  const canPreview = verified && !!databaseId && selection.length > 0 && selection.length <= 10
    && mappings.every(m => m.sourceMetric.trim() && m.targetMetric.trim())
    && (!selection.some(s => s.kind === 'monitor') || /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email));
  async function preview() {
    if (!canPreview) return;
    await workflow.preview(credentials, selection, { databaseId, gaugeMappings: mappings.map(({ sourceMetric, targetMetric }) => ({ sourceMetric, targetMetric })), notificationEmail: email });
    requestAnimationFrame(() => reviewHeading.current?.focus());
  }
  return <div className="migration-workflow" aria-label="Datadog to Fabric migration">
    <p className="warning">This is not full Datadog parity. Apply creates new items only in this app’s Fabric workspace. It never deletes or overwrites Datadog or target items. All migrated alerts are <strong>STOPPED</strong>; notification, schedule, no-data and recovery behavior require manual review.</p>
    <details><summary>Supported first-version conversion</summary>
      <p>Simple gauge metric timeseries / query_value widgets with one classic avg|min|max query; wildcard or exact service, env, version tag conjunctions; optional grouping by service. Simple ungrouped metric threshold alerts only (avg|min|max over last_Nm, &gt;, &gt;=, &lt; or &lt;=). Alert evaluation and notification semantics are approximate.</p>
      <p>Explicit mapping to a gauge in Fabric OTELMetrics is required. Verify units and meaning yourself. Formulas, arithmetic, rates, rollups, functions, counters, histograms, advanced monitor options and other artifact types remain manual. Unsupported items are not applied. Converted dashboards and alerts are partial adaptations, requiring separate acceptance.</p>
      <p>REST reads complete definitions for deterministic conversion. <a href="https://docs.datadoghq.com/mcp_server/tools/" target="_blank" rel="noreferrer">MCP discovery (new tab)</a> alone is not a lossless migration contract.</p>
    </details>
    <section aria-labelledby="migration-connect"><h3 id="migration-connect">1. Connect Fabric</h3>
      <p>Only existing KQL databases in this app’s workspace are eligible. No target URLs or arbitrary workspace IDs are accepted.</p>
      {!migrationConfigured && <p className="warning">Fabric migration connection is not configured in this build. The manual register, cost calculator and OTel planner remain available.</p>}
      <div className="migration-actions"><button type="button" disabled={!migrationConfigured || busy} onClick={() => void workflow.connect()}>{state.connected ? 'Reconnect / refresh databases' : 'Connect Fabric'}</button>
        <button type="button" disabled={busy} onClick={disconnect}>Disconnect & clear keys</button></div>
      {state.connected && !state.targets.length && <p className="warning">No KQL databases found in this workspace. Have the workspace owner prepare a database, then refresh.</p>}
    </section>
    <form autoComplete="off" onSubmit={event => { event.preventDefault(); setSelection([]); void workflow.inventory(credentials); }}>
      <fieldset disabled={!state.connected || busy}><legend>2. Read Datadog inventory</legend>
        <p>Use the correct site and API / application keys with dashboards_read and monitors_read scopes. Keys and source data stay in this workflow’s memory and are sent only to this app’s authenticated migration function, which calls Datadog. They are never saved in planner drafts, exports, URLs or browser telemetry. Closing or disconnecting clears this workflow’s keys.</p>
        <label className="field" htmlFor="migration-site"><span>Datadog site</span><select id="migration-site" value={credentials.site} onChange={event => updateCredentials({ ...credentials, site: event.target.value as DatadogCredentials['site'] })}>{datadogSites.map(site => <option key={site}>{site}</option>)}</select></label>
        {(['apiKey', 'applicationKey'] as const).map(key => <label className="field" htmlFor={`migration-${key}`} key={key}><span>{key === 'apiKey' ? 'Datadog API key' : 'Datadog application key'}</span>
          <input id={`migration-${key}`} type="password" autoComplete="off" spellCheck={false} autoCapitalize="none" maxLength={512} required value={credentials[key]} onChange={event => updateCredentials({ ...credentials, [key]: event.target.value })}/></label>)}
        <button type="submit" disabled={!credentials.apiKey.trim() || !credentials.applicationKey.trim()}>Read inventory</button>
      </fieldset>
    </form>
    {[...new Set(state.warnings)].map(warning => <p className="warning" key={warning}>{warning}</p>)}
    {state.loaded && <form onSubmit={event => { event.preventDefault(); void preview(); }}>
      <fieldset disabled={busy}><legend>3. Select artifacts & map gauges</legend>
        <ArtifactInventory items={state.items} selection={selection} onChange={next => { invalidate(); setSelection(next); }}/>
        <label className="field" htmlFor="migration-database"><span>Existing Fabric KQL database</span><select id="migration-database" required value={databaseId} onChange={event => { invalidate(); setDatabaseId(event.target.value); }}><option value="">Select a database</option>{state.targets.map(target => <option key={target.databaseId} value={target.databaseId}>{target.name}</option>)}</select></label>
        <p>Map exact metric names to Fabric OTELMetrics gauges. Mapping a name does not prove equivalent units, aggregation or meaning.</p>
        {mappings.map((mapping, index) => <div className="migration-mapping" key={mapping.id}>
          {(['sourceMetric', 'targetMetric'] as const).map(key => <label className="field" key={key} htmlFor={`migration-${key}-${index}`}><span>{key === 'sourceMetric' ? 'Datadog metric' : 'Fabric gauge metric'} {index + 1}</span><input id={`migration-${key}-${index}`} required maxLength={200} value={mapping[key]} spellCheck={false} onChange={event => { invalidate(); setVerified(false); setMappings(current => current.map((m, n) => n === index ? { ...m, [key]: event.target.value } : m)); }}/></label>)}
          <button type="button" disabled={mappings.length === 1} aria-label={`Remove metric mapping ${index + 1}`} onClick={() => { invalidate(); setVerified(false); setMappings(current => current.filter((_, n) => n !== index)); }}>Remove</button>
        </div>)}
        <button type="button" disabled={mappings.length >= 50} onClick={() => { invalidate(); setVerified(false); setMappings(current => [...current, newMapping()]); }}>Add metric mapping</button>
        <label className="field" htmlFor="migration-email"><span>Alert notification email {selection.some(s => s.kind === 'monitor') ? '(required)' : '(for alerts)'}</span><input type="email" autoComplete="off" id="migration-email" maxLength={254} required={selection.some(s => s.kind === 'monitor')} value={email} onChange={event => { invalidate(); setEmail(event.target.value); }}/><small>Native alert action recipient. Review manually before starting stopped alerts.</small></label>
        <label className="check"><input type="checkbox" checked={verified} onChange={event => { invalidate(); setVerified(event.target.checked); }}/>I verified the target metrics are gauges and checked their units and meaning.</label>
        <div className="migration-actions"><button className="primary-button" type="submit" disabled={!canPreview}>Preview conversion</button></div>
      </fieldset>
    </form>}
    {state.plan && <ApplyReview key={state.plan.hash} plan={state.plan} workflow={workflow} credentials={credentials} busy={busy} heading={reviewHeading}/>}
    <p role="status" aria-live="polite">{state.busy ? `${state.busy}…` : resultSummary(state.results)}</p>
    {state.error && <p className="warning" role="alert">{state.error}</p>}
    <MigrationResults results={state.results}/>
  </div>;
}

function ArtifactInventory({ items, selection, onChange }: { items: SourceSummary[]; selection: SourceSelection[]; onChange: (selection: SourceSelection[]) => void }) {
  const [search, setSearch] = useState('');
  if (!items.length) return <p>No dashboards or monitors were returned. Check the Datadog account and read scopes, then read inventory again.</p>;
  const visible = items.filter(item => `${item.name} ${item.kind} ${item.id}`.toLowerCase().includes(search.toLowerCase()));
  return <>
    <label className="field" htmlFor="migration-search"><span>Filter inventory</span><input id="migration-search" value={search} onChange={event => setSearch(event.target.value)} type="search"/></label>
    <p role="status">{selection.length} / 10 artifacts selected</p>
    <div className="migration-inventory" role="group" aria-label="Datadog artifacts">
      {visible.map(item => {
        const checked = selection.some(s => s.kind === item.kind && s.id === item.id);
        return <label className="check" key={`${item.kind}:${item.id}`}><input type="checkbox" checked={checked} disabled={!checked && selection.length >= 10}
          onChange={event => onChange(event.target.checked ? [...selection, { kind: item.kind, id: item.id }] : selection.filter(s => s.kind !== item.kind || s.id !== item.id))}/>
          <span>{item.name}<small>{item.kind} · {item.id}{item.sourceType ? ` · ${item.sourceType}` : ''}</small></span></label>;
      })}
      {!visible.length && <p>No artifacts match this filter.</p>}
    </div>
  </>;
}
function ApplyReview({ plan, workflow, credentials, busy, heading }: { plan: MigrationPlan; workflow: Workflow; credentials: DatadogCredentials; busy: boolean; heading: RefObject<HTMLHeadingElement | null> }) {
  const [confirmed, setConfirmed] = useState(false);
  const [acceptPartial, setAcceptPartial] = useState(false);
  const partial = plan.items.some(item => item.status === 'partial');
  const applicable = plan.items.some(item => item.status !== 'unsupported');
  return <section aria-label="Review migration preview">
    <h3 ref={heading} tabIndex={-1}>4. Review preview & explicitly apply</h3>
    <MigrationReview plan={plan}/>
    <form onSubmit={event => { event.preventDefault(); void workflow.apply(credentials, confirmed, acceptPartial); }}>
      <fieldset disabled={busy}><legend>Apply confirmation</legend>
        <label className="check"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)}/>I reviewed the queries and issues. Create new Fabric items in this app’s workspace; keep migrated alerts STOPPED.</label>
        {partial && <label className="check"><input type="checkbox" checked={acceptPartial} onChange={event => setAcceptPartial(event.target.checked)}/>I explicitly accept partial dashboard / alert adaptations and will review changed semantics and rebuild omitted content manually.</label>}
        {!applicable && <p className="warning">All selected artifacts are unsupported. Nothing can be applied; revise the selection or rebuild manually.</p>}
        <div className="migration-actions"><button className="primary-button" type="submit" disabled={!applicable || !confirmed || (partial && !acceptPartial)}>Apply new Fabric creates</button></div>
        <p>Apply re-fetches source definitions and rejects a changed preview. For source changes, preview again and re-confirm. Same-plan retries are idempotent; closing this panel does not undo creates already submitted.</p>
      </fieldset>
    </form>
  </section>;
}
type Results = NonNullable<MigrationResponse['results']>;
function resultSummary(results: Results): string {
  if (!results.length) return '';
  return `${results.filter(r => r.status === 'created').length} created, ${results.filter(r => r.status === 'exists').length} already exist, ${results.filter(r => r.status === 'failed').length} failed. Review each result below.`;
}
function MigrationResults({ results }: { results: Results }) {
  if (!results.length) return null;
  return <section aria-label="Migration results"><h3>Fabric results</h3><ul>{results.map(result => {
    const url = safeFabricUrl(result.url);
    return <li key={`${result.kind}:${result.id}`}><strong>{result.name}</strong> · {result.status}{result.status === 'failed'
      ? <p>Creation failed. Check workspace permissions and capacity, then retry the same preview. Some other items may already exist.</p>
      : url && <> · <a href={url} target="_blank" rel="noreferrer">Open Fabric item (new tab)</a></>}</li>;
  })}</ul><p>Review dashboard output and alert queries, evaluation, recipients, schedules, no-data and recovery semantics in Fabric. Alerts remain stopped until manually reviewed and started.</p></section>;
}

function MigrationReview({ plan }: { plan: MigrationPlan }) {
  const [error, setError] = useState('');
  function download() {
    try {
      // Only the server plan. Never include request credentials, input state or raw definitions.
      const url = URL.createObjectURL(new Blob([JSON.stringify(plan, null, 2)], { type: 'application/json' }));
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      const link = document.createElement('a'); link.href = url; link.download = 'fabric-migration-plan.json'; link.click();
      setError('');
    } catch { setError('Plan download could not start. Retry the download.'); }
  }
  return <>
    <p>Server preview · version {plan.version}. Unsupported artifacts are skipped. Partial content is not full fidelity.</p>
    {[...new Set(plan.warnings)].map(warning => <p className="warning" key={warning}>{warning}</p>)}
    {plan.items.map(item => <article className="migration-review-item" key={`${item.kind}:${item.id}`}>
      <h4>{item.name} · {item.status}</h4><p>{item.kind} · {item.id}</p>
      {!!item.issues.length && <ul>{[...new Set(item.issues)].map(issue => <li key={issue}>{issue}</li>)}</ul>}
      {item.queries.length ? [...new Set(item.queries)].map((query, index) => <pre key={query} tabIndex={0} aria-label={`KQL preview ${index + 1} for ${item.name}`}><code>{query}</code></pre>) : <p>No supported KQL query generated.</p>}
    </article>)}
    <button type="button" onClick={download}>Download server plan JSON</button>
    {error && <p role="alert">{error}</p>}
  </>;
}
