import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(new URL("../k8s/otel-demo/files/rum.js", import.meta.url), "utf8");

function harness({ vitals = true } = {}) {
  const callbacks = {};
  const events = [];
  const listeners = new Map();
  const nodes = new Map();
  const node = () => ({
    dataset: {}, hidden: false, children: [], textContent: "",
    addEventListener() {}, setAttribute() {}, removeAttribute() {}, focus() {},
    remove() {}, append() {}, prepend() {}
  });
  const document = {
    visibilityState: "visible", readyState: "complete",
    querySelector(selector) {
      if (!nodes.has(selector)) nodes.set(selector, node());
      return nodes.get(selector);
    },
    createElement: node, createTextNode: () => ({}),
    addEventListener(type, cb) { listeners.set(`document:${type}`, cb); }
  };
  class ApplicationInsights {
    addTelemetryInitializer(callback) { this.initializer = callback; }
    loadAppInsights() {}
    trackEvent(data) {
      const item = { baseType: "EventData", baseData: structuredClone(data) };
      if (this.initializer(item)) events.push(item.baseData);
    }
    trackPageView() {}
    flush(_async, callback) { callback?.(true); }
  }
  const webVitals = {};
  for (const name of ["FCP", "LCP", "CLS", "INP"]) {
    webVitals[`on${name}`] = (callback, options) => {
      assert.equal(options.reportAllChanges, true);
      callbacks[name] = callback;
    };
  }
  const window = {
    Microsoft: { ApplicationInsights: { ApplicationInsights } },
    addEventListener(type, cb) { listeners.set(`window:${type}`, cb); },
    ...(vitals ? { webVitals } : {})
  };
  const context = {
    window, document, crypto: webcrypto, Uint8Array, Object, Promise, Date, Number,
    setTimeout, clearTimeout, AbortController,
    performance: { now: () => 100, getEntriesByType: () => [] },
    requestAnimationFrame: cb => setTimeout(cb, 0),
    requestIdleCallback: cb => setTimeout(cb, 0),
    fetch: async () => ({ ok: true, json: async () => ({
      synthetic: true, serviceName: "aks-rum-demo", enabled: true,
      connectionString: "InstrumentationKey=00000000-0000-0000-0000-000000000001"
    }) })
  };
  vm.runInNewContext(source, context);
  return { window, document, callbacks, events, listeners };
}

test("SDK metrics are registered early, sanitized, and reported once at simulator flush", async () => {
  const h = harness();
  assert.deepEqual(Object.keys(h.callbacks).sort(), ["CLS", "FCP", "INP", "LCP"]);
  await h.window.rumDemo.ready;
  for (const [name, value] of Object.entries({ FCP: 12, LCP: 34, CLS: 0, INP: 56 })) {
    h.callbacks[name]({ value, entries: [{ target: "private", name: "secret" }], id: "private" });
  }
  assert.equal(await h.window.rumDemo.flush(), true);
  h.listeners.get("window:pagehide")();
  const performance = h.events.filter(event => event.name === "rum.browser.performance");
  assert.equal(performance.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(performance[0].measurements)), {
    fcpMs: 12, lcpMs: 34, cls: 0, inpMs: 56
  });
  assert.equal(performance[0].properties.inpMethod, "web_vitals");
  assert.doesNotMatch(JSON.stringify(performance), /private|secret|__rumPermit/);
  assert.equal(h.events.filter(event => event.name === "rum.session.end").length, 1);
});

test("pagehide during an in-flight flush reports the latest values only once", async () => {
  const h = harness();
  await h.window.rumDemo.ready;
  h.callbacks.INP({ value: 64 });
  const flushing = h.window.rumDemo.flush();
  h.callbacks.INP({ value: 88 });
  h.listeners.get("window:pagehide")();
  assert.equal(await flushing, true);
  const performance = h.events.filter(event => event.name === "rum.browser.performance");
  assert.equal(performance.length, 1);
  assert.equal(performance[0].measurements.inpMs, 88);
  assert.equal(h.events.filter(event => event.name === "rum.session.end").length, 1);
});

test("nonfinite and out-of-range values are omitted", async () => {
  const h = harness();
  await h.window.rumDemo.ready;
  h.callbacks.INP({ value: Infinity });
  h.callbacks.LCP({ value: 600001 });
  h.callbacks.CLS({ value: -1 });
  h.callbacks.FCP({ value: 5 });
  await h.window.rumDemo.flush();
  const event = h.events.find(event => event.name === "rum.browser.performance");
  assert.deepEqual(JSON.parse(JSON.stringify(event.measurements)), { fcpMs: 5 });
  assert.equal(event.properties.inpMethod, undefined);
});

test("hidden and pagehide finalize once without inventing unsupported metrics", async () => {
  const h = harness({ vitals: false });
  await h.window.rumDemo.ready;
  h.document.visibilityState = "hidden";
  h.listeners.get("document:visibilitychange")();
  h.listeners.get("window:pagehide")();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(h.events.filter(event => event.name === "rum.browser.performance").length, 0);
  assert.equal(h.events.filter(event => event.name === "rum.session.end").length, 1);
});
