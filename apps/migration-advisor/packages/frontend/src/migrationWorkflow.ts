import type {
  DatadogCredentials, MigrationOptions, MigrationPlan, MigrationRequest, MigrationResponse,
  MigrationTarget, SourceSelection, SourceSummary,
} from '../../../shared/migration.ts';

type State = {
  connected: boolean; loaded: boolean; busy: string; error: string;
  targets: MigrationTarget[]; items: SourceSummary[]; warnings: string[];
  plan: MigrationPlan | null; results: NonNullable<MigrationResponse['results']>;
};
type Transport = { connect: () => Promise<void>; invoke: (request: MigrationRequest) => Promise<MigrationResponse> };
const initial = (): State => ({ connected: false, loaded: false, busy: '', error: '', targets: [], items: [], warnings: [], plan: null, results: [] });
const key = (item: SourceSelection) => `${item.kind}:${item.id}`;
export function safeFabricUrl(value?: string): string | undefined {
  try {
    const url = new URL(value ?? '');
    if (url.protocol === 'https:' && url.hostname === 'app.fabric.microsoft.com' && !url.username && !url.password) return url.href;
  } catch { /* Untrusted or absent result URLs are never links. */ }
}
function validPlan(plan: MigrationPlan | undefined): plan is MigrationPlan {
  return !!plan && plan.version === 1 && typeof plan.hash === 'string' && !!plan.hash
    && Array.isArray(plan.items) && !!plan.items.length && Array.isArray(plan.warnings)
    && plan.warnings.every(w => typeof w === 'string')
    && plan.items.every(i => ['dashboard', 'monitor'].includes(i.kind) && typeof i.id === 'string'
      && typeof i.name === 'string' && ['ready', 'partial', 'unsupported'].includes(i.status)
      && Array.isArray(i.issues) && i.issues.every(v => typeof v === 'string')
      && Array.isArray(i.queries) && i.queries.every(v => typeof v === 'string'));
}
function validCredentials(credentials: DatadogCredentials): boolean {
  return !!credentials.apiKey.trim() && !!credentials.applicationKey.trim();
}

/** Component-owned memory only. Snapshots contain no credentials or source definitions. */
export function createMigrationWorkflow(transport: Transport) {
  let state = initial();
  let generation = 0;
  let reviewed: { selection: SourceSelection[]; options: MigrationOptions } | null = null;
  const listeners = new Set<() => void>();
  const update = (patch: Partial<State>) => { state = { ...state, ...patch }; listeners.forEach(fn => fn()); };
  const fail = (error: string) => update({ error });
  async function run(label: string, operation: (isCurrent: () => boolean) => Promise<Partial<State>>) {
    if (state.busy) return;
    const current = ++generation;
    update({ busy: label, error: '' });
    try {
      const patch = await operation(() => current === generation);
      if (current === generation) update(patch);
    } catch {
      // Do not surface SDK/server messages: they may contain request credentials.
      if (current === generation) fail(`${label} could not be confirmed. Check Fabric access, Datadog site/read scopes and inputs, then retry. If Apply timed out, retry the same preview: creates may already have completed.`);
    } finally { if (current === generation) update({ busy: '' }); }
  }
  function invalidate(sourceChanged = false) {
    if (state.busy) return;
    reviewed = null;
    update({ plan: null, results: [], error: '', ...(sourceChanged ? { loaded: false, items: [], warnings: [] } : {}) });
  }
  return {
    subscribe(fn: () => void) { listeners.add(fn); return () => { listeners.delete(fn); }; },
    getSnapshot: () => state,
    invalidate,
    disconnect() { generation++; reviewed = null; state = initial(); listeners.forEach(fn => fn()); },
    async connect() {
      await run('Connect Fabric', async isCurrent => {
        await transport.connect();
        const result = await transport.invoke({ operation: 'targets' });
        if (!Array.isArray(result.targets) || !result.targets.every(t => typeof t.databaseId === 'string' && typeof t.name === 'string')) throw new Error('Invalid targets');
        if (isCurrent()) reviewed = null;
        return { connected: true, targets: result.targets, plan: null, results: [] };
      });
    },
    async inventory(credentials: DatadogCredentials) {
      if (!state.connected || !validCredentials(credentials)) return fail('Connect Fabric and enter both Datadog read keys first.');
      if (state.busy) return;
      invalidate(true);
      await run('Read Datadog inventory', async () => {
        const result = await transport.invoke({ operation: 'inventory', credentials });
        if (!result.inventory || !Array.isArray(result.inventory.items) || !Array.isArray(result.inventory.warnings)
          || !result.inventory.items.every(i => ['dashboard', 'monitor'].includes(i.kind) && typeof i.id === 'string' && typeof i.name === 'string')
          || !result.inventory.warnings.every(w => typeof w === 'string')) throw new Error('Invalid inventory');
        return { loaded: true, items: result.inventory.items, warnings: result.inventory.warnings };
      });
    },
    async preview(credentials: DatadogCredentials, selection: SourceSelection[], options: MigrationOptions) {
      if (state.busy) return;
      invalidate();
      if (!state.connected || !state.loaded || !validCredentials(credentials)) return fail('Read Datadog inventory before previewing.');
      if (!selection.length || selection.length > 10 || new Set(selection.map(key)).size !== selection.length
        || selection.some(s => !state.items.some(i => key(i) === key(s)))
        || !state.targets.some(t => t.databaseId === options.databaseId)
        || !options.gaugeMappings.length || options.gaugeMappings.some(m => !m.sourceMetric.trim() || !m.targetMetric.trim())
        || (selection.some(s => s.kind === 'monitor') && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(options.notificationEmail)))
        return fail('Select 1–10 inventory items, an existing database, explicit gauge mappings and an email for any alerts.');
      const input = structuredClone({ selection, options });
      await run('Preview migration', async isCurrent => {
        const result = await transport.invoke({ operation: 'preview', credentials, ...input });
        if (!validPlan(result.plan) || result.plan.items.length !== selection.length || result.plan.items.some(i => !selection.some(s => key(s) === key(i)))) throw new Error('Invalid preview');
        if (isCurrent()) reviewed = input;
        return { plan: result.plan, results: [] };
      });
    },
    async apply(credentials: DatadogCredentials, confirmed: boolean, acceptPartial: boolean) {
      if (state.busy) return;
      const plan = state.plan, input = reviewed;
      if (!state.connected || !plan || !input || !validCredentials(credentials) || !confirmed
        || !plan.items.some(i => i.status !== 'unsupported') || (plan.items.some(i => i.status === 'partial') && !acceptPartial))
        return fail('Preview first, confirm new Fabric creates, and explicitly accept any partial conversion.');
      await run('Apply migration', async () => {
        const result = await transport.invoke({ operation: 'apply', credentials, ...input, previewHash: plan.hash, confirmed: true, acceptPartial });
        if (!validPlan(result.plan) || result.plan.hash !== plan.hash || !Array.isArray(result.results) || !result.results.length
          || !result.results.every(r => ['created', 'exists', 'failed'].includes(r.status) && typeof r.name === 'string' && plan.items.some(i => key(i) === key(r) && i.status !== 'unsupported'))) throw new Error('Invalid apply response');
        return { plan: result.plan, results: result.results };
      });
    },
  };
}
