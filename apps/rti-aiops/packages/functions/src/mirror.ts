import { appCoordinates } from './alerts.js';
import { isOperator, parseOperators } from './sre-config.js';
import { readSecret, type SreInvocation } from './sre-function.js';
import {
  FABRIC, GUID, MIRROR_SKILL, isCatalog, isMirrorAction, isMirrorStatus, isTableStatus, mirrorRequest, record,
  type Catalog, type MirrorResult, type MirrorStatus, type TableStatus,
} from './mirror-contract.js';

class MirrorError extends Error {}

function errorCode(error: unknown): string {
  return record(error) && typeof error.errorCode === 'string' && /^[A-Za-z0-9_.-]{1,120}$/.test(error.errorCode)
    ? error.errorCode : 'UnknownError';
}

function status(row: unknown): MirrorStatus {
  if (!record(row)) throw new MirrorError('Fabric omitted the mirroring status.');
  const result = {
    status: row.status, lastSyncDateTime: row.lastSyncDateTime ?? null,
    ...(row.error != null && { errorCode: errorCode(row.error) }),
  };
  if (!isMirrorStatus(result)) throw new MirrorError('Fabric returned an unrecognized mirroring status.');
  return result;
}

function tableStatus(row: unknown): TableStatus {
  if (!record(row)) throw new MirrorError('Fabric omitted a table status.');
  const result = { ...status(row), name: row.name, schemaName: row.schemaName, lastUpdateDateTime: row.lastUpdateDateTime ?? null };
  if (!isTableStatus(result)) throw new MirrorError('Fabric returned an incomplete table status.');
  return result;
}

function catalog(row: unknown, workspaceId: string): Catalog | null {
  if (!record(row) || row.type !== 'MirroredCatalog' || !record(row.properties)
      || typeof row.workspaceId !== 'string' || row.workspaceId.toLowerCase() !== workspaceId.toLowerCase()) {
    throw new MirrorError('Fabric returned an invalid catalog for this workspace.');
  }
  if (row.properties.sourceType !== 'AzureMonitorMirroredCatalog') return null;
  const item = { id: row.id, displayName: row.displayName };
  if (!isCatalog(item)) throw new MirrorError('Fabric returned an incomplete catalog.');
  return item;
}

function refreshIssue(ctx: SreInvocation): string | null {
  const operators = readSecret(ctx.Secrets, 'AIOPS_MIRROR_REFRESH_OPERATORS');
  if (!operators) return 'The app owner must set AIOPS_MIRROR_REFRESH_OPERATORS to enable metadata refresh.';
  try {
    const email = ctx.getClaims().email;
    return typeof email === 'string' && isOperator(parseOperators(operators), email)
      ? null : 'Your Fabric account is not authorized to refresh catalog metadata in this app.';
  } catch {
    return 'Could not verify refresh access. Check Fabric sign-in and AIOPS_MIRROR_REFRESH_OPERATORS.';
  }
}

type Read = (url: string) => Promise<Response>;

async function list(url: string, get: Read): Promise<unknown[]> {
  const rows: unknown[] = [];
  const seen = new Set<string>();
  let next = url;
  for (let page = 0; page < 100; page++) {
    const body: unknown = await (await get(next)).json();
    if (!record(body) || !Array.isArray(body.value)) throw new MirrorError('Fabric returned an invalid list.');
    rows.push(...body.value);
    let token = body.continuationToken;
    if (token == null || token === '') {
      if (body.continuationUri == null || body.continuationUri === '') return rows;
      if (typeof body.continuationUri !== 'string' || !body.continuationUri.startsWith(`${url}?`)) {
        throw new MirrorError('Unexpected Fabric continuation URI.');
      }
      token = new URL(body.continuationUri).searchParams.get('continuationToken');
    }
    if (typeof token !== 'string' || !token || seen.has(token)) throw new MirrorError('Invalid Fabric continuation token.');
    seen.add(token);
    // Rebuild from the trusted resource instead of forwarding credentials to a continuation URI.
    next = `${url}?continuationToken=${encodeURIComponent(token)}`;
  }
  throw new MirrorError('Too many Fabric result pages. No partial list is shown.');
}

async function refreshResult(response: Response, get: Read, wait: (ms: number) => Promise<void>): Promise<MirrorResult> {
  if (response.status === 200) return { action: 'refresh', state: 'completed' };
  const location = response.headers.get('Location');
  const id = response.headers.get('x-ms-operation-id')
    ?? location?.match(/^https:\/\/api\.fabric\.microsoft\.com\/v1\/operations\/([a-f0-9-]+)\/?$/i)?.[1];
  const pending = { action: 'refresh', state: 'pending' } as const;
  if (!id || !GUID.test(id)) return pending;
  const deadline = Date.now() + 60_000;
  for (let attempt = 0; attempt < 12; attempt++) {
    const delay = Math.max(1, Number(response.headers.get('Retry-After') ?? 5)) * 1000;
    if (!Number.isFinite(delay) || Date.now() + delay > deadline) return pending;
    await wait(delay);
    response = await get(`${FABRIC}/v1/operations/${id}`);
    const result: unknown = await response.json();
    if (!record(result)) throw new MirrorError('Could not verify the refresh. Check mirroring status before retrying.');
    if (result.status === 'Succeeded' && result.error == null) return { action: 'refresh', state: 'completed' };
    if (result.error != null || ['Failed', 'Canceled', 'Cancelled'].includes(String(result.status))) {
      throw new MirrorError(`Catalog metadata refresh did not complete (${errorCode(result.error)}).`);
    }
    if (result.status !== 'Running' && result.status !== 'NotStarted') {
      throw new MirrorError('Unexpected refresh state. Check mirroring status before retrying.');
    }
  }
  return pending;
}

export async function runMirror(
  ctx: SreInvocation, request: string, fetcher: typeof fetch = fetch,
  wait: (ms: number) => Promise<void> = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
): Promise<MirrorResult> {
  try {
    if (!ctx.user.id) throw new MirrorError('Sign in to Fabric to use troubleshooting.');
    const { workspaceId } = appCoordinates(ctx.baseUrl);
    const input: unknown = typeof request === 'string' && request.length <= 512 ? JSON.parse(request) : null;
    if (!record(input) || typeof input.workspaceId !== 'string' || input.workspaceId.toLowerCase() !== workspaceId.toLowerCase() || !isMirrorAction(input.action)
        || typeof input.catalogId !== 'string' || (input.action !== 'catalogs' && !GUID.test(input.catalogId))) {
      throw new MirrorError('Use the app workspace and the mirrored catalog item ID, not the connection ID.');
    }
    const { action, catalogId } = input;
    if (action === 'refresh') {
      if (input.confirmed !== true) throw new MirrorError('Confirm the metadata refresh first.');
      const issue = refreshIssue(ctx);
      if (issue) throw new MirrorError(issue);
    }
    const { url, itemUrl, method } = mirrorRequest(action, workspaceId, catalogId);
    const token = ctx.Tokens.Fabric;
    if (!token) throw new MirrorError('The app could not authenticate to Fabric.');
    const headers = { Authorization: `Bearer ${token}`, 'x-ms-fabric-skill': MIRROR_SKILL, 'Content-Type': 'application/json' };
    const signal = AbortSignal.timeout(85_000);
    const send = async (endpoint: string, verb = 'GET') => {
      const response = await fetcher(endpoint, { method: verb, headers, redirect: 'error', signal });
      if (response.status === 200 || (response.status === 202 && verb === 'POST')) return response;
      const failure: unknown = await response.json().catch(() => null);
      const code = errorCode(failure);
      const hint = response.status === 404 || code === 'ItemNotFound' ? 'Check the mirrored catalog item ID, not the connection ID.'
        : response.status === 401 || response.status === 403 ? 'Check Fabric sign-in and catalog permissions for the app owner.'
          : response.status === 429 ? 'Fabric is busy. Wait before retrying.' : 'Check mirroring status before retrying.';
      throw new MirrorError(`Fabric HTTP ${response.status}${code === 'UnknownError' ? '' : ` (${code})`}. ${hint}`);
    };
    if (action === 'catalogs') {
      const catalogs = (await list(url, send)).map((row) => catalog(row, workspaceId)).filter((item) => item !== null);
      return { action, catalogs, refreshIssue: refreshIssue(ctx) };
    }
    const item = catalog(await (await send(itemUrl)).json(), workspaceId);
    if (!item || item.id.toLowerCase() !== catalogId.toLowerCase()) {
      throw new MirrorError('Select an Azure Monitor mirrored catalog in this workspace.');
    }
    if (action === 'tables') return { action, tables: (await list(url, send)).map(tableStatus) };
    const response = await send(url, method);
    if (action === 'status') return { action, status: status(await response.json()) };
    return await refreshResult(response, send, wait);
  } catch (error) {
    return { action: 'error', message: error instanceof MirrorError ? error.message
      : 'Could not confirm the Fabric response. Check sign-in and mirroring status before retrying.' };
  }
}
