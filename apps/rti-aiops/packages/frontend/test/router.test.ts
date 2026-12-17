import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseHash, sectionOf } from '../src/lib/router.ts';

test('comparison routes are no longer available', () => {
  for (const hash of ['#/compare', '#/compare/123']) {
    const { route } = parseHash(hash);
    assert.deepEqual(route, { name: 'notFound', path: hash.slice(1) });
    assert.equal(sectionOf(route), null);
  }
});

test('on-call pages and rule editing remain available', () => {
  assert.deepEqual(parseHash('#/pages/123').route, { name: 'page', id: 123 });
  assert.deepEqual(parseHash('#/rules/456/edit').route, { name: 'ruleEdit', id: 456 });
});
