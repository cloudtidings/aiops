// Offline Chromium smoke test. Uses built-in CDP, not an installed test package.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../k8s/otel-demo/files/", import.meta.url));
const chromePath = process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
let onCapture;
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  if (url.pathname === "/test-capture") {
    let body = "";
    for await (const chunk of req) body += chunk;
    onCapture?.(JSON.parse(body));
    res.writeHead(204).end();
  } else if (url.pathname === "/rum-config.json") {
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ synthetic: true, serviceName: "aks-rum-demo", enabled: true,
      connectionString: "InstrumentationKey=00000000-0000-0000-0000-000000000001" }));
  } else if (url.pathname === "/api/demo") {
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ synthetic: true, scenario: url.searchParams.get("scenario"),
      traceId: req.headers.traceparent.split("-")[1], outcome: "success" }));
  } else if (["/", "/rum.js", "/web-vitals.js"].includes(url.pathname)) {
    const file = url.pathname === "/" ? "rum.html" : url.pathname.slice(1);
    res.setHeader("Content-Type", file.endsWith(".js") ? "text/javascript" : "text/html");
    res.end(await readFile(path.join(root, file)));
  } else {
    res.writeHead(404).end();
  }
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const profile = await mkdtemp(path.join(os.tmpdir(), "rum-browser-"));
const chrome = spawn(chromePath, ["--headless=new", "--disable-gpu", "--no-first-run",
  "--no-default-browser-check", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"],
  { stdio: "ignore" });

let socket;
try {
  let devtools;
  for (let i = 0; i < 100; i++) {
    try { devtools = await readFile(path.join(profile, "DevToolsActivePort"), "utf8"); break; }
    catch { await wait(100); }
  }
  assert.ok(devtools, "Chromium did not start");
  const port = Number(devtools.split("\n")[0]);
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" })).json();
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });
  let sequence = 0;
  const pending = new Map(), exceptions = [], failures = [], requests = new Map();
  socket.addEventListener("message", event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const { resolve, reject } = pending.get(message.id);
      pending.delete(message.id);
      message.error ? reject(new Error(message.error.message)) : resolve(message.result);
    } else if (message.method === "Runtime.exceptionThrown") {
      exceptions.push(message.params.exceptionDetails.text);
    } else if (message.method === "Network.requestWillBeSent") {
      requests.set(message.params.requestId, message.params.request.url);
    } else if (message.method === "Network.loadingFailed") {
      failures.push({ url: requests.get(message.params.requestId), error: message.params.errorText });
    }
  });
  const cdp = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++sequence;
    pending.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async expression => {
    const result = await cdp("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text);
    return result.result.value;
  };
  const openPage = async name => {
    const url = `http://127.0.0.1:${server.address().port}/?case=${name}`;
    await cdp("Page.navigate", { url });
    for (let i = 0; i < 100; i++) {
      try {
        if (await evaluate(`location.href === ${JSON.stringify(url)} && !!window.rumDemo?.enabled`)) return;
      } catch (error) {
        if (!/execution context.*(destroyed|not found)|cannot find context/i.test(error.message)) throw error;
      }
      await wait(50);
    }
    assert.fail(`SDK mock did not initialize for ${name}`);
  };
  await cdp("Page.enable");
  await cdp("Runtime.enable");
  await cdp("Network.enable");
  await cdp("Network.setBlockedURLs", { urls: ["*://js.monitor.azure.com/*"] });
  await cdp("Page.addScriptToEvaluateOnNewDocument", { source: `
    window.__testEvents = [];
    window.Microsoft = { ApplicationInsights: { ApplicationInsights: class {
      addTelemetryInitializer(callback) { this.initializer = callback; }
      loadAppInsights() {}
      trackEvent(data) {
        const item = {baseType: "EventData", baseData: data};
        if (this.initializer(item)) window.__testEvents.push(item);
      }
      trackPageView() {}
      trackPageViewPerformance() {}
      trackDependencyData() {}
      trackException() {}
      flush(async, callback) {
        if (!async) navigator.sendBeacon("/test-capture", JSON.stringify(window.__testEvents));
        if (callback) callback(true);
      }
    } } };
  ` });
  const click = async testId => {
    const point = await evaluate(`(() => {
      const r = document.querySelector('[data-testid="${testId}"]').getBoundingClientRect();
      return {x:r.x+r.width/2, y:r.y+r.height/2};
    })()`);
    await cdp("Input.dispatchMouseEvent", { type: "mouseMoved", ...point });
    await cdp("Input.dispatchMouseEvent", { type: "mousePressed", ...point, button: "left", clickCount: 1 });
    await cdp("Input.dispatchMouseEvent", { type: "mouseReleased", ...point, button: "left", clickCount: 1 });
  };
  for (const width of [1280, 390]) {
    await cdp("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: false });
    await openPage(width);
    await wait(300);
    await click("browse");
    for (let i = 0; i < 100 && !await evaluate("!document.querySelector('[data-testid=checkout]').disabled"); i++) await wait(20);
    assert.equal(await evaluate("!document.querySelector('[data-testid=checkout]').disabled"), true);
    await click("checkout");
    await wait(300);
    assert.equal(await evaluate("document.querySelector('#view-confirmation').hidden"), false);
    const result = await evaluate("window.rumDemo.flush()");
    assert.equal(result, true);
    const metrics = await evaluate("window.__testEvents.filter(e => e.baseData.name === 'rum.browser.performance').map(e => e.baseData)");
    assert.equal(metrics.length, 1);
    assert.equal(metrics[0].properties.inpMethod, "web_vitals");
    for (const name of ["fcpMs", "lcpMs", "cls", "inpMs"]) {
      assert.equal(typeof metrics[0].measurements[name], "number", `${name} missing at ${width}px`);
    }
    assert.equal(await evaluate("document.documentElement.scrollWidth <= window.innerWidth"), true);
    assert.doesNotMatch(JSON.stringify(metrics), /__rumPermit|interactionId|entries|selector/);
    console.log(`${width}px: browse/checkout/flush passed; FCP, LCP, CLS and INP reported`);
  }
  await openPage("pagehide");
  await wait(200);
  await click("browse");
  await wait(300);
  const sessionId = await evaluate("window.__testEvents.find(e => e.baseData.name === 'rum.session.start').baseData.properties.sessionId");
  let timeout;
  const captured = new Promise((resolve, reject) => {
    timeout = setTimeout(() => reject(new Error("pagehide did not flush")), 10000);
    onCapture = events => {
      if (events.some(item => item.baseData.properties?.sessionId === sessionId)) resolve(events);
    };
  });
  let last;
  try {
    await cdp("Page.navigate", { url: "about:blank" });
    last = (await captured).map(item => item.baseData);
  } finally {
    clearTimeout(timeout);
    onCapture = undefined;
  }
  assert.equal(last.filter(item => item.name === "rum.browser.performance").length, 1);
  assert.equal(last.filter(item => item.name === "rum.session.end").length, 1);
  assert.equal(last.find(item => item.name === "rum.browser.performance").properties.inpMethod, "web_vitals");
  console.log("Real pagehide: latest performance and session end sent exactly once.");
  assert.deepEqual(exceptions, []);
  const unexpected = failures.filter(f => !f.url?.startsWith("https://js.monitor.azure.com/"));
  assert.deepEqual(unexpected, []);
  console.log("No unexpected browser exceptions, network failures or horizontal overflow.");
} finally {
  socket?.close();
  chrome.kill("SIGTERM");
  await new Promise(resolve => chrome.once("exit", resolve));
  await rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  await new Promise(resolve => server.close(resolve));
}
