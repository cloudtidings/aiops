import { mkdtempSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { pathToFileURL } from 'node:url';

// npx puts the selected CLI's bin directory on PATH, not on Node's module path.
const require = createRequire(import.meta.url);
const manifest = require.resolve('@microsoft/rayfin-cli/package.json', { paths: process.env.PATH.split(delimiter) });
const auth = new URL(require(manifest).exports['./_internal/auth'].import, pathToFileURL(manifest));

// A pre-existing cache can allow plaintext fallback. Probe only a fresh profile.
const profile = mkdtempSync(join(tmpdir(), 'aiops-rayfin-'));
try {
  process.env.RAYFIN_CONFIG_DIR = profile;
  process.env.RAYFIN_ENCRYPTION_FALLBACK_ENABLED = 'false';
  process.env.RAYFIN_TELEMETRY_OPTOUT = '1';
  const { createCachePlugin, RAYFIN_CONFIG_DIR } = await import(auth);
  if (RAYFIN_CONFIG_DIR !== profile) throw new Error('Rayfin did not select the isolated test profile.');
  await createCachePlugin();
} catch (error) {
  if (!error.message?.startsWith('OS keychain is not available')) throw error;
  console.error('Rayfin: OS keychain is not available.');
  process.exitCode = 1;
} finally {
  rmSync(profile, { recursive: true });
}
