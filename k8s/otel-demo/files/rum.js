/* Standalone synthetic RUM. No automatic collection, persistence, or free-form input. */
(() => {
  "use strict";

  const SERVICE = "aks-rum-demo";
  const CANONICAL = "https://synthetic.invalid/rum/";
  const PAGES = ["catalog", "checkout", "confirmation"];
  const SCENARIOS = ["browse", "checkout"];
  const EVENT_MEASUREMENTS = {
    "rum.session.start": [],
    "rum.interaction": [],
    "rum.browser.performance": ["navigationLoadMs", "fcpMs", "lcpMs", "cls", "inpMs"],
    "rum.browser.long_task": ["count", "maxDurationMs"],
    "rum.browser.frustration": ["clickCount"],
    "rum.feature_flag.evaluation": [],
    "rum.session.end": ["sessionDurationMs"]
  };
  const EVENT_PROPERTY_VALUES = {
    "rum.interaction": {
      action: ["browse", "checkout", "client_error"],
      scenario: SCENARIOS
    },
    "rum.browser.performance": {
      inpMethod: ["web_vitals"]
    },
    "rum.browser.frustration": {
      signal: ["dead_click", "rage_click", "error_click"],
      actionId: ["browse", "checkout", "client-error", "inert-demo-control"]
    },
    "rum.feature_flag.evaluation": {
      flag: ["synthetic-checkout-layout"],
      variant: ["baseline"]
    }
  };
  const EVENT_REQUIRED_PROPERTIES = {
    "rum.browser.frustration": ["signal", "actionId"],
    "rum.feature_flag.evaluation": ["flag", "variant"]
  };
  const EVENT_MEASUREMENT_RANGES = {
    navigationLoadMs: [0, 600000],
    fcpMs: [0, 600000],
    lcpMs: [0, 600000],
    cls: [0, 10],
    inpMs: [0, 60000],
    count: [0, 1000],
    maxDurationMs: [0, 60000],
    clickCount: [1, 5],
    sessionDurationMs: [0, 86400000]
  };
  const $ = selector => document.querySelector(selector);
  const browse = $('[data-testid="browse"]');
  const checkout = $('[data-testid="checkout"]');
  const clientError = $('[data-testid="client-error"]');
  const inertControl = $('[data-testid="inert-demo-control"]');
  const telemetryStatus = $('[data-testid="telemetry-status"]');
  let sdk, sessionId, permit, pageName = "catalog", initialized = false;
  let failed = false, disabled = false, busy = false, hasBasket = false;
  let flushPending = false, resolveReady, sessionStartedAt = 0, sessionEnded = false;
  const ready = new Promise(resolve => { resolveReady = resolve; });
  const vitalObservers = [];
  const vitalSent = new Set();
  const observedTypes = new Set();
  const browserMeasurements = {};
  const longTaskMeasurements = { count: 0, maxDurationMs: 0 };
  const clickBursts = new Map();
  const CLICK_BURST_MS = 2000;
  const RAGE_CLICK_COUNT = 3;
  const MAX_CLICK_COUNT = 5;
  const MAX_LONG_TASKS = 1000;
  const MAX_LONG_TASK_DURATION_MS = 60000;
  const MAX_SESSION_DURATION_MS = 86400000;

  // The simulator can await startup and flushing. Health contains booleans only,
  // never the connection string, session/trace IDs, SDK, or response bodies.
  window.rumDemo = Object.freeze({
    ready,
    get enabled() { return initialized; },
    get status() {
      return Object.freeze({ ready: initialized, enabled: initialized, failed, disabled, busy, flushPending });
    },
    flush
  });

  function uuid() {
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const h = Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
  }

  function hex(bytes) {
    let id;
    do {
      id = Array.from(crypto.getRandomValues(new Uint8Array(bytes)),
        b => b.toString(16).padStart(2, "0")).join("");
    } while (/^0+$/.test(id));
    return id;
  }

  function properties(extra = {}) {
    return { synthetic: "true", "service.name": SERVICE,
      "deployment.environment.name": "aks", sessionId, pageName, ...extra, __rumPermit: permit };
  }

  function recent(message) {
    $("#events-empty")?.remove();
    const row = document.createElement("li");
    const time = document.createElement("time");
    time.dateTime = new Date().toISOString();
    time.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    row.append(time, document.createTextNode(message));
    const list = $("#recent-events");
    list.prepend(row);
    while (list.children.length > 6) list.lastElementChild.remove();
  }

  function status(message, error = false) {
    telemetryStatus.textContent = message;
    telemetryStatus.dataset.state = error ? "error" : "ready";
  }

  function controls() {
    browse.disabled = !initialized || busy;
    checkout.disabled = !initialized || busy || !hasBasket || pageName !== "checkout";
    clientError.disabled = !initialized || busy;
    $(".shop").setAttribute("aria-busy", String(busy));
  }

  // Runs after the SDK's context plugins and before its sender. A private
  // in-memory permit admits our calls only; replace, don't merely redact,
  // context and custom fields so new SDK defaults cannot leak URLs or identity.
  function allowTelemetry(item) {
    const base = item.baseData;
    const input = base?.properties || {};
    if (input.__rumPermit !== permit || !PAGES.includes(input.pageName)) return false;
    const allowedTypes = ["EventData", "PageviewData", "PageviewPerformanceData", "ExceptionData", "RemoteDependencyData"];
    if (!allowedTypes.includes(item.baseType)) return false;
    const clean = {
      synthetic: "true", "service.name": SERVICE, "deployment.environment.name": "aks",
      sessionId, pageName: input.pageName
    };
    let traceId;
    if (item.baseType === "EventData") {
      if (!Object.hasOwn(EVENT_MEASUREMENTS, base.name)) return false;
      const propertyValues = EVENT_PROPERTY_VALUES[base.name] || {};
      for (const [name, allowedValues] of Object.entries(propertyValues)) {
        if (typeof input[name] === "string" && allowedValues.includes(input[name])) clean[name] = input[name];
      }
      for (const name of EVENT_REQUIRED_PROPERTIES[base.name] || []) {
        if (!Object.hasOwn(clean, name)) return false;
      }
      const measurements = {};
      for (const name of EVENT_MEASUREMENTS[base.name]) {
        const value = base.measurements?.[name];
        const range = EVENT_MEASUREMENT_RANGES[name];
        if (Number.isFinite(value) && range && value >= range[0] && value <= range[1] &&
            (!["count", "clickCount", "sessionDurationMs"].includes(name) || Number.isInteger(value))) {
          measurements[name] = value;
        }
      }
      base.measurements = measurements;
      if (base.name === "rum.browser.performance" && measurements.inpMs !== undefined) {
        // Never allow an unlabelled or differently calculated INP through.
        if (clean.inpMethod !== "web_vitals") delete measurements.inpMs;
      } else {
        delete clean.inpMethod;
      }
    } else if (item.baseType === "RemoteDependencyData") {
      if (!SCENARIOS.includes(input.scenario) ||
          !/^[0-9a-f]{32}$/.test(input.traceId) ||
          !new RegExp(`^\\|${input.traceId}\\.[0-9a-f]{16}\\.$`).test(base.id)) return false;
      traceId = input.traceId;
      clean.traceId = traceId;
      if (["success", "error"].includes(input.outcome)) clean.outcome = input.outcome;
      base.name = `GET /api/demo (${input.scenario})`;
      base.data = "GET /api/demo";
      // The SDK resolves relative dependency targets against document.location
      // during serialization. Use a reserved absolute URL, never a bare label.
      base.target = "https://synthetic.invalid/api/demo";
      base.type = "Fetch";
      base.responseCode = /^\d{1,3}$/.test(String(base.responseCode)) ? Number(base.responseCode) : 0;
      clean.scenario = input.scenario;
      delete base.correlationContext;
      base.measurements = {};
    } else if (item.baseType === "ExceptionData") {
      // Deliberate exceptions have a fixed message and no source URL/stack.
      base.exceptions = [{ typeName: "SyntheticClientError", message: "Intentional synthetic client error",
        hasFullStack: false, stack: "", parsedStack: [] }];
      base.severityLevel = 3;
      base.measurements = {};
    } else {
      base.name = `Synthetic shop · ${input.pageName}`;
      base.uri = CANONICAL + input.pageName;
      base.url = CANONICAL + input.pageName;
      if (SCENARIOS.includes(input.scenario)) clean.scenario = input.scenario;
      delete base.refUri;
      base.measurements = {};
    }
    base.properties = clean;
    item.data = {};
    item.ext = { app: { sesId: sessionId } };
    item.tags = { "ai.cloud.role": SERVICE, "ai.session.id": sessionId };
    if (traceId) item.tags["ai.operation.id"] = traceId;
    return true;
  }

  function event(name, extra = {}, measurements = {}) {
    sdk.trackEvent({ name, properties: properties(extra), measurements });
  }

  function page(scenario) {
    // Explicit zero duration bypasses SDK automatic page-performance scheduling.
    sdk.trackPageView({ name: `Synthetic shop · ${pageName}`, uri: CANONICAL + pageName,
      properties: properties(scenario ? { scenario } : {}), measurements: {}, duration: 0 });
    recent(`Page view · ${pageName}`);
  }

  function navigate(next, scenario) {
    pageName = next;
    for (const name of PAGES) {
      $(`#view-${name}`).hidden = name !== next;
      const step = $(`#step-${name}`);
      if (name === next) step.setAttribute("aria-current", "step");
      else step.removeAttribute("aria-current");
    }
    page(scenario);
    $(`#heading-${next}`).focus({ preventScroll: true });
  }

  async function request(scenario) {
    if (!initialized || busy || (scenario === "checkout" && !hasBasket)) return;
    busy = true;
    controls();
    $("#action-error").hidden = true;
    $("#action-status").textContent = scenario === "browse" ? "Browsing demo catalog…" : "Running simulated checkout…";
    event("rum.interaction", { action: scenario, scenario });
    const traceId = hex(16), spanId = hex(8), start = performance.now();
    const abort = new AbortController();
    const timeout = setTimeout(() => abort.abort(), 15000);
    let code = 0, success = false, outcome = "error";
    try {
      const response = await fetch(`/api/demo?scenario=${scenario}`, {
        method: "GET", credentials: "omit", cache: "no-store", redirect: "error",
        referrerPolicy: "no-referrer", signal: abort.signal,
        headers: { traceparent: `00-${traceId}-${spanId}-01`, baggage: `demo.run_id=${sessionId}` }
      });
      code = response.status;
      if (!response.ok) throw new Error("http");
      const result = await response.json();
      if (result.synthetic !== true || result.scenario !== scenario ||
          result.traceId !== traceId || !["success", "error"].includes(result.outcome)) throw new Error("contract");
      outcome = result.outcome;
      if (outcome !== "success") throw new Error("backend");
      success = true;
    } catch {
      // Never display or export arbitrary network error strings/response bodies.
      $("#action-error").textContent = code >= 400
        ? `Demo ${scenario} failed (HTTP ${code}). Try browsing again.`
        : `Demo ${scenario} did not complete or returned an invalid trace response. Try browsing again.`;
      $("#action-error").hidden = false;
    } finally {
      clearTimeout(timeout);
      sdk.trackDependencyData({
        id: `|${traceId}.${spanId}.`, name: `GET /api/demo (${scenario})`,
        target: "synthetic-gateway", data: "GET /api/demo", type: "Fetch",
        startTime: new Date(Date.now() - (performance.now() - start)),
        duration: performance.now() - start, responseCode: code, success,
        properties: properties({ scenario, traceId, outcome })
      });
      recent(`Dependency · ${scenario} · ${success ? "success" : "failed"} · HTTP ${code}`);
      $("#action-status").textContent = success ? `Demo ${scenario} completed.` : "";
      if (success) {
        hasBasket = scenario === "browse";
        navigate(scenario === "browse" ? "checkout" : "confirmation", scenario);
      }
      busy = false;
      controls();
    }
  }

  function observe(type, callback, options = {}) {
    if (!window.PerformanceObserver || !PerformanceObserver.supportedEntryTypes?.includes(type)) return;
    try {
      const observer = new PerformanceObserver(list => callback(list.getEntries()));
      observer.observe({ type, buffered: true, ...options });
      observedTypes.add(type);
      vitalObservers.push({ observer, callback });
    } catch { /* Unsupported metrics are omitted, not fabricated. */ }
  }

  function captureVitals() {
    // Keep only numeric metric values. Never forward the library's entries,
    // element references, metric IDs, attribution, or navigation metadata.
    for (const [name, field] of [["FCP", "fcpMs"], ["LCP", "lcpMs"],
      ["CLS", "cls"], ["INP", "inpMs"]]) {
      try {
        window.webVitals?.[`on${name}`]?.(metric => {
          const value = metric.value;
          const [min, max] = EVENT_MEASUREMENT_RANGES[field];
          if (!sessionEnded && Number.isFinite(value) && value >= min && value <= max) {
            browserMeasurements[field] = value;
          }
        }, { reportAllChanges: true, ...(name === "INP" ? { durationThreshold: 16 } : {}) });
      } catch { /* Missing or unsupported metrics remain absent. */ }
    }
    observe("longtask", entries => {
      for (const entry of entries) {
        if (!Number.isFinite(entry.duration) || entry.duration <= 0) continue;
        longTaskMeasurements.count = Math.min(MAX_LONG_TASKS, longTaskMeasurements.count + 1);
        longTaskMeasurements.maxDurationMs = Math.max(longTaskMeasurements.maxDurationMs,
          Math.min(MAX_LONG_TASK_DURATION_MS, Math.round(entry.duration)));
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden" && initialized) {
        // web-vitals processes its hidden callbacks in the window capture phase,
        // before this document listener. Do not rely on a background timer.
        finalizeVitals();
        endSession();
        sdk.flush(false);
      }
    });
    window.addEventListener("pagehide", () => {
      if (!initialized) return;
      finalizeVitals();
      endSession();
      sdk.flush(false);
    });
  }

  function finalizeVitals() {
    for (const { observer, callback } of vitalObservers) callback(observer.takeRecords());
    navigationTiming();
    if (!vitalSent.has("performance") && Object.keys(browserMeasurements).length > 0) {
      const performanceProperties = { pageName: "catalog" };
      if (browserMeasurements.inpMs !== undefined) {
        performanceProperties.inpMethod = "web_vitals";
      }
      event("rum.browser.performance", performanceProperties, browserMeasurements);
      vitalSent.add("performance");
    }
    if (observedTypes.has("longtask") && !vitalSent.has("long-task")) {
      event("rum.browser.long_task", { pageName: "catalog" }, longTaskMeasurements);
      vitalSent.add("long-task");
    }
    // Only the independent long-task observer is ours to disconnect.
    for (const { observer } of vitalObservers) observer.disconnect();
  }

  function endSession() {
    if (!initialized || sessionEnded) return;
    sessionEnded = true;
    const duration = Math.min(MAX_SESSION_DURATION_MS,
      Math.max(0, Math.round(performance.now() - sessionStartedAt)));
    event("rum.session.end", {}, { sessionDurationMs: duration });
    recent("Synthetic session ended");
  }

  function frustration(signal, actionId, clickCount) {
    event("rum.browser.frustration", { signal, actionId }, { clickCount });
    recent(`Synthetic ${signal.replace("_", " ")} · ${actionId}`);
  }

  function trackAllowlistedClick(actionId, isInert = false) {
    if (!initialized) return;
    const now = performance.now();
    const previous = clickBursts.get(actionId);
    const timestamps = previous && now - previous.lastAt <= CLICK_BURST_MS ? previous.timestamps : [];
    timestamps.push(now);
    while (timestamps.length > MAX_CLICK_COUNT) timestamps.shift();
    const rageSent = previous && now - previous.lastAt <= CLICK_BURST_MS ? previous.rageSent : false;
    clickBursts.set(actionId, { timestamps, lastAt: now, rageSent });
    if (isInert) frustration("dead_click", actionId, 1);
    const current = clickBursts.get(actionId);
    if (!current.rageSent && current.timestamps.length >= RAGE_CLICK_COUNT) {
      current.rageSent = true;
      frustration("rage_click", actionId, Math.min(MAX_CLICK_COUNT, current.timestamps.length));
    }
  }

  function timespan(ms) {
    const value = Math.max(0, Math.round(ms));
    return `${String(Math.floor(value / 3600000)).padStart(2, "0")}:${String(Math.floor(value / 60000) % 60).padStart(2, "0")}:${String(Math.floor(value / 1000) % 60).padStart(2, "0")}.${String(value % 1000).padStart(3, "0")}`;
  }

  function navigationTiming() {
    const n = performance.getEntriesByType("navigation")[0];
    if (!n || n.loadEventEnd <= 0 || vitalSent.has("navigation")) return;
    vitalSent.add("navigation");
    const m = {
      navigationLoadMs: n.loadEventEnd - n.startTime,
      requestMs: n.responseStart - n.requestStart,
      responseMs: n.responseEnd - n.responseStart
    };
    if (m.navigationLoadMs > 0) browserMeasurements.navigationLoadMs = m.navigationLoadMs;
    if (typeof sdk.trackPageViewPerformance === "function") {
      sdk.trackPageViewPerformance({
        name: "Synthetic shop · catalog", uri: CANONICAL + "catalog",
        properties: properties({ pageName: "catalog" }), isValid: true,
        duration: timespan(m.navigationLoadMs), perfTotal: timespan(m.navigationLoadMs),
        networkConnect: timespan(n.connectEnd - n.startTime),
        sentRequest: timespan(m.requestMs), receivedResponse: timespan(m.responseMs),
        domProcessing: timespan(n.loadEventEnd - n.responseEnd)
      });
    }
  }

  async function flush() {
    await ready;
    if (!initialized) return false;
    if (flushPending) return false;
    flushPending = true;
    try {
      // web-vitals has no public flush API. Allow pending paint/Event Timing
      // observer callbacks and their idle work to run before a visible checkpoint.
      // A hidden/pagehide event still finalizes synchronously if this is pending.
      if (!sessionEnded && document.visibilityState === "visible") {
        await new Promise(resolve => {
          const timeout = setTimeout(resolve, 250);
          requestAnimationFrame(() => requestAnimationFrame(() => {
            const idle = window.requestIdleCallback || (callback => setTimeout(callback, 0));
            idle(() => { clearTimeout(timeout); resolve(); });
          }));
        });
      }
      finalizeVitals();
      endSession();
      const result = await new Promise(resolve => {
        const timeout = setTimeout(() => resolve(false), 10000);
        sdk.flush(true, complete => { clearTimeout(timeout); resolve(complete !== false); });
      });
      status(result ? "SDK flush completed · ingestion not verified" : "SDK flush timed out · delivery not verified", !result);
      return result;
    } catch {
      status("SDK flush unavailable · delivery not verified", true);
      return false;
    } finally { flushPending = false; }
  }

  function waitForSdk() {
    return new Promise((resolve, reject) => {
      const start = performance.now();
      const check = () => {
        const Constructor = window.Microsoft?.ApplicationInsights?.ApplicationInsights;
        if (typeof Constructor === "function") resolve(Constructor);
        else if (performance.now() - start >= 10000) reject(new Error("cdn"));
        else setTimeout(check, 50);
      };
      check();
    });
  }

  async function start() {
    let startupStage = "config";
    try {
      const abort = new AbortController();
      const timeout = setTimeout(() => abort.abort(), 10000);
      let config;
      try {
        const response = await fetch("/rum-config.json", {
          credentials: "omit", cache: "no-store", redirect: "error",
          referrerPolicy: "no-referrer", signal: abort.signal
        });
        if (!response.ok) throw new Error("config");
        config = await response.json();
      } finally { clearTimeout(timeout); }
      if (config.synthetic !== true || config.serviceName !== SERVICE || typeof config.enabled !== "boolean") throw new Error("config");
      if (!config.enabled) {
        disabled = true;
        status("Telemetry disabled by demo configuration");
        resolveReady(false);
        return;
      }
      if (typeof config.connectionString !== "string" ||
          !/InstrumentationKey=[0-9a-f-]{36}(;|$)/i.test(config.connectionString)) throw new Error("config");
      startupStage = "SDK";
      const Constructor = await waitForSdk();
      sessionId = uuid();
      permit = uuid();
      sdk = new Constructor({ config: {
        connectionString: config.connectionString,
        disableCookiesUsage: true,
        cookieCfg: { enabled: false },
        isStorageUseDisabled: true,
        enableSessionStorageBuffer: false,
        disableAjaxTracking: true,
        disableFetchTracking: true,
        disableExceptionTracking: true,
        enableAutoRouteTracking: false,
        autoTrackPageVisitTime: false,
        overridePageViewDuration: true,
        enableUnhandledPromiseRejectionTracking: false,
        disableUserInitMessage: true,
        enableDebug: false,
        loggingLevelConsole: 0,
        loggingLevelTelemetry: 0,
        enablePerfMgr: false,
        disableFlushOnBeforeUnload: true,
        disableFlushOnUnload: true,
        maxBatchInterval: 15000,
        // FeatureOptInMode.Disable = 2. Both SDK usage and internal stats
        // are separate from application telemetry and must be opted out.
        featureOptIn: { SdkStats: { mode: 2 }, sdkStats: { mode: 2 },
          iKeyUsage: { mode: 2 }, CdnUsage: { mode: 2 }, SdkLoaderVer: { mode: 2 } },
        extensionConfig: {
          AppInsightsCfgSyncPlugin: { syncMode: 0, blkCdnCfg: true, cfgUrl: "" }
        }
      } });
      sdk.addTelemetryInitializer(allowTelemetry);
      sdk.loadAppInsights();
      initialized = true;
      sessionStartedAt = performance.now();
      event("rum.session.start", { pageName: "catalog" });
      event("rum.feature_flag.evaluation", {
        flag: "synthetic-checkout-layout",
        variant: "baseline"
      });
      recent("Synthetic session started");
      page();
      if (document.readyState === "complete") navigationTiming();
      else window.addEventListener("load", () => setTimeout(navigationTiming, 0), { once: true });
      status("SDK ready · explicit synthetic telemetry only");
      controls();
      resolveReady(true);
    } catch {
      failed = true;
      status(`Telemetry unavailable: ${startupStage} startup failed. Check demo configuration or CDN access, then reload.`, true);
      controls();
      resolveReady(false);
    }
  }

  browse.addEventListener("click", () => void request("browse"));
  checkout.addEventListener("click", () => void request("checkout"));
  browse.addEventListener("click", () => trackAllowlistedClick("browse"));
  checkout.addEventListener("click", () => trackAllowlistedClick("checkout"));
  inertControl.addEventListener("click", () => trackAllowlistedClick("inert-demo-control", true));
  clientError.addEventListener("click", () => {
    if (!initialized || busy) return;
    trackAllowlistedClick("client-error");
    frustration("error_click", "client-error", 1);
    event("rum.interaction", { action: "client_error" });
    const exception = new Error("Intentional synthetic client error");
    exception.name = "SyntheticClientError";
    sdk.trackException({ exception, severityLevel: 3, properties: properties() });
    recent("Intentional client exception queued");
    status("Client exception queued · demo remains usable");
  });
  captureVitals();
  void start();
})();
