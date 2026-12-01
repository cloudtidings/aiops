import test from 'node:test';
import assert from 'node:assert/strict';
import { calculateAutomatic, normalizedAutomaticScenario, validateAutomaticScenario } from '../src/automaticTarget.ts';
import { calculate, defaultScenario, applyCXExample } from '../src/model.ts';
import { fabricPricing } from '../src/fabricPricing.ts';
import { exportDocument, restoreDocument } from '../src/persistence.ts';
import { initialPlan } from '../src/catalog.ts';

const line = (result, id) => result.target.lines.find(item => item.id === id);
const close = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-8, `${actual} != ${expected}`);

test('regional Fabric rates are exact catalog data; reservation is a fixed annual commitment', () => {
  const s = defaultScenario();
  assert.equal(s.region, 'westus3');
  assert.equal(s.fabricReservation, true);
  close(line(calculateAutomatic(s), 'fabric').amount, 2 * 938 / 12);
  s.days='15';s.hours='360';
  close(line(calculateAutomatic(s), 'fabric').amount, 2 * 938 / 12);
  s.days='30';
  s.hours = '0';
  close(line(calculateAutomatic(s), 'fabric').amount, 2 * 938 / 12);
  s.hours = '100';
  s.fabricReservation = false;
  close(line(calculateAutomatic(s), 'fabric').amount, 2 * 100 * .18);
  const other = fabricPricing.regions.find(region => region.paygCUHour !== .18);
  s.region = other.id;
  close(line(calculateAutomatic(s), 'fabric').amount, 2 * 100 * other.paygCUHour);
  assert.equal(calculateAutomatic(s).automatic.pricing.paygCUHour, other.paygCUHour);
  assert.equal(calculateAutomatic(s).automatic.pricing.checkedAt, fabricPricing.checkedAt);
});

test('unknown regions and missing regional reservation rates never fall back', () => {
  const s = { ...defaultScenario(), region: 'unrecognized region' };
  assert.equal(calculateAutomatic(s).target.complete, false);
  assert.equal(calculateAutomatic(s).savings, null);
  assert.equal(normalizedAutomaticScenario(s).region, 'unrecognized region');
  assert.equal(normalizedAutomaticScenario({ ...s, region: 'West US 3' }).region, 'westus3');
  const unavailable = fabricPricing.regions.find(region => region.reservedCUYear === null);
  if (unavailable) {
    s.region = unavailable.id;
    assert.equal(line(calculateAutomatic(s), 'fabric').amount, null);
    s.fabricReservation = false;
    assert.notEqual(line(calculateAutomatic(s), 'fabric').amount, null);
  }
});

test('source and Fabric retention are independent and Datadog public tiers use matching rates', () => {
  const s = defaultScenario();
  const before = calculateAutomatic(s);
  s.retention = '30';
  const sourceChanged = calculateAutomatic(s);
  assert.equal(sourceChanged.datadog.lines.find(item => item.id === 'logs-index').rate, 2.5);
  assert.equal(line(sourceChanged, 'storage').amount, line(before, 'storage').amount);
  s.fabricRetentionDays = '60';
  const targetChanged = calculateAutomatic(s);
  close(line(targetChanged, 'storage').amount, 13 * 60 / 5 * .023);
  assert.equal(targetChanged.datadog.total, sourceChanged.datadog.total);
  for (const [days, rate] of [['3', 1.06], ['7', 1.27], ['15', 1.7], ['30', 2.5]]) {
    s.retention = days;
    assert.equal(calculate(s).datadog.lines.find(item => item.id === 'logs-index').rate, rate);
  }
});

test('custom Datadog and Coralogix retention require matching quotes, never a day multiplier', () => {
  const s = { ...defaultScenario(), retention: '90' };
  assert.equal(calculateAutomatic(s).datadog.complete, false);
  s.indexRate = '4.2'; s.ddRetentionQuoteDays = '90';
  assert.equal(calculateAutomatic(s).datadog.lines.find(item => item.id === 'logs-index').rate, 4.2);
  s.retention = '91';
  assert.equal(calculateAutomatic(s).datadog.complete, false);
  assert.equal(calculateAutomatic(s).savings, null);
  s.ddContract = '1234'; s.discount = '10';
  assert.equal(calculateAutomatic(s).datadog.total, 1234);
  const cx = applyCXExample(defaultScenario());
  assert.equal(calculateAutomatic(cx, 'Coralogix').coralogix.complete, false);
  cx.cxExample = false; cx.cxQuoteRetentionDays = cx.cxRetentionDays;
  const quoted = calculateAutomatic(cx, 'Coralogix');
  assert.equal(quoted.coralogix.complete, true);
  cx.cxRetentionDays = '60';
  assert.equal(calculateAutomatic(cx, 'Coralogix').coralogix.complete, false);
  assert.equal(calculateAutomatic(cx, 'Coralogix').savings, null);
  assert.equal(calculateAutomatic(cx, 'Coralogix').coralogix.lines.find(item => item.id === 'cx-log-High').amount,
    quoted.coralogix.lines.find(item => item.id === 'cx-log-High').amount);
  cx.cxContract = '876'; cx.cxDiscount = '10';
  assert.equal(calculateAutomatic(cx, 'Coralogix').coralogix.total, 876);
});

test('native Fabric removes both Grafana charges and discloses access/licensing constraints', () => {
  const s = defaultScenario();
  const before = calculateAutomatic(s);
  s.dashboard = 'fabric';
  const after = calculateAutomatic(s);
  assert.ok(!line(after, 'grafana'));
  assert.ok(!line(after, 'users'));
  close(before.target.total - after.target.total, line(before, 'grafana').amount + line(before, 'users').amount);
  assert.match(after.automatic.assumptions.join('\n'), /tenant.enabled access.*Fabric license.*item permissions/i);
  assert.doesNotMatch(after.automatic.assumptions.join('\n'), /Pro|F64 viewing/);
});

test('one-time load uses PAYG burst/window, not a second reservation or recurring monthly volume', () => {
  const s = defaultScenario();
  const before = calculateAutomatic(s);
  Object.assign(s, { oneTimeLoadEnabled: true, oneTimeLoadGB: '1000', oneTimeLoadHours: '24' });
  const result = calculateAutomatic(s);
  assert.deepEqual(result.target, before.target);
  assert.equal(result.savings, before.savings);
  assert.equal(result.automatic.monthlyGB, before.automatic.monthlyGB);
  assert.equal(result.oneTime.capacityUnits, 32);
  assert.equal(result.oneTime.peakCapacityUnits, 34);
  close(result.oneTime.computeCost, 32 * 24 * .18);
  close(result.oneTime.retainedGB, 200);
  close(result.oneTime.storageMonthlyWhileRetained, 200 * .023);
  close(result.oneTime.firstMonthStorage, 200 * .023 * 15 / 30);
  close(result.oneTime.total, result.oneTime.computeCost + result.oneTime.firstMonthStorage);
  close(result.firstMonthTotal, result.target.total + result.oneTime.total);
  s.oneTimeLoadHours = '1';
  assert.ok(calculateAutomatic(s).oneTime.capacityUnits > result.oneTime.capacityUnits);
  s.oneTimeLoadGB = '1000000000';
  assert.equal(calculateAutomatic(s).oneTime.complete, false);
  assert.equal(calculateAutomatic(s).firstMonthTotal, null);
  assert.deepEqual(calculateAutomatic(s).target, before.target);
});

test('multi-month loaded retention charges only one month of storage in month one, not the full lifecycle', () => {
  const s = { ...defaultScenario(), oneTimeLoadEnabled: true, oneTimeLoadGB: '1000', oneTimeLoadHours: '24', fabricRetentionDays: '90' };
  const result = calculateAutomatic(s);
  close(result.oneTime.storageMonthlyWhileRetained, 200 * .023);
  close(result.oneTime.firstMonthStorage, 200 * .023);
  close(result.oneTime.total, result.oneTime.computeCost + 200 * .023);
  close(result.firstMonthTotal, result.target.total + result.oneTime.computeCost + 200 * .023);
  close(result.savings, result.datadog.total - result.target.total);
});

test('zero, blank, invalid and peak-range guards never turn unknown load/window into zero', () => {
  const s = { ...defaultScenario(), oneTimeLoadEnabled: true, oneTimeLoadGB: '0' };
  assert.equal(calculateAutomatic(s).oneTime.total, 0);
  for (const [key, value] of [['oneTimeLoadGB', ''], ['oneTimeLoadGB', '-1'], ['oneTimeLoadHours', '0'], ['oneTimeLoadHours', ''], ['oneTimeLoadHours', '721'], ['fabricRetentionDays', '0'], ['retention', ''], ['cxRetentionDays', '0'], ['hours', '']]) {
    const invalid = { ...s, [key]: value };
    assert.ok(validateAutomaticScenario(invalid)[key], key);
    assert.throws(() => calculateAutomatic(invalid));
  }
});

test('new assumptions survive strict persistence; only known additions default for old documents', () => {
  const s = { ...defaultScenario(), dashboard: 'fabric', region: 'eastus', fabricReservation: false,
    fabricRetentionDays: '90', retention: '45', ddRetentionQuoteDays: '45', oneTimeLoadEnabled: true, oneTimeLoadGB: '100', oneTimeLoadHours: '8' };
  const doc = exportDocument('Datadog', initialPlan(), s);
  const restored = restoreDocument(JSON.stringify(doc));
  for (const key of ['dashboard', 'region', 'fabricReservation', 'fabricRetentionDays', 'retention', 'ddRetentionQuoteDays', 'oneTimeLoadEnabled', 'oneTimeLoadGB', 'oneTimeLoadHours'])
    assert.equal(restored.scenario[key], s[key], key);
  assert.equal(doc.calculation.oneTime.enabled, true);
  const legacy = structuredClone(doc);
  for (const key of ['dashboard','fabricReservation','fabricRetentionDays','cxRetentionDays','ddRetentionQuoteDays','cxQuoteRetentionDays','oneTimeLoadEnabled','oneTimeLoadGB','oneTimeLoadHours'])
    delete legacy.scenario[key];
  legacy.scenario.retention = '15'; legacy.scenario.region = 'West US 3';
  const old = restoreDocument(JSON.stringify(legacy)).scenario;
  assert.equal(old.region, 'westus3');
  assert.equal(old.dashboard, 'grafana');
  assert.equal(old.fabricReservation, true);
  assert.equal(old.oneTimeLoadEnabled, false);
  for (const patch of [{ apiKey: 'secret' }, { unknown: 'x' }, { dashboard: 'free' }, { fabricReservation: 'yes' }])
    assert.throws(() => restoreDocument(JSON.stringify({ ...doc, scenario: { ...doc.scenario, ...patch } })));
});
