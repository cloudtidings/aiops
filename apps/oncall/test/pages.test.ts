import assert from 'node:assert/strict';
import test from 'node:test';
import { PAGE_TABLES_KQL, savePage } from '../src/pages.ts';

const actor = '11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222';
const requestId = '33333333-3333-4333-8333-333333333333';
const schema = PAGE_TABLES_KQL.split('\n').flatMap((command) => {
  const [, SchemaTable, columns] = command.match(/table (\w+) \((.*)\)/)!;
  return columns.split(', ').map((column, ColumnOrdinal) => {
    const [ColumnName, ColumnType] = column.split(': ');
    return { SchemaTable, ColumnName, ColumnType, ColumnOrdinal };
  });
});

test('a reviewed page retains its service as a manual page and rejects mismatched or invalid service data', async () => {
  const page = { kind: 'triggered', title: 'Review checkout', service: 'checkout', text: 'Observed high latency', teamId: 'store', urgency: 'high' } as const;
  const writes: string[] = [];
  const row = {
    PageId: parseInt(requestId.replaceAll('-', '').slice(0, 13), 16), Title: page.title, Service: page.service,
    TeamId: page.teamId, Urgency: page.urgency, Kind: page.kind, Detail: page.text, Actor: actor,
    RequestId: requestId, Timestamp: '2026-06-18T14:05:00Z', Revision: 0, MonitorId: null, AlertStatus: '', PolicyId: '',
  };
  const client = {
    query: async () => writes.length ? [...schema, row] : schema,
    command: async (kql: string) => { writes.push(kql); return []; },
  };
  await assert.rejects(savePage(client, actor, { ...page, service: 'x'.repeat(129) }, requestId), /valid service/);
  assert.equal(await savePage(client, actor, page, requestId), row.PageId);
  assert.match(writes[0], /Service="checkout"/);
  assert.match(writes[0], /MonitorId=long\(null\)/);
  await assert.rejects(savePage(client, actor, { ...page, service: 'inventory' }, requestId), /different page action/);
  assert.equal(writes.length, 1);
});
