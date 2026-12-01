import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { calculateAutomatic } from '../src/automaticTarget.ts';
import { defaultScenario } from '../src/model.ts';

// Compile this leaf component in memory: no browser automation or generated files.
const sourceURL = new URL('../src/CalculatorControls.tsx', import.meta.url);
const source = await readFile(sourceURL, 'utf8');
const compiled = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const resolved = compiled.replace(/from (['"])([^'"]+)\1/g, (_, quote, specifier) =>
  `from ${JSON.stringify(specifier.startsWith('.') ? new URL(`${specifier}.ts`, sourceURL).href : import.meta.resolve(specifier))}`);
const { CalculatorAssumptions, CalculatorControls, CalculatorPrintAssumptions, LiveCostPreview, OneTimeLoadSummary } = await import(`data:text/javascript;base64,${Buffer.from(resolved).toString('base64')}`);
const money = value => `$${value.toFixed(2)}`;
const render = (Component, props) => renderToStaticMarkup(createElement(Component, props));
const controls = scenario => render(CalculatorControls, {
  scenario, vendor: 'Datadog', onChange() {},
  field: key => createElement('label', { key }, key, createElement('input', { value: scenario[key], readOnly: true })),
});

test('calculator controls preserve defaults and visibly disclose workbook, regional and reservation boundaries', () => {
  const html = controls(defaultScenario());
  assert.match(html, /Workbook formula alignment pending—source workbook required/);
  assert.match(html, /Verify against the Excel estimator/);
  assert.match(html, /7 hot \/ 30 total retention days, 7:1 compression/);
  assert.match(html, /screenshot reports 4 CUs .* advisor’s closest case returns F2/);
  assert.match(html, /\$515\.62\/month .* \$260\.45\/month/);
  assert.match(html, /\$304\.22\/month, about 41% below its PAYG total/);
  assert.match(html, /reservations cover capacity, not storage/);
  assert.match(html, /value="westus3" selected/);
  assert.match(html, /type="checkbox" checked="".*Use a one-year Fabric/);
  assert.match(html, /<input[^>]*checked=""[^>]*value="grafana"/);
  assert.match(html, /\$0.18\/CU-hour/);
  assert.match(html, /\$938\/CU-year/);
  assert.match(html, /2026-11-25/);
  assert.match(html, /companion services retain dated West US 3/);
  assert.match(html, /full annual|Full annual/);
  assert.match(controls({ ...defaultScenario(), region: 'unknown' }), /No fallback price/);
});

test('live preview renders new values without a submit and suppresses stale totals for an invalid edit', () => {
  const scenario = defaultScenario();
  const before = render(LiveCostPreview, { result: calculateAutomatic(scenario), vendor: 'Datadog', money });
  scenario.logsGB = '1000';
  const after = render(LiveCostPreview, { result: calculateAutomatic(scenario), vendor: 'Datadog', money });
  assert.notEqual(after, before);
  assert.match(after, /aria-live="polite"/);
  const paused = render(LiveCostPreview, { result: null, vendor: 'Datadog', money });
  assert.match(paused, /Estimate paused/);
  assert.doesNotMatch(paused, /\$\d/);
});

test('native RTI copy does not impose optional Power BI licensing and excludes Grafana meters', () => {
  const scenario = { ...defaultScenario(), dashboard: 'fabric' };
  const html = controls(scenario);
  assert.match(html, /appropriate Fabric license and item permissions/);
  assert.match(html, /No Grafana hosting or user meters/);
  assert.doesNotMatch(html, /Pro|F64/);
});

test('one-time render separates PAYG compute, monthly retained storage and first-month setup', () => {
  const scenario = { ...defaultScenario(), oneTimeLoadEnabled: true, oneTimeLoadGB: '1000', oneTimeLoadHours: '24', fabricRetentionDays: '90' };
  const result = calculateAutomatic(scenario);
  const html = render(OneTimeLoadSummary, { result, money });
  assert.match(html, /One-off PAYG compute/);
  assert.match(html, /monthly run-rate while retained/);
  assert.match(html, /First-month loaded storage/);
  assert.match(html, /First-month target total/);
  assert.match(html, /separate PAYG burst/);
  assert.equal(result.oneTime.firstMonthStorage, result.oneTime.storageMonthlyWhileRetained);
  assert.equal(render(OneTimeLoadSummary, { result: calculateAutomatic(defaultScenario()), money }), '');
});

test('extracted calculator assumptions preserve on-screen and printed disclosures', () => {
  const scenario = { ...defaultScenario(), oneTimeLoadEnabled: true, oneTimeLoadGB: '1000', oneTimeLoadHours: '24' };
  const result = calculateAutomatic(scenario);
  const screen = render(CalculatorAssumptions, { result, money });
  assert.match(screen, /Workbook formula alignment pending—source workbook required/);
  assert.match(screen, /unused hours are lost/);
  assert.match(screen, /companion|Non-Fabric/);
  const labels = Object.fromEntries(Object.keys(scenario).map(key => [key, key]));
  const printed = render(CalculatorPrintAssumptions, { result, scenario, labels, money });
  assert.match(printed, /\$938\/CU-year/);
  assert.match(printed, /First-month loaded storage/);
  assert.match(printed, /firstMonthStorage|day-one import assumption/);
  assert.match(printed, /fabricRetentionDays/);
  assert.match(printed, /2026-11-25/);
  const paused = render(CalculatorPrintAssumptions, { result: null, scenario, labels, money });
  assert.match(paused, /Estimate paused/);
  assert.doesNotMatch(paused, /\$\d/);
});
