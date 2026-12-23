import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mirrorCommand, readMirrorResult } from '../../functions/src/mirror-contract.ts';

const workspace = '11111111-1111-4111-8111-111111111111';
const catalog = '22222222-2222-4222-8222-222222222222';

test('copyable CLI commands use the selected catalog, the Fabric audience and no browser credential', () => {
  const root = `https://api.fabric.microsoft.com/v1/workspaces/${workspace}/mirroredCatalogs`;
  for (const [action, method, path] of [
    ['status', 'get', 'mirroringStatus'], ['tables', 'get', 'tablesMirroringStatus'], ['refresh', 'post', 'refreshCatalogMetadata'],
  ] as const) {
    const command = mirrorCommand(action, workspace, catalog);
    assert.ok(command.startsWith(`az rest --method ${method} --resource https://api.fabric.microsoft.com --url "${root}/${catalog}/${path}"`));
    assert.match(command, /--headers "x-ms-fabric-skill=azmon-mirroredcatalogs-operations-cli"/);
    assert.doesNotMatch(command, /[?]|authorization|bearer/i);
  }
  assert.ok(mirrorCommand('catalogs', workspace, '').includes(`--url "${root}"`));
  assert.throws(() => mirrorCommand('refresh', workspace, `${catalog}" --body injected`));
  assert.throws(() => mirrorCommand('status', '', catalog));
});

test('the panel accepts serialized and decoded responses but rejects mismatched or partial results', () => {
  const pending = { action: 'refresh', state: 'pending' };
  assert.deepEqual(readMirrorResult('refresh', JSON.stringify(pending)), pending);
  const rows = { action: 'tables', tables: [{ name: 'Syslog', schemaName: 'dbo', status: 'Running', lastSyncDateTime: null, lastUpdateDateTime: null }] };
  assert.deepEqual(readMirrorResult('tables', rows), rows);
  assert.throws(() => readMirrorResult('refresh', rows));
  assert.throws(() => readMirrorResult('refresh', { action: 'refresh', state: 'accepted' }));
  assert.throws(() => readMirrorResult('tables', { ...rows, tables: [...rows.tables, { status: 'Failed' }] }));
});
