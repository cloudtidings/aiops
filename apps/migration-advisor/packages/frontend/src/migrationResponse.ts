import type { MigrationResponse } from '../../../shared/migration.ts';

/** FunctionClient may already decode the JSON string declared by the UDF schema. */
export function decodeMigrationResponse(output: unknown): MigrationResponse {
  let result: unknown = output;
  if (typeof output === 'string') {
    try { result = JSON.parse(output); }
    catch { throw new Error('Invalid migration response.'); }
  }
  if (!result || typeof result !== 'object' || Array.isArray(result)) throw new Error('Invalid migration response.');
  return result as MigrationResponse;
}
