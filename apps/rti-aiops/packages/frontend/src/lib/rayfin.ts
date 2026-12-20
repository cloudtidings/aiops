import { RayfinClient } from '@microsoft/rayfin-client';
import type { AppFunctionsSchema } from '../../../functions/src/types';

const env = import.meta.env;

/** One Rayfin client for every function, so one Fabric sign-in covers alerts and the SRE Agent. */
export const rayfinConfigured = Boolean(env.VITE_RAYFIN_API_URL && env.VITE_RAYFIN_PUBLISHABLE_KEY && env.VITE_FABRIC_WORKSPACE_ID && env.VITE_FABRIC_ITEM_ID);

export const rayfinClient = rayfinConfigured ? new RayfinClient<Record<string, never>, AppFunctionsSchema>({
  baseUrl: env.VITE_RAYFIN_API_URL,
  publishableKey: env.VITE_RAYFIN_PUBLISHABLE_KEY,
  authStorage: false,
}) : null;

export const rayfinOptions = {
  workspaceId: env.VITE_FABRIC_WORKSPACE_ID,
  projectId: env.VITE_FABRIC_ITEM_ID,
  fabricPortalUrl: env.VITE_FABRIC_PORTAL_URL || 'https://app.fabric.microsoft.com',
  returnOrigin: window.location.origin,
};
