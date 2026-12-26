import { validateTarget } from './live-config.ts';

export class ConnectRequiredError extends Error {
  constructor() {
    super('Sign in to connect live Eventhouse data.');
    this.name = 'ConnectRequiredError';
  }
}

export class KustoHttpError extends Error {
  readonly status: number;
  constructor(status: number) {
    super(status === 401 ? 'Live session expired. Connect live data again.'
      : status === 403 ? 'Eventhouse access denied. Ask an administrator for database viewer access, then retry.'
        : status === 429 ? 'Eventhouse is busy. Automatic refresh will retry.'
          : `Eventhouse request failed (HTTP ${status}). Automatic refresh will retry.`);
    this.name = 'KustoHttpError';
    this.status = status;
  }
}

/** v1 can return HTTP 200 alongside partial query failures. Never publish those rows. */
export function parseKustoRows(body: unknown): Record<string, unknown>[] {
  const result = body as {
    error?: unknown; Exceptions?: unknown[]; HasErrors?: boolean; OneApiErrors?: unknown[];
    Tables?: { TableName?: string; Columns: { ColumnName: string }[]; Rows: unknown[][] }[];
  } | null;
  if (!result || result.error || result.HasErrors || result.Exceptions?.length || result.OneApiErrors?.length || !Array.isArray(result.Tables)) {
    throw new Error('Eventhouse returned incomplete results. Automatic refresh will retry.');
  }
  for (const table of result.Tables) {
    if (!Array.isArray(table.Columns) || !Array.isArray(table.Rows)) throw new Error('Unexpected Eventhouse response.');
    if (table.Rows.some((row) => !Array.isArray(row) || row.length !== table.Columns.length)) {
      throw new Error('Eventhouse returned incomplete rows.');
    }
    const severity = table.Columns.findIndex((column) => column.ColumnName === 'Severity');
    if (table.TableName === 'QueryStatus' || (severity >= 0 && table.Columns.some((column) => column.ColumnName === 'StatusCode'))) {
      if (severity < 0 || table.Rows.some((row) => Number(row[severity]) <= 2)) {
        throw new Error('Eventhouse returned a partial query failure. Automatic refresh will retry.');
      }
    }
    if (table.TableName === 'QueryCompletionInformation') {
      const info = table.Columns.findIndex((column) => column.ColumnName === 'StatusDescription');
      const status = table.Columns.findIndex((column) => column.ColumnName === 'StatusCode');
      if (table.Rows.some((row) => (status >= 0 && Number(row[status]) !== 0)
        || (info >= 0 && row[info] && row[info] !== 'Query completed successfully'))) {
        throw new Error('Eventhouse did not complete the query. Automatic refresh will retry.');
      }
    }
  }
  const table = result.Tables.find((item) => item.TableName === 'PrimaryResult') ?? result.Tables[0];
  if (!table || ['QueryStatus', 'QueryCompletionInformation', 'TableOfContents', 'ExtendedProperties'].includes(table.TableName ?? '')) {
    throw new Error('Eventhouse returned no result table.');
  }
  return table.Rows.map((row) => Object.fromEntries(table.Columns.map((column, index) => [column.ColumnName, row[index]])));
}

export function createBrowserQuery(
  token: (forceRefresh?: boolean) => Promise<string>,
  fetcher: typeof fetch = fetch,
  signal?: AbortSignal,
) {
  return createBrowserRequest(token, fetcher, signal, false);
}

/** Management requests are separate so telemetry queries always remain read-only. */
export function createBrowserCommand(
  token: (forceRefresh?: boolean) => Promise<string>,
  fetcher: typeof fetch = fetch,
  signal?: AbortSignal,
) {
  return createBrowserRequest(token, fetcher, signal, true);
}

// Native KQL shortcuts expose a database-local Tables/<name> path, not the original OneLake URL.
export const MIRROR_TABLES_KQL = `.show external tables
| where TableType =~ 'Delta'
| extend metadata=parse_json(Properties)
| extend location=coalesce(tostring(metadata.StorageConnectionStrings[0]),
    tostring(parse_json(tostring(column_ifexists('ConnectionStrings', dynamic(null))))[0]))
| where (tobool(metadata.Shortcut) and location endswith strcat('/Tables/', TableName, ';impersonate'))
    or ((location contains '@onelake.dfs.fabric.microsoft.com/' or location startswith 'https://onelake.dfs.fabric.microsoft.com/')
        and location contains '/Tables/' and location endswith strcat('/', TableName, ';impersonate'))
| project TableName`;

export function readEndpoint(csl: string) {
  return csl === MIRROR_TABLES_KQL ? 'mgmt' : 'query';
}

function createBrowserRequest(
  token: (forceRefresh?: boolean) => Promise<string>,
  fetcher: typeof fetch,
  signal: AbortSignal | undefined,
  management: boolean,
) {
  return async (csl: string, input: { uri: string; database: string }): Promise<Record<string, unknown>[]> => {
    const target = validateTarget(input.uri, input.database);
    for (let attempt = 0; attempt < 2; attempt++) {
      const response = await fetcher(`${target.uri}/v1/rest/${management ? 'mgmt' : readEndpoint(csl)}`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${await token(attempt > 0)}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          db: target.database, csl,
          properties: { Options: { request_readonly: !management, servertimeout: '00:00:20' } },
        }),
        signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(25_000)]) : AbortSignal.timeout(25_000),
        cache: 'no-store',
        credentials: 'omit',
        referrerPolicy: 'no-referrer',
      });
      if (response.status === 401 && attempt === 0) continue;
      if (management && response.status === 403) throw new Error('Eventhouse management access denied. Saves require Table Ingestor on the target table plus database read access; table initialization requires Database User/Admin.');
      if (!response.ok) throw new KustoHttpError(response.status);
      return parseKustoRows(await response.json());
    }
    throw new KustoHttpError(401);
  };
}
