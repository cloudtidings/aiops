import { writeFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

export function readSettings(env = process.env) {
  const target = new URL(env.TARGET_URL || 'http://rum-web:8080');
  const interval = Number(env.SESSION_INTERVAL_SECONDS || 60);
  if (target.protocol !== 'http:' || !['rum-web', 'localhost', '127.0.0.1'].includes(target.hostname)
      || target.username || target.password || target.search || target.hash || target.pathname !== '/'
      || !Number.isInteger(interval) || interval < 30 || interval > 3600) {
    throw new Error('Use the internal RUM demo origin and a 30-3600 second interval.');
  }
  return { target: target.origin, interval };
}

export async function simulate(browser, target, includeError) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  let accepted = 0;
  let rejected = 0;
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(20_000);
    page.on('response', async response => {
      const url = new URL(response.url());
      if (!/(^|\.)in\.applicationinsights\.azure\.com$|(^|\.)services\.visualstudio\.com$/.test(url.hostname)
          || !url.pathname.endsWith('/v2/track')) return;
      try {
        const result = await response.json();
        accepted += Number(result.itemsAccepted || 0);
        rejected += Number(result.itemsReceived || 0) - Number(result.itemsAccepted || 0);
      } catch {
        rejected++;
      }
    });
    await page.goto(target, { waitUntil: 'networkidle' });
    const enabled = await page.evaluate(async () => {
      await window.rumDemo.ready;
      return window.rumDemo.enabled;
    });
    if (!enabled) throw new Error('Browser telemetry is disabled.');
    await page.getByTestId('browse').click();
    await page.waitForTimeout(1500);
    await page.getByTestId('checkout').click();
    await page.waitForTimeout(1500);
    const inertControl = page.getByTestId('inert-demo-control');
    await inertControl.click();
    await inertControl.click();
    await inertControl.click();
    if (includeError) await page.getByTestId('client-error').click();
    await page.evaluate(() => window.rumDemo.flush());
    await page.waitForTimeout(5000);
    return { sdkEnabled: enabled, accepted, rejected, success: accepted > 0 && rejected === 0 };
  } finally {
    await context.close();
  }
}

async function main() {
  const settings = readSettings();
  const { chromium } = await import('playwright');
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  let running = true;
  let attempt = 0;
  let lastSuccessfulIngest = 0;
  const stop = () => { running = false; };
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
  try {
    while (running) {
      attempt++;
      let result;
      try {
        result = await simulate(browser, settings.target, true);
      } catch (error) {
        result = { success: false, errorType: error.name };
      }
      const lastAttempt = Date.now();
      if (result.success) lastSuccessfulIngest = lastAttempt;
      await writeFile('/tmp/rum-health.json', JSON.stringify({ lastAttempt, lastSuccessfulIngest, ...result }));
      console.log(JSON.stringify({ synthetic: true, attempt, ...result }));
      for (let second = 0; running && second < settings.interval; second++) {
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
    }
  } finally {
    await browser.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => { console.error('Synthetic browser process failed.'); process.exitCode = 1; });
}
