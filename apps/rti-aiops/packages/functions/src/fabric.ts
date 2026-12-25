export const FABRIC = 'https://api.fabric.microsoft.com';
export const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const MIRROR_SKILL = 'azmon-mirroredcatalogs-operations-cli';

export type FabricItem = { id: string; displayName: string };

export function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function isFabricItem(row: unknown): row is FabricItem {
  return record(row) && typeof row.id === 'string' && GUID.test(row.id)
    && typeof row.displayName === 'string' && row.displayName.trim().length > 0;
}

export class FabricListError extends Error {}

export async function listFabric(url: string, get: (url: string) => Promise<Response>, maxPages = 100) {
  const rows: Record<string, unknown>[] = [];
  const seen = new Set<string>();
  const next = new URL(url);
  for (let page = 0; page < maxPages; page++) {
    const response = await get(next.href);
    if (response.status !== 200) throw new FabricListError('Could not retrieve the Fabric list.');
    const body: unknown = await response.json();
    if (!record(body) || !Array.isArray(body.value) || !body.value.every(record)) {
      throw new FabricListError('Fabric returned an invalid list.');
    }
    rows.push(...body.value);
    let token = body.continuationToken;
    if (token == null || token === '') {
      if (body.continuationUri == null || body.continuationUri === '') return rows;
      if (typeof body.continuationUri !== 'string' || !body.continuationUri.startsWith(`${next.origin}${next.pathname}?`)) {
        throw new FabricListError('Unexpected Fabric continuation URI.');
      }
      token = new URL(body.continuationUri).searchParams.get('continuationToken');
    }
    if (typeof token !== 'string' || !token || seen.has(token)) throw new FabricListError('Invalid Fabric continuation token.');
    seen.add(token);
    // Keep the original resource and filters. Never forward credentials to a continuation URI.
    next.searchParams.set('continuationToken', token);
  }
  throw new FabricListError('Too many Fabric result pages. No partial list is shown.');
}
