import { appCoordinates } from './alerts.js';
import type { SecretName } from './sre-config.js';
import { SreAgentService, type SreEnv } from './sre-service.js';

/** The part of the Rayfin invocation context this feature touches. */
export interface SreInvocation {
  readonly baseUrl: string;
  readonly user: { readonly id: string };
  readonly Tokens: { readonly Fabric: string };
  readonly Secrets: object;
  getClaims(): { sub?: unknown; role?: unknown; email?: unknown };
}

/** `ctx.Secrets` throws for a secret that was never set, so an unset secret is `undefined`. */
export function readSecret(secrets: object, name: string): string | undefined {
  try {
    const value = (secrets as Record<string, unknown>)[name];
    return typeof value === 'string' && value.trim() ? value.trim() : undefined;
  } catch {
    return undefined;
  }
}

export function envFromInvocation(ctx: SreInvocation, overrides: Partial<SreEnv> = {}): SreEnv {
  let email: string | undefined;
  try {
    const claim = ctx.getClaims().email;
    email = typeof claim === 'string' ? claim : undefined;
  } catch {
    email = undefined;
  }
  let workspaceId = '';
  let appId = '';
  try {
    ({ workspaceId, appId } = appCoordinates(ctx.baseUrl));
  } catch {
    workspaceId = '';
  }
  return {
    readSecret: (name: SecretName) => readSecret(ctx.Secrets, name),
    userId: String(ctx.user.id),
    email,
    workspaceId,
    appId,
    fabricToken: () => ctx.Tokens.Fabric,
    ...overrides,
  };
}

export async function runSreAgent(ctx: SreInvocation, request: unknown, overrides: Partial<SreEnv> = {}): Promise<string> {
  return JSON.stringify(await new SreAgentService(envFromInvocation(ctx, overrides)).handle(request));
}
