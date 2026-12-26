// Local stdin adapter for the masked setup. Only invalid names may leave this process.
import { readFileSync } from 'node:fs';
import { loadSreConfig } from '../apps/rti-aiops/packages/functions/src/sre-config.ts';

const values = JSON.parse(readFileSync(0, 'utf8'));
const result = loadSreConfig((name) => values[name]);
// Unselected settings stay in Rayfin; the deployed function checks the complete set.
process.stdout.write(JSON.stringify(result.ok ? [] : result.invalid));
