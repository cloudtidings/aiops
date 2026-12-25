// Read-only Kusto client for the Fabric Eventhouse. Uses the signed-in Azure CLI
// identity; no secret is read, stored, or written.
import { execFile } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { KustoHttpError, parseKustoRows, readEndpoint } from './client/kusto-browser.ts';
import { validateTarget } from './client/live-config.ts';

const run = promisify(execFile);
const root = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
let cachedToken = null;

export async function loadTarget() {
  let uri = process.env.KUSTO_CLUSTER_URI;
  let database = process.env.KUSTO_DATABASE;
  if (!uri || !database) {
    try {
      const fabric = JSON.parse(await readFile(join(root, 'output', 'fabric.local.json'), 'utf8'));
      uri ||= fabric.queryServiceUri;
      database ||= fabric.databaseName;
    } catch {
      // Fall through to the explicit error below.
    }
  }
  if (!uri || !database) {
    throw new Error('Set KUSTO_CLUSTER_URI and KUSTO_DATABASE, or run scripts/bootstrap-fabric.py to create output/fabric.local.json.');
  }
  return validateTarget(uri, database);
}

async function token() {
  if (cachedToken && cachedToken.expires > Date.now() + 120_000) return cachedToken.value;
  // Windows installs Azure CLI as az.cmd, which execFile cannot launch directly.
  const command = process.platform === 'win32'
    ? [process.env.ComSpec || 'cmd.exe', ['/d', '/s', '/c', 'az account get-access-token --resource https://kusto.kusto.windows.net --output json']]
    : ['az', ['account', 'get-access-token', '--resource', 'https://kusto.kusto.windows.net', '--output', 'json']];
  const { stdout } = await run(command[0], command[1], { maxBuffer: 1 << 20 });
  const parsed = JSON.parse(stdout);
  cachedToken = { value: parsed.accessToken, expires: Date.parse(parsed.expiresOn.replace(' ', 'T')) || Date.now() + 30 * 60_000 };
  return cachedToken.value;
}

/** Run one read-only KQL query and return rows as objects keyed by column name. */
export async function query(csl, target) {
  const { uri, database } = validateTarget(target.uri, target.database);
  const response = await fetch(`${uri}/v1/rest/${readEndpoint(csl)}`, {
    method: 'POST', redirect: 'error',
    headers: { Authorization: `Bearer ${await token()}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ db: database, csl, properties: { Options: { request_readonly: true } } }),
    signal: AbortSignal.timeout(120_000),
  });
  if (!response.ok) throw new KustoHttpError(response.status);
  return parseKustoRows(await response.json());
}
