import type { ObservedThread } from './sre-contract.js';
import { validateThreadId } from './sre-validate.js';

export type Fetcher = typeof fetch;

const LOGIN = 'https://login.microsoftonline.com';
const TOKEN_EARLY_MS = 5 * 60_000;

export class AuthError extends Error {
  constructor(readonly code: 'token_unavailable') {
    super('Could not acquire an access token for the configured credential.');
    this.name = 'AuthError';
  }
}

/**
 * Client-credentials tokens for one Entra application. Tokens stay in memory,
 * are cached per scope, and are never logged or returned to callers.
 */
export class TokenProvider {
  private readonly cache = new Map<string, { token: string; expiresAt: number }>();

  constructor(
    private readonly tenantId: string,
    private readonly clientId: string,
    private readonly clientSecret: string,
    private readonly fetcher: Fetcher = fetch,
    private readonly now: () => number = Date.now,
  ) {}

  async token(scope: string): Promise<string> {
    const cached = this.cache.get(scope);
    if (cached && cached.expiresAt - TOKEN_EARLY_MS > this.now()) return cached.token;
    let response: Response;
    try {
      response = await this.fetcher(`${LOGIN}/${this.tenantId}/oauth2/v2.0/token`, {
        method: 'POST', redirect: 'error',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded', Accept: 'application/json' },
        body: new URLSearchParams({ client_id: this.clientId, client_secret: this.clientSecret, scope, grant_type: 'client_credentials' }).toString(),
        signal: AbortSignal.timeout(15_000),
      });
    } catch {
      throw new AuthError('token_unavailable');
    }
    const body = response.ok ? await response.json().catch(() => null) as { access_token?: unknown; expires_in?: unknown } | null : null;
    if (!body || typeof body.access_token !== 'string' || body.access_token.length < 20) throw new AuthError('token_unavailable');
    const lifetime = typeof body.expires_in === 'number' && body.expires_in > 0 ? body.expires_in : 600;
    this.cache.set(scope, { token: body.access_token, expiresAt: this.now() + lifetime * 1000 });
    return body.access_token;
  }
}

/**
 * Outcome of the single trigger POST.
 * - `accepted`: 202, `success: true` and a thread ID.
 * - `rejected`: the agent definitively refused, so no thread exists and a later
 *   explicit attempt is safe.
 * - `ambiguous`: a thread may exist. The caller must never retry on its own.
 * - `not_sent`: the token could not be acquired, so nothing left this process.
 */
export type TriggerOutcome =
  | { kind: 'accepted'; threadId: string }
  | { kind: 'rejected'; code: string }
  | { kind: 'ambiguous'; code: string }
  | { kind: 'not_sent'; code: string };

const DEFINITIVE = new Set([400, 401, 403, 404, 405, 415, 422, 429]);

export async function postTrigger(url: string, token: () => Promise<string>, body: unknown, fetcher: Fetcher = fetch): Promise<TriggerOutcome> {
  let bearer: string;
  try {
    bearer = await token();
  } catch {
    return { kind: 'not_sent', code: 'caller_token' };
  }
  let response: Response;
  try {
    response = await fetcher(url, {
      method: 'POST', redirect: 'manual',
      headers: { Authorization: `Bearer ${bearer}`, 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(20_000),
    });
  } catch (error) {
    const name = (error as { name?: string } | null)?.name;
    return { kind: 'ambiguous', code: name === 'TimeoutError' || name === 'AbortError' ? 'timeout' : 'network' };
  }
  if (response.status >= 300 && response.status < 400) return { kind: 'rejected', code: 'redirect' };
  if (DEFINITIVE.has(response.status)) return { kind: 'rejected', code: `http_${response.status}` };
  if (response.status !== 202) return { kind: 'ambiguous', code: `http_${response.status}` };
  const parsed = await response.json().catch(() => null) as { success?: unknown; threadId?: unknown } | null;
  if (!parsed || typeof parsed !== 'object') return { kind: 'ambiguous', code: 'malformed_response' };
  if (parsed.success === false) return { kind: 'rejected', code: 'trigger_refused' };
  if (parsed.success === true && validateThreadId(parsed.threadId)) return { kind: 'accepted', threadId: parsed.threadId };
  return { kind: 'ambiguous', code: 'malformed_response' };
}

const RUNNING = new Set(['running', 'inprogress', 'active', 'pending', 'queued', 'started', 'processing', 'executing', 'waiting', 'awaitingapproval', 'pendingapproval', 'created']);
const COMPLETED = new Set(['completed', 'complete', 'succeeded', 'success', 'done', 'finished', 'resolved']);
const FAILED = new Set(['failed', 'failure', 'error', 'errored', 'faulted', 'canceled', 'cancelled', 'aborted', 'timedout']);
const STATE_FIELDS = ['status', 'state', 'executionStatus', 'executionState', 'threadStatus', 'runStatus'] as const;
const SAFE_KEY = /^[A-Za-z][A-Za-z0-9_]{0,39}$/;

function classify(value: unknown): 'running' | 'completed' | 'failed' | null {
  if (typeof value !== 'string') return null;
  const key = value.toLowerCase().replace(/[^a-z]/g, '');
  if (COMPLETED.has(key)) return 'completed';
  if (FAILED.has(key)) return 'failed';
  if (RUNNING.has(key)) return 'running';
  return null;
}

/**
 * The thread response schema is not published, so only an explicit, recognised
 * state is trusted. Anything else is reported as `unrecognized` together with
 * its top-level field names, which makes API drift visible without echoing data.
 */
export function observeThread(body: unknown): ObservedThread {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return { state: 'unavailable', reason: 'invalid_response' };
  const record = body as Record<string, unknown>;
  const seen = new Set<'running' | 'completed' | 'failed'>();
  for (const field of STATE_FIELDS) {
    const state = classify(record[field]);
    if (state) seen.add(state);
  }
  if (record.isCompleted === true || record.completed === true) seen.add('completed');
  if (record.isFailed === true || record.failed === true) seen.add('failed');
  if (seen.size === 1) return { state: [...seen][0] };
  return { state: 'unrecognized', fields: Object.keys(record).filter((key) => SAFE_KEY.test(key)).sort().slice(0, 20) };
}

/** Reads one thread from the agent data plane with the separate `azuresre.dev` token. */
export async function getThread(origin: string, threadId: string, token: () => Promise<string>, fetcher: Fetcher = fetch): Promise<ObservedThread> {
  if (!validateThreadId(threadId)) return { state: 'unavailable', reason: 'invalid_response' };
  let bearer: string;
  try {
    bearer = await token();
  } catch {
    return { state: 'unavailable', reason: 'unauthorized' };
  }
  let response: Response;
  try {
    response = await fetcher(`${origin}/api/v1/threads/${encodeURIComponent(threadId)}`, {
      method: 'GET', redirect: 'error',
      headers: { Authorization: `Bearer ${bearer}`, Accept: 'application/json' },
      signal: AbortSignal.timeout(15_000),
    });
  } catch (error) {
    const name = (error as { name?: string } | null)?.name;
    return { state: 'unavailable', reason: name === 'TimeoutError' || name === 'AbortError' ? 'timeout' : 'http_error' };
  }
  if (response.status === 404) return { state: 'unavailable', reason: 'not_found' };
  if (response.status === 401 || response.status === 403) return { state: 'unavailable', reason: 'unauthorized' };
  if (!response.ok) return { state: 'unavailable', reason: 'http_error' };
  return observeThread(await response.json().catch(() => null));
}
