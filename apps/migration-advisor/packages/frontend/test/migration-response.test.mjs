import test from 'node:test';
import assert from 'node:assert/strict';
import { FunctionClient } from '@microsoft/rayfin-functions';
import { decodeMigrationResponse } from '../src/migrationResponse.ts';

const response = { targets: [{ databaseId: 'fixture-db', name: 'Pilot' }] };
test('response decoding accepts JSON strings and preserves already-parsed objects without double parsing', () => {
  assert.deepEqual(decodeMigrationResponse(JSON.stringify(response)), response);
  assert.equal(decodeMigrationResponse(response), response);
});
test('pinned FunctionClient outputs, including nested runtime envelopes, decode to the migration response', async () => {
  for (const output of [
    response,
    JSON.stringify(response),
    JSON.stringify({ output: response }),
    JSON.stringify({ output: JSON.stringify(response) }),
  ]) {
    const calls = [];
    const fn = new FunctionClient({
      getFunctionsBaseUrl: () => undefined,
      post: async (...args) => { calls.push(args); return { status: 'Succeeded', output }; },
    }, 'migrateDatadog');
    const input = { request: JSON.stringify({ operation: 'targets' }) };
    const result = await fn.invoke(input, { timeoutMs: 240_000 });
    assert.deepEqual(decodeMigrationResponse(result), response);
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], '/functions/migrateDatadog/invoke');
    assert.deepEqual(calls[0][1], input);
  }
});
test('malformed or non-object outputs fail with a fixed credential-free error', () => {
  for (const value of ['not-json-fixture-private', null, undefined, [], '[]', 'null', 'true', '"fixture-private"', 42])
    assert.throws(() => decodeMigrationResponse(value), { message: 'Invalid migration response.' });
});
