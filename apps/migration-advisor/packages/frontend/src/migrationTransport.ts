import { RayfinClient } from '@microsoft/rayfin-client';
import { ensureSignedInWithFabric, initEmbeddedAuth } from '@microsoft/rayfin-auth-provider-fabric';
import type { MigrationRequest, MigrationResponse } from '../../../shared/migration';
import type { AppFunctionsSchema } from '../../functions/src/types';
import { decodeMigrationResponse } from './migrationResponse';

const env = import.meta.env;
export const migrationConfigured = Boolean(env.VITE_RAYFIN_API_URL && env.VITE_RAYFIN_PUBLISHABLE_KEY && env.VITE_FABRIC_WORKSPACE_ID && env.VITE_FABRIC_ITEM_ID);
const client = migrationConfigured ? new RayfinClient<Record<string, never>, AppFunctionsSchema>({
  baseUrl: env.VITE_RAYFIN_API_URL, publishableKey: env.VITE_RAYFIN_PUBLISHABLE_KEY, authStorage: false,
}) : null;
const options = {
  workspaceId: env.VITE_FABRIC_WORKSPACE_ID, projectId: env.VITE_FABRIC_ITEM_ID,
  fabricPortalUrl: env.VITE_FABRIC_PORTAL_URL || 'https://app.fabric.microsoft.com', returnOrigin: window.location.origin,
};
export const migrationTransport = {
  async initialize() {
    if (client) await initEmbeddedAuth(client.auth, options);
  },
  async connect() {
    if (!client) throw new Error('Migration connection is not configured.');
    // Called directly from Connect to preserve the browser's popup user gesture.
    const session = await ensureSignedInWithFabric(client.auth, options);
    if (!session.isAuthenticated) throw new Error('Sign-in was not completed.');
  },
  async invoke(request: MigrationRequest): Promise<MigrationResponse> {
    if (!client?.auth.getSession()?.isAuthenticated) throw new Error('Connect Fabric first.');
    const output = await client.functions.migrateDatadog.invoke({ request: JSON.stringify(request) }, { timeoutMs: 240_000 });
    return decodeMigrationResponse(output);
  },
};
