import { AudienceType, UserDataFunctions, type RayfinContext } from '@microsoft/fabric-user-data-functions';
import { appCoordinates, MigrationService } from './migration.ts';
import type { MigrationRequest } from '../../../shared/migration.ts';

const udf = new UserDataFunctions();

udf.func('migrateDatadog', async (ctx: RayfinContext<Record<string, never>, AudienceType.Fabric>, request: string): Promise<string> => {
  if (typeof request !== 'string' || request.length > 30_000) throw new Error('Migration requests must be under 30 KB.');
  let input: MigrationRequest;
  try { input = JSON.parse(request) as MigrationRequest; } catch { throw new Error('Invalid migration request JSON.'); }
  const { workspaceId, appId } = appCoordinates(ctx.baseUrl);
  return JSON.stringify(await new MigrationService(workspaceId, appId, ctx.Tokens.Fabric).handle(input));
}, []);
