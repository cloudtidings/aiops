import { useRef, useState } from 'react';
import { Activity, ListChecks, RefreshCw, Search, Wrench } from 'lucide-react';
import type { MirrorInventory } from '@telemetry';
import {
  GUID, mirrorCommand, readMirrorResult, type MirrorAction, type MirrorResult, type MirrorStatus,
} from '../../../functions/src/mirror-contract.ts';
import type { OnCall } from '../lib/oncall';
import { rayfinClient, rayfinOptions } from '../lib/rayfin';
import { href, paths } from '../lib/router';
import { utcText } from '../lib/sreContext';
import { Button, Card, CodeBlock, Dialog, Disclosure, Field } from './ui';

const operations = [
  { action: 'status', label: 'Get mirroring status', icon: Activity, doc: 'monitoring/get-mirroring-status' },
  { action: 'tables', label: 'List tables mirroring status', icon: ListChecks, doc: 'monitoring/list-tables-mirroring-status' },
  { action: 'refresh', label: 'Refresh catalog metadata', icon: RefreshCw, doc: 'refresh/refresh-catalog-metadata' },
] as const;

type Discovery = Extract<MirrorResult, { action: 'catalogs' }>;
type Outcome = Exclude<MirrorResult, Discovery>;

function Status({ row }: { row: MirrorStatus }) {
  const tone = row.errorCode || row.status === 'Failed' ? 'danger' : row.status === 'Running' ? 'success' : 'warning';
  return <><span className={`badge badge--${tone}`}>{row.status}</span>{row.errorCode && <> {row.errorCode}</>}</>;
}

function syncTime(value: string | null) {
  return value ? <time dateTime={value}>{utcText(value)}</time> : 'Not reported';
}

function Result({ result, inventory }: { result: Outcome; inventory?: MirrorInventory }) {
  if (result.action === 'error') return <p className="field__error" role="alert">{result.message}</p>;
  if (result.action === 'refresh') return (
    <p role="status">{result.state === 'completed'
      ? 'Fabric completed the metadata refresh. Check mirroring and table statuses again.'
      : 'Fabric accepted the refresh. Completion is not confirmed. Check mirroring status before retrying.'}</p>
  );
  if (result.action === 'status') return (
    <p role="status">Catalog: <Status row={result.status} /> Last sync attempt: {syncTime(result.status.lastSyncDateTime)}</p>
  );
  const { tables } = result;
  if (!tables.length) return <p role="status">Fabric returned no table statuses. Check the source scope and allow time for the first sync.</p>;
  const registered = inventory?.state === 'ready' ? new Set(inventory.registered) : null;
  return (
    <>
      <p role="status">{tables.filter((row) => row.status === 'Running').length} of {tables.length} tables running.</p>
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Mirrored tables">
        <table className="table table--cards" aria-label="Table mirroring status">
          <thead><tr>
            <th scope="col">Table</th><th scope="col">Status</th><th scope="col">Last sync attempt</th><th scope="col">Last update</th>
            {registered && <th scope="col">Name in Eventhouse</th>}
          </tr></thead>
          <tbody>
            {tables.map((row) => (
              <tr key={`${row.schemaName}.${row.name}`}>
                <td data-label="Table">{row.schemaName}.{row.name}</td>
                <td data-label="Status"><Status row={row} /></td>
                <td data-label="Last sync attempt">{syncTime(row.lastSyncDateTime)}</td>
                <td data-label="Last update">{syncTime(row.lastUpdateDateTime)}</td>
                {registered && <td data-label="Name in Eventhouse">{registered.has(row.name) ? 'Yes' : 'No'}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function MirrorTroubleshooting({ session, inventory }: { session: OnCall['liveAlerts']; inventory?: MirrorInventory }) {
  const [workspaceId, setWorkspaceId] = useState<string>(rayfinOptions.workspaceId || __FABRIC_TARGET__?.workspaceId || '');
  const [catalogId, setCatalogId] = useState('');
  const [discovery, setDiscovery] = useState<Discovery>();
  const [result, setResult] = useState<Outcome>();
  const [busy, setBusy] = useState<MirrorAction>();
  const [confirm, setConfirm] = useState(false);
  const inFlight = useRef(false);
  const validWorkspace = GUID.test(workspaceId);
  const validTarget = validWorkspace && GUID.test(catalogId);
  const connected = session.configured && session.connected;
  const selected = discovery?.catalogs.find((item) => item.id === catalogId);
  const database = import.meta.env.VITE_KUSTO_DATABASE || 'the app database';

  async function run(action: MirrorAction, confirmed = false) {
    if (inFlight.current) return;
    if (action === 'refresh' && !confirmed) {
      setConfirm(true);
      return;
    }
    setConfirm(false);
    if (!rayfinClient?.auth.getSession()?.isAuthenticated) {
      setResult({ action: 'error', message: 'Sign in to Fabric before running a catalog command.' });
      return;
    }
    inFlight.current = true;
    setBusy(action);
    setResult(undefined);
    try {
      const request = JSON.stringify({ action, workspaceId, catalogId: action === 'catalogs' ? '' : catalogId, confirmed });
      const output = await rayfinClient.functions.catalogMirroring.invoke({ request }, { timeoutMs: 90_000 });
      const response = readMirrorResult(action, output);
      if (response.action === 'catalogs') {
        const { catalogs } = response;
        setDiscovery(response);
        setCatalogId(catalogs.length === 1 ? catalogs[0].id : catalogs.find((item) => item.id === catalogId)?.id ?? '');
      } else {
        setResult(response);
      }
    } catch {
      setResult({ action: 'error', message: action === 'refresh'
        ? 'The refresh outcome is unknown. Check mirroring status before retrying.'
        : 'No valid response from the catalog function. Check Fabric sign-in and the Functions deployment.' });
    } finally {
      inFlight.current = false;
      setBusy(undefined);
    }
  }

  return (
    <Card className="mirror-tools" title="Troubleshooting" icon={Wrench} subtitle="Azure Monitor mirror"
      actions={connected
        ? <Button disabled={!!busy || !validWorkspace} icon={<Search size={14} aria-hidden />} onClick={() => void run('catalogs')}>Find catalogs</Button>
        : session.configured && <Button disabled={session.loading} onClick={() => void session.connect()}>Sign in to Fabric</Button>}>
      <div className="callout">
        <div>
          {inventory?.state === 'ready' ? (
            <p><strong>{inventory.registered.length} external tables found in {database}.</strong>
              {!inventory.registered.length && <> Ask the deployment operator to rerun catalog sync to create missing OneLake shortcuts in this database, then refresh <a href={href(paths.overview())}>Overview</a>.</>}
            </p>
          ) : <p>{inventory?.state === 'error' ? 'Could not list Eventhouse tables. Check read access and refresh Overview.' : 'Eventhouse registrations are only checked with live combined inputs.'}</p>}
          <p className="small">Refreshing metadata does not create Eventhouse shortcuts or backfill logs. A matching table name alone does not confirm the catalog, acceleration or read access.</p>
        </div>
      </div>
      <p className="muted small">{!session.configured ? 'Rayfin is not configured. Use the Azure CLI commands below.'
        : connected ? "Find catalogs or enter an item ID. Refresh requires a signed-in account allowed by the app's refresh policy and uses the app owner's Fabric permissions."
          : 'Sign in to Fabric to find catalogs and run commands, or use the Azure CLI below.'}</p>
      {!connected && session.error && <p className="field__error" role="alert">{session.error}</p>}
      <div className="grid grid--split">
        <Field label="Fabric workspace ID" htmlFor="mirror-workspace">
          <input id="mirror-workspace" className="input" value={workspaceId} readOnly={session.configured} disabled={!!busy}
            aria-invalid={!!workspaceId && !validWorkspace} spellCheck={false}
            onChange={(event) => { setWorkspaceId(event.target.value.trim()); setResult(undefined); }} />
          {workspaceId && !validWorkspace && <p className="field__error">Use a valid workspace ID.</p>}
        </Field>
        <Field label="Mirrored catalog" htmlFor="mirror-catalog" hint={selected?.id ?? 'Use the catalog item ID, not the connection ID.'}>
          {discovery?.catalogs.length ? (
            <select className="select" id="mirror-catalog" value={catalogId} disabled={!!busy}
              onChange={(event) => { setCatalogId(event.target.value); setResult(undefined); }}>
              <option value="">Select an Azure Monitor catalog</option>
              {discovery.catalogs.map((item) => <option key={item.id} value={item.id}>{item.displayName}</option>)}
            </select>
          ) : (
            <input id="mirror-catalog" className="input" value={catalogId} disabled={!!busy} placeholder="Catalog item ID"
              aria-invalid={!!catalogId && !GUID.test(catalogId)} spellCheck={false}
              onChange={(event) => { setCatalogId(event.target.value.trim()); setResult(undefined); }} />
          )}
          {catalogId && !GUID.test(catalogId) && <p className="field__error">Use a valid catalog item ID.</p>}
        </Field>
      </div>
      {discovery && !discovery.catalogs.length && <p role="status">No Azure Monitor catalogs were visible in this workspace.</p>}
      <div className="filters" role="group" aria-label="Catalog actions">
        {operations.map(({ action, label, icon: Icon }) => (
          <Button key={action} icon={<Icon size={14} aria-hidden />} onClick={() => void run(action)}
            disabled={!connected || !validTarget || !!busy || (action === 'refresh' && !!discovery?.refreshIssue)}>{label}</Button>
        ))}
      </div>
      {discovery?.refreshIssue && <p className="muted small">{discovery.refreshIssue}</p>}
      {busy && <p role="status" aria-busy="true">{busy === 'refresh' ? 'Waiting for Fabric to refresh metadata...' : 'Reading catalog information...'}</p>}
      {result && <Result result={result} inventory={inventory} />}
      <Disclosure summary="Copy Azure CLI commands">
        <p className="small">Run as your own Azure CLI identity after <code>az login</code>. A list command returns one page; the app follows all pages.</p>
        {!validWorkspace ? <p>Enter a Fabric workspace ID above.</p> : !validTarget ? (
          <CodeBlock language="Azure CLI" title="List mirrored catalogs" code={mirrorCommand('catalogs', workspaceId, '')}
            note="Enter the matching item ID above to generate the status and refresh commands." />
        ) : operations.map(({ action, label }) => (
          <CodeBlock key={action} language="Azure CLI" title={label} code={mirrorCommand(action, workspaceId, catalogId)}
            note={action === 'refresh' && 'POST changes catalog metadata. A 202 response means accepted, not completed.'} />
        ))}
      </Disclosure>
      <div className="filters small">
        Microsoft Learn:
        {operations.map(({ action, label, doc }) => (
          <a key={action} href={`https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/${doc}?tabs=HTTP`} target="_blank" rel="noreferrer">{label}</a>
        ))}
      </div>
      {confirm && (
        <Dialog title="Refresh catalog metadata?" onClose={() => setConfirm(false)} onSubmit={() => void run('refresh', true)}
          footer={<><Button onClick={() => setConfirm(false)}>Cancel</Button><Button variant="primary" type="submit">Confirm refresh</Button></>}>
          <p className="wrap">Refresh {selected?.displayName ?? 'catalog'} ({catalogId}) in workspace {workspaceId} using the permissions of the app owner.</p>
          <p>This updates table metadata in Fabric. It does not register tables in {database}.</p>
        </Dialog>
      )}
    </Card>
  );
}
