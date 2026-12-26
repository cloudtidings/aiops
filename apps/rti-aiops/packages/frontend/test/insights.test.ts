import assert from 'node:assert/strict';
import test from 'node:test';
import { analyzeTelemetry, eventhouse, findLogs, mirror, sample, traceId } from './telemetryFixture.ts';

test('analysis proposes pages and rules only for breached signals in the supplied buckets', () => {
  const proposals = analyzeTelemetry(sample);
  assert.deepEqual(proposals.map(({ service, observed, source }) => [service, observed, source]), [
    ['checkout', '18.0%', 'AppRequests'],
    ['payment', '690 ms', 'OTELTraces'],
  ]);
  assert.deepEqual(analyzeTelemetry(mirror), proposals.slice(0, 1));
  assert.deepEqual(analyzeTelemetry(eventhouse.map((row) => 'p95' in row ? { ...row, p95: 200 } : row)), []);
  assert.deepEqual(analyzeTelemetry(sample.filter((row) => !('requests' in row))), []);
});

test('local log search matches evidence across sources by trace, or narrows it by severity and service', () => {
  assert.deepEqual(findLogs(`What happened on trace ${traceId.slice(0, 8)}?`).map((row) => row.source),
    ['OTELLogs', 'ContainerLogV2', 'AppTraces']);
  assert.deepEqual(findLogs('Show checkout errors').map((row) => row.body), ['POST /checkout returned 504']);
  assert.deepEqual(findLogs('List payment logs').map((row) => row.source), ['OTELLogs']);
  assert.deepEqual(findLogs('Show warnings from Azure Monitor').map((row) => row.service), ['checkout']);
  assert.deepEqual(findLogs('Show inventory errors'), []);
  assert.deepEqual(findLogs(''), []);
});
