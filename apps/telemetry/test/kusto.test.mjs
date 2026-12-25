import assert from 'node:assert/strict';
import childProcess from 'node:child_process';
import { syncBuiltinESMExports } from 'node:module';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { MIRROR_TABLES_KQL } from '../client/kusto-browser.ts';

for (const platform of ['win32', 'linux']) {
  test(`Kusto queries obtain an Azure CLI token on ${platform}`, async (t) => {
    const descriptor = Object.getOwnPropertyDescriptor(process, 'platform');
    const originalExecFile = childProcess.execFile;
    Object.defineProperty(process, 'platform', { value: platform });
    t.after(() => {
      Object.defineProperty(process, 'platform', descriptor);
      childProcess.execFile = originalExecFile;
      t.mock.restoreAll();
      syncBuiltinESMExports();
    });
    const cli = t.mock.fn(async () => ({
      stdout: JSON.stringify({
        accessToken: 'test-token', expiresOn: '2099-01-01 00:00:00',
      }), stderr: '',
    }));
    childProcess.execFile = Object.assign(() => {
      throw new Error('Expected the promisified Azure CLI launcher.');
    }, { [promisify.custom]: cli });
    syncBuiltinESMExports();
    const request = t.mock.method(globalThis, 'fetch', async () => ({
      ok: true,
      json: async () => ({
        Tables: [{ Columns: [{ ColumnName: 'connectivity' }], Rows: [[1]] }],
      }),
    }));
    const { query } = await import(`../kusto.mjs?platform=${platform}`);
    const target = { uri: 'https://example.kusto.fabric.microsoft.com', database: 'observability' };
    await assert.rejects(query('print connectivity=1', { ...target, uri: 'https://ingest-example.kusto.fabric.microsoft.com' }), /query URI/);
    assert.equal(cli.mock.callCount(), 0);
    assert.equal(request.mock.callCount(), 0);
    assert.deepEqual(await query('print connectivity=1', target), [{ connectivity: 1 }]);
    const [file, args] = cli.mock.calls[0].arguments;
    if (platform === 'win32') {
      assert.equal(file, process.env.ComSpec || 'cmd.exe');
      assert.deepEqual(args, ['/d', '/s', '/c', 'az account get-access-token --resource https://kusto.kusto.windows.net --output json']);
    } else {
      assert.equal(file, 'az');
      assert.deepEqual(args, ['account', 'get-access-token', '--resource', 'https://kusto.kusto.windows.net', '--output', 'json']);
    }
    assert.equal(request.mock.calls[0].arguments[1].headers.Authorization, 'Bearer test-token');
    request.mock.mockImplementationOnce(async () => new Response(null, { status: 403 }));
    await assert.rejects(query(MIRROR_TABLES_KQL, target), { status: 403 });
    const [url, options] = request.mock.calls[1].arguments;
    assert.equal(url, `${target.uri}/v1/rest/mgmt`);
    assert.equal(JSON.parse(options.body).properties.Options.request_readonly, true);
    assert.equal(cli.mock.callCount(), 1);
  });
}
