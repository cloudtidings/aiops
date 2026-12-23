export const FABRIC = 'https://api.fabric.microsoft.com';
export const MIRROR_SKILL = 'azmon-mirroredcatalogs-operations-cli';
export const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const endpoints = {
  catalogs: '',
  status: 'mirroringStatus',
  tables: 'tablesMirroringStatus',
  refresh: 'refreshCatalogMetadata',
} as const;

export type MirrorAction = keyof typeof endpoints;
export type Catalog = { id: string; displayName: string };
export type MirrorStatus = {
  status: 'Running' | 'Stopped' | 'Failed';
  lastSyncDateTime: string | null;
  errorCode?: string;
};
export type TableStatus = MirrorStatus & { schemaName: string; name: string; lastUpdateDateTime: string | null };

export type MirrorResult =
  | { action: 'catalogs'; catalogs: Catalog[]; refreshIssue: string | null }
  | { action: 'status'; status: MirrorStatus }
  | { action: 'tables'; tables: TableStatus[] }
  | { action: 'refresh'; state: 'completed' | 'pending' }
  | { action: 'error'; message: string };

export function isMirrorAction(value: unknown): value is MirrorAction {
  return typeof value === 'string' && Object.hasOwn(endpoints, value);
}

export function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function isCatalog(row: unknown): row is Catalog {
  return record(row) && typeof row.id === 'string' && GUID.test(row.id)
    && typeof row.displayName === 'string' && row.displayName.length > 0;
}

function timestamp(value: unknown) {
  return value === null || (typeof value === 'string' && Number.isFinite(Date.parse(value)));
}

export function isMirrorStatus(row: unknown): row is MirrorStatus {
  return record(row) && (row.status === 'Running' || row.status === 'Stopped' || row.status === 'Failed')
    && timestamp(row.lastSyncDateTime) && (row.errorCode === undefined || typeof row.errorCode === 'string');
}

export function isTableStatus(row: unknown): row is TableStatus {
  return record(row) && typeof row.name === 'string' && !!row.name
    && typeof row.schemaName === 'string' && !!row.schemaName && timestamp(row.lastUpdateDateTime) && isMirrorStatus(row);
}

export function readMirrorResult(action: MirrorAction, output: unknown): MirrorResult {
  const result: unknown = typeof output === 'string' ? JSON.parse(output) : output;
  if (record(result)) {
    if (result.action === 'error' && typeof result.message === 'string' && result.message) {
      return { action: 'error', message: result.message };
    }
    if (result.action === action) {
      if (action === 'catalogs' && Array.isArray(result.catalogs) && result.catalogs.every(isCatalog)
          && (result.refreshIssue === null || typeof result.refreshIssue === 'string')) {
        return { action, catalogs: result.catalogs, refreshIssue: result.refreshIssue };
      }
      if (action === 'status' && isMirrorStatus(result.status)) return { action, status: result.status };
      if (action === 'tables' && Array.isArray(result.tables) && result.tables.every(isTableStatus)) return { action, tables: result.tables };
      if (action === 'refresh' && (result.state === 'completed' || result.state === 'pending')) return { action, state: result.state };
    }
  }
  throw new Error('Unexpected catalog mirroring response.');
}

/** Both the function and the CLI command target the catalog item, never the connection or web app. */
export function mirrorRequest(action: MirrorAction, workspaceId: string, catalogId: string) {
  if (!isMirrorAction(action) || !GUID.test(workspaceId) || (action !== 'catalogs' && !GUID.test(catalogId))) {
    throw new Error('Expected a Fabric workspace and mirrored catalog item ID.');
  }
  const root = `${FABRIC}/v1/workspaces/${workspaceId}/mirroredCatalogs`;
  const itemUrl = `${root}/${catalogId}`;
  const url = action === 'catalogs' ? root : `${itemUrl}/${endpoints[action]}`;
  const method = action === 'refresh' ? 'POST' : 'GET';
  return { method, url, itemUrl };
}

export function mirrorCommand(action: MirrorAction, workspaceId: string, catalogId: string) {
  const { method, url } = mirrorRequest(action, workspaceId, catalogId);
  const options = action === 'catalogs' ? ` --query "value[?properties.sourceType=='AzureMonitorMirroredCatalog'].{name:displayName,id:id}"`
    : action === 'refresh' ? ' "Content-Type=application/json"' : '';
  return `az rest --method ${method.toLowerCase()} --resource ${FABRIC} --url "${url}" --headers "x-ms-fabric-skill=${MIRROR_SKILL}"${options}`;
}
