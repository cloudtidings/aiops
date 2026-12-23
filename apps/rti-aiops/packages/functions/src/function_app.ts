import { AudienceType, UserDataFunctions, type RayfinContext } from '@microsoft/fabric-user-data-functions';
import { AlertService, appCoordinates } from './alerts.js';
import { runMirror } from './mirror.js';
import { readSecret, runSreAgent } from './sre-function.js';
import type { AlertRequest } from '../../../../oncall/src/live.ts';

const udf = new UserDataFunctions();

udf.func('alertRules', async (ctx: RayfinContext<Record<string, never>, AudienceType.Fabric>, request: string): Promise<string> => {
  if (typeof request !== 'string' || request.length > 20_000) throw new Error('The alert request is too large.');
  const { workspaceId, appId } = appCoordinates(ctx.baseUrl);
  const databaseName = readSecret(ctx.Secrets, 'AIOPS_KQL_DATABASE');
  return JSON.stringify(await new AlertService(workspaceId, appId, ctx.Tokens.Fabric, fetch, undefined, databaseName).handle(JSON.parse(request) as AlertRequest));
}, []);

udf.func('catalogMirroring', async (ctx: RayfinContext<Record<string, never>, AudienceType.Fabric>, request: string): Promise<string> => {
  return JSON.stringify(await runMirror(ctx, request));
}, []);

// Review-only SRE Agent investigations. The caller must be a configured operator; see docs/sre-agent.md.
udf.func('sreAgent', async (ctx: RayfinContext<Record<string, never>, AudienceType.Fabric>, request: string): Promise<string> => runSreAgent(ctx, request), []);
