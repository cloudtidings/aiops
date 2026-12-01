import { datadogSites } from '../../../shared/migration.ts';
import type { DatadogCredentials, MigrationRequest, MigrationResponse, SourceSelection, SourceSummary } from '../../../shared/migration.ts';
import { CONVERTER, convert, digest, GUID, MigrationError, requireThat, sourceConfig, validateOptions } from './convert.ts';
import type { Source, Target } from './convert.ts';

const API = 'https://api.fabric.microsoft.com/v1';
type Item = { id: string; displayName: string; description?: string; type: string };
export function appCoordinates(baseUrl: string) {
  const url = new URL(baseUrl);
  const match = url.pathname.match(/\/workspaces\/([0-9a-f-]{36})\/appbackends\/([0-9a-f-]{36})\/?$/i);
  requireThat(url.protocol === 'https:' && url.hostname.endsWith('.pbidedicated.windows.net') && match && GUID.test(match[1]) && GUID.test(match[2]), 'Cannot resolve this Fabric app workspace.');
  return { workspaceId: match[1], appId: match[2] };
}
function credentials(value: DatadogCredentials) {
  requireThat(value && datadogSites.includes(value.site), 'Choose a supported Datadog site.');
  requireThat(typeof value.apiKey === 'string' && typeof value.applicationKey === 'string'
    && /^[A-Za-z0-9_-]{20,200}$/.test(value.apiKey) && /^[A-Za-z0-9_-]{20,200}$/.test(value.applicationKey), 'Provide a Datadog API key and a scoped application key. Keys stay in memory and are not saved.');
}
function selection(value: SourceSelection[]) {
  requireThat(Array.isArray(value) && value.length > 0 && value.length <= 10, 'Choose between 1 and 10 definitions per migration.');
  const seen = new Set<string>();
  for (const item of value) {
    requireThat(item && (item.kind === 'dashboard' && /^[A-Za-z0-9-]{1,100}$/.test(item.id) || item.kind === 'monitor' && /^\d{1,20}$/.test(item.id)), 'Invalid Datadog source selection.');
    const key = `${item.kind}:${item.id}`;
    requireThat(!seen.has(key), 'Select each definition only once.');
    seen.add(key);
  }
}
function safeError(error: unknown) {
  return error instanceof MigrationError ? error.message : 'The migration service could not complete this operation. Check connectivity and retry the preview.';
}
export class MigrationService {
  private readonly deadline = Date.now() + 210_000;
  private readonly marker: string;
  constructor(
    private readonly workspaceId: string,
    private readonly appId: string,
    private readonly token: string,
    private readonly fetcher: typeof fetch = fetch,
    private readonly sleep: (ms: number) => Promise<void> = ms => new Promise(resolve => setTimeout(resolve, ms)),
  ) {
    requireThat(GUID.test(workspaceId) && GUID.test(appId), 'Invalid Fabric app coordinates.');
    this.marker = `RTI migration ${appId}:`;
  }
  private async json(response: Response) {
    const reader = response.body?.getReader(), decoder = new TextDecoder();
    let body = '', bytes = 0;
    if (reader) {
      try {
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          bytes += value.byteLength;
          if (bytes > 4_000_000) {
            await reader.cancel();
            throw new MigrationError('The source definition is too large for this migration batch.');
          }
          body += decoder.decode(value, { stream: true });
        }
        body += decoder.decode();
      } finally { reader.releaseLock(); }
    }
    try { return body ? JSON.parse(body) : null; } catch { throw new MigrationError('The service returned invalid JSON. Retry the preview.'); }
  }
  private async request(url: string, method: string, headers: Record<string, string>, body?: unknown) {
    requireThat(Date.now() < this.deadline, 'The operation timed out. Check Fabric for created items before retrying.');
    let response: Response;
    try {
      response = await this.fetcher(url, {
        method, redirect: 'error', headers: { ...headers, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(Math.max(1, Math.min(30_000, this.deadline - Date.now()))),
      });
    } catch { throw new MigrationError('The service could not be reached. Check the source site and connectivity; preview again before retrying an apply.'); }
    return response;
  }
  private async datadog(auth: DatadogCredentials, path: string) {
    const response = await this.request(`https://api.${auth.site}${path}`, 'GET', { 'DD-API-KEY': auth.apiKey, 'DD-APPLICATION-KEY': auth.applicationKey });
    if (!response.ok) throw new MigrationError(response.status === 401 || response.status === 403
      ? 'Datadog rejected the connection. Check the site, API key and application key with dashboards_read and monitors_read.'
      : response.status === 429 ? 'Datadog rate limit reached. Wait before refreshing the inventory.' : `Datadog returned HTTP ${response.status}. Retry the inventory.`);
    return this.json(response);
  }
  private async fabric(path: string, method = 'GET', body?: unknown) {
    requireThat(path.startsWith('/') && !path.includes('://'), 'Invalid Fabric API path.');
    const response = await this.request(API + path, method, { Authorization: `Bearer ${this.token}` }, body);
    if (!response.ok) throw new MigrationError(response.status === 403
      ? 'The Fabric app owner needs Contributor access to this workspace and access to the target database.'
      : response.status === 401 ? 'Fabric authorization expired. Reconnect and preview again.'
        : response.status === 429 ? 'Fabric rate limit reached. Check created items before retrying.'
          : `Fabric returned HTTP ${response.status}. Check the workspace before retrying; existing items are never overwritten.`);
    return response;
  }
  private async items(type?: string): Promise<Item[]> {
    const items: Item[] = [];
    let continuation: string | undefined;
    const visited = new Set<string>();
    do {
      const path = `/workspaces/${this.workspaceId}/items?${type ? `type=${type}&` : ''}${continuation ? `continuationToken=${encodeURIComponent(continuation)}` : ''}`;
      const page = await this.json(await this.fabric(path));
      requireThat(Array.isArray(page?.value), 'Fabric returned an invalid item list.');
      items.push(...page.value);
      continuation = page.continuationToken;
      requireThat(items.length <= 2000 && (!continuation || !visited.has(continuation)), 'The workspace is too large or returned repeated pages. Use a smaller migration workspace.');
      if (continuation) visited.add(continuation);
    } while (continuation);
    return items;
  }
  private async target(databaseId: string): Promise<Target> {
    const databases = await this.items('KQLDatabase');
    const found = databases.find(item => item.id === databaseId);
    requireThat(found, 'The selected KQL database is not in this app workspace.');
    const database = await this.json(await this.fabric(`/workspaces/${this.workspaceId}/kqlDatabases/${databaseId}`));
    const uri = new URL(database?.properties?.queryServiceUri || 'https://invalid.invalid');
    requireThat(uri.protocol === 'https:' && uri.hostname.endsWith('.kusto.fabric.microsoft.com')
      && !uri.username && !uri.password && !uri.search && !uri.hash && uri.pathname === '/' && (!uri.port || uri.port === '443'), 'The database has no trusted Fabric query endpoint.');
    return { workspaceId: this.workspaceId, databaseId, name: found.displayName, queryUri: uri.origin };
  }
  private async inventory(auth: DatadogCredentials) {
    const items: SourceSummary[] = [], warnings: string[] = [];
    for (let start = 0; start < 200; start += 100) {
      const page = await this.datadog(auth, `/api/v1/dashboard?count=100&start=${start}`);
      requireThat(Array.isArray(page?.dashboards), 'Datadog returned an invalid dashboard inventory.');
      for (const item of page.dashboards) items.push({ kind: 'dashboard', id: String(item.id), name: String(item.title).slice(0, 200) });
      if (page.dashboards.length < 100) break;
      if (start === 100) warnings.push('Dashboard inventory is capped at 200 items. Built-in preset dashboards are excluded by Datadog; clone them first.');
    }
    for (let page = 0; page < 2; page++) {
      const values = await this.datadog(auth, `/api/v1/monitor?page=${page}&page_size=100`);
      requireThat(Array.isArray(values), 'Datadog returned an invalid monitor inventory.');
      for (const item of values) items.push({ kind: 'monitor', id: String(item.id), name: String(item.name).slice(0, 200), sourceType: String(item.type) });
      if (values.length < 100) break;
      if (page === 1) warnings.push('Monitor inventory is capped at 200 items. Migrate larger estates in separately scoped batches.');
    }
    warnings.push('Read-only source connection. Only custom/cloned dashboards and monitor definitions are listed; telemetry, credentials, routing and history are not migrated.');
    return { items, warnings };
  }
  private async complete(response: Response): Promise<any> {
    if (response.status !== 202) return this.json(response);
    let operation = response.headers.get('x-ms-operation-id');
    const location = response.headers.get('Location');
    if (location) {
      const url = new URL(location, API);
      requireThat(url.origin === 'https://api.fabric.microsoft.com' && !url.username && !url.password && !url.search && !url.hash && /^\/v1\/operations\/[0-9a-f-]{36}\/?$/i.test(url.pathname), 'Fabric returned an unexpected operation reference.');
      operation = url.pathname.split('/')[3];
    }
    requireThat(operation && GUID.test(operation), 'Fabric did not return an operation ID. Check the workspace before retrying.');
    for (let count = 0; count < 90; count++) {
      await this.sleep(2000);
      const state = await this.json(await this.fabric(`/operations/${operation}`));
      if (state.status === 'Succeeded') return this.json(await this.fabric(`/operations/${operation}/result`));
      if (['Failed', 'Canceled', 'Cancelled'].includes(state.status)) throw new MigrationError('Fabric could not create the item. Review the definition and workspace capacity before retrying.');
    }
    throw new MigrationError('Fabric is still processing. Check the workspace before retrying.');
  }
  async handle(request: MigrationRequest): Promise<MigrationResponse> {
    requireThat(request && ['targets', 'inventory', 'preview', 'apply'].includes(request.operation), 'Choose a supported migration operation.');
    if (request.operation === 'targets') return { targets: (await this.items('KQLDatabase')).map(item => ({ databaseId: item.id, name: item.displayName })) };
    credentials(request.credentials);
    if (request.operation === 'inventory') return { inventory: await this.inventory(request.credentials) };
    selection(request.selection);
    validateOptions(request.options);
    const target = await this.target(request.options.databaseId);
    const sources: Source[] = [];
    for (const selected of request.selection) {
      const path = selected.kind === 'dashboard' ? 'dashboard' : 'monitor';
      const definition = await this.datadog(request.credentials, `/api/v1/${path}/${encodeURIComponent(selected.id)}`);
      requireThat(definition && typeof definition === 'object' && !Array.isArray(definition) && String(definition.id) === selected.id, 'Datadog returned a different source definition. Refresh the inventory.');
      sources.push({ ...selected, definition });
    }
    const items = sources.map(source => {
      const item = convert(source, request.options, target);
      const fingerprint = digest({ version: CONVERTER, config: sourceConfig(source), options: request.options, target });
      if (item.body) item.body.description = `${this.marker}${request.credentials.site}:${source.kind}:${source.id}:${fingerprint}`;
      return item;
    });
    const plan = {
      version: 1 as const, hash: digest({ version: CONVERTER, items: items.map(item => ({ kind: item.kind, id: item.id, description: item.body?.description, issues: item.issues })) }),
      items, warnings: [
        'Pilot conversion only: verify target OTELMetrics Gauge names, units and equivalent samples before applying. Target telemetry is not automatically discovered or migrated.',
        'Only new items are created in this app workspace, as the Fabric app owner. Datadog and existing Fabric items are never changed. Source permissions are not copied; target workspace access applies. Share this app only with authorized migration operators.',
        'Alerts are imported stopped. Review behavior and recipients in Activator before starting any rule. No source credentials are stored or included in this report.',
      ],
    };
    if (request.operation === 'preview') return { plan };
    requireThat(request.confirmed === true && request.previewHash === plan.hash, 'The preview changed or was not confirmed. Generate and review a new preview before applying.');
    const actionable = items.filter(item => item.body);
    requireThat(actionable.length > 0, 'This selection has no supported definitions to apply.');
    requireThat(request.acceptPartial === true || !actionable.some(item => item.status === 'partial'), 'Explicitly accept partial conversion and omitted features before applying.');
    const existing = await this.items();
    const results: NonNullable<MigrationResponse['results']> = [];
    for (const item of actionable) {
      const prefix = `${this.marker}${request.credentials.site}:${item.kind}:${item.id}:`;
      const previous = existing.find(value => value.description?.startsWith(prefix));
      try {
        requireThat(!previous || previous.description === item.body!.description, 'An earlier conversion of this source already exists. Review it in Fabric; existing items are never overwritten.');
        const { type: _type, ...createBody } = item.body!;
        const created = previous || await this.complete(await this.fabric(`/workspaces/${this.workspaceId}/${item.kind === 'dashboard' ? 'kqlDashboards' : 'reflexes'}`, 'POST', createBody));
        requireThat(created && GUID.test(created.id), 'Fabric did not confirm an item ID. Check the workspace before retrying.');
        existing.push({ ...item.body!, id: created.id });
        results.push({ kind: item.kind, id: item.id, name: item.name, status: previous ? 'exists' : 'created',
          url: `https://app.fabric.microsoft.com/groups/${this.workspaceId}/${item.kind === 'dashboard' ? 'kqldashboards' : 'reflexes'}/${created.id}` });
      } catch (error) {
        results.push({ kind: item.kind, id: item.id, name: item.name, status: 'failed', error: safeError(error) });
      }
    }
    return { plan, results };
  }
}
