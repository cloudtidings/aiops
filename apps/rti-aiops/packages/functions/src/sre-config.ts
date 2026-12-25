/** Secrets that must be set before an investigation can start. Values are never returned or logged. */
export const REQUIRED_SECRETS = [
  'SRE_TENANT_ID',
  'SRE_CALLER_CLIENT_ID',
  'SRE_CALLER_CLIENT_SECRET',
  'SRE_TRIGGER_URL',
  'SRE_TRIGGER_REVIEW_VERIFIED',
  'SRE_OPERATORS',
  'SRE_LEDGER_CLIENT_ID',
  'SRE_LEDGER_CLIENT_SECRET',
  'AIOPS_KQL_QUERY_URI',
  'AIOPS_KQL_DATABASE',
] as const;

export const OPTIONAL_SECRETS = [
  'SRE_TRIGGER_NAME',
  'SRE_TRIGGER_TOKEN_SCOPE',
  'SRE_THREAD_LINK_TEMPLATE',
  'SRE_MAX_INVESTIGATIONS_PER_HOUR',
  'AIOPS_DATA_AGENT_NAME',
  'AIOPS_OPS_AGENT_NAME',
  'AIOPS_MIRROR_REFRESH_OPERATORS',
] as const;

export type SecretName = (typeof REQUIRED_SECRETS)[number] | (typeof OPTIONAL_SECRETS)[number];
/** Returns a trimmed, non-empty value, or undefined when the secret is not set. */
export type SecretSource = (name: SecretName) => string | undefined;

const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const AGENT_HOST = /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.(?:azuresre\.ai|sre\.azure\.com)$/i;
const KUSTO_HOST = /^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.kusto\.fabric\.microsoft\.com$/i;
const DATABASE = /^[A-Za-z0-9][A-Za-z0-9 _.-]{0,127}$/;
export const ITEM_NAME = /^[A-Za-z0-9][A-Za-z0-9 _.-]{0,127}$/;
const TRIGGER_PATH = /^\/api\/v1\/httptriggers\/trigger\/([A-Za-z0-9][A-Za-z0-9_-]{0,127})$/;
const EMAIL = /^[^\s@,;]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\.[A-Za-z]{2,}$/;
const DOMAIN = /^@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\.[A-Za-z]{2,}$/;

/**
 * The trigger documentation asks for an Azure Resource Manager token but its
 * troubleshooting section names the SRE Agent application as the audience. Only
 * these two scopes are accepted so the caller credential cannot mint a token for
 * an arbitrary resource.
 */
export const TRIGGER_SCOPES = ['https://management.azure.com/.default', '59f0a04a-b322-4310-adc9-39ac41e9631e/.default'] as const;
export const DATA_PLANE_SCOPE = 'https://azuresre.dev/.default';
export const KUSTO_SCOPE = 'https://kusto.kusto.windows.net/.default';
export const DEFAULT_MAX_PER_HOUR = 20;

export interface OperatorRules {
  emails: ReadonlySet<string>;
  domains: ReadonlySet<string>;
}

export interface SreConfig {
  tenantId: string;
  caller: { clientId: string; clientSecret: string; triggerScope: string };
  ledger: { clientId: string; clientSecret: string };
  trigger: { url: string; id: string; origin: string; host: string };
  /** Ledger label only; the attested URL selects the trigger. */
  triggerName: string;
  kusto: { uri: string; database: string };
  operators: OperatorRules;
  threadLinkTemplate: string | null;
  maxPerHour: number;
  dataAgentName: string;
  operationsAgentName: string;
}

export type ConfigResult =
  | { ok: true; config: SreConfig }
  | { ok: false; missing: string[]; invalid: string[] };

export function validateKustoUri(uri: string): string {
  const url = new URL(uri);
  if (url.protocol !== 'https:' || !KUSTO_HOST.test(url.hostname) || url.username || url.password || url.search || url.hash || url.port || !/^\/?$/.test(url.pathname)) {
    throw new Error('Expected an HTTPS Fabric Eventhouse query URI.');
  }
  return url.origin;
}

/**
 * ARM cannot show a data-plane trigger's run mode, so a person verifies in the SRE Agent portal that this
 * specific trigger is in Review mode and records it as `review-verified:<agent host>:<trigger id>`, using the
 * lowercase host and exact id of the validated trigger URL. A different host or id, or a legacy id-only value,
 * never matches, so nothing is posted. The record cannot detect a change made in place in the portal (for
 * example the same trigger switched to autonomous), so any change to the trigger requires verifying it again.
 */
export function reviewAttestation(trigger: Pick<SreConfig['trigger'], 'host' | 'id'>): string {
  return `review-verified:${trigger.host}:${trigger.id}`;
}

export function parseTriggerUrl(value: string): SreConfig['trigger'] {
  const url = new URL(value);
  const match = TRIGGER_PATH.exec(url.pathname);
  if (url.protocol !== 'https:' || !AGENT_HOST.test(url.hostname) || url.username || url.password || url.search || url.hash || (url.port && url.port !== '443') || !match) {
    throw new Error('Expected the HTTPS HTTP-trigger URL on an SRE Agent host.');
  }
  return { url: `${url.origin}${url.pathname}`, id: match[1], origin: url.origin, host: url.hostname.toLowerCase() };
}

export function parseOperators(value: string): OperatorRules {
  const entries = value.split(/[\s,;]+/).filter(Boolean).map((entry) => entry.toLowerCase());
  if (!entries.length || entries.length > 200) throw new Error('Provide between 1 and 200 operator entries.');
  const emails = new Set<string>();
  const domains = new Set<string>();
  for (const entry of entries) {
    if (DOMAIN.test(entry)) domains.add(entry);
    else if (EMAIL.test(entry)) emails.add(entry);
    else throw new Error('Operator entries must be email addresses or @domain suffixes.');
  }
  return { emails, domains };
}

export function isOperator(rules: OperatorRules, email: string | undefined): boolean {
  if (typeof email !== 'string' || email.length > 320) return false;
  const value = email.trim().toLowerCase();
  if (!EMAIL.test(value)) return false;
  return rules.emails.has(value) || rules.domains.has(value.slice(value.lastIndexOf('@')));
}

function parseThreadLinkTemplate(value: string): string {
  const url = new URL(value.replace('{threadId}', 'thread-sample'));
  const hostOk = url.hostname === 'sre.azure.com' || AGENT_HOST.test(url.hostname);
  if (url.protocol !== 'https:' || !hostOk || url.username || url.password || url.port || value.split('{threadId}').length !== 2) {
    throw new Error('Expected an https SRE Agent URL containing {threadId} once.');
  }
  return value;
}

/** Builds a portal link from the validated template and an already validated thread ID. */
export function threadUrl(template: string | null, threadId: string): string | null {
  return template ? template.replace('{threadId}', encodeURIComponent(threadId)) : null;
}

function secret(value: string): string {
  if (value.length < 8 || value.length > 1024 || /[\r\n\0]/.test(value)) throw new Error('Invalid secret value.');
  return value;
}

/** Validates every deployment input. Reports secret names only, never values. */
export function loadSreConfig(read: SecretSource): ConfigResult {
  const missing: string[] = [];
  const invalid: string[] = [];
  const value = <T>(name: SecretName, parse: (raw: string) => T): T | undefined => {
    const raw = read(name);
    if (raw === undefined) {
      if ((REQUIRED_SECRETS as readonly string[]).includes(name)) missing.push(name);
      return undefined;
    }
    try {
      return parse(raw);
    } catch {
      invalid.push(name);
      return undefined;
    }
  };
  const guid = (raw: string) => {
    if (!GUID.test(raw)) throw new Error('Expected a GUID.');
    return raw.toLowerCase();
  };
  const tenantId = value('SRE_TENANT_ID', guid);
  const callerId = value('SRE_CALLER_CLIENT_ID', guid);
  const callerSecret = value('SRE_CALLER_CLIENT_SECRET', secret);
  const trigger = value('SRE_TRIGGER_URL', parseTriggerUrl);
  const attested = value('SRE_TRIGGER_REVIEW_VERIFIED', (raw) => raw);
  const reviewVerified = !!trigger && attested === reviewAttestation(trigger);
  if (trigger && attested !== undefined && !reviewVerified) invalid.push('SRE_TRIGGER_REVIEW_VERIFIED');
  const operators = value('SRE_OPERATORS', parseOperators);
  const ledgerId = value('SRE_LEDGER_CLIENT_ID', guid);
  const ledgerSecret = value('SRE_LEDGER_CLIENT_SECRET', secret);
  const uri = value('AIOPS_KQL_QUERY_URI', validateKustoUri);
  const database = value('AIOPS_KQL_DATABASE', (raw) => {
    if (!DATABASE.test(raw)) throw new Error('Invalid database.');
    return raw;
  });
  const triggerScope = value('SRE_TRIGGER_TOKEN_SCOPE', (raw) => {
    if (!(TRIGGER_SCOPES as readonly string[]).includes(raw)) throw new Error('Unsupported scope.');
    return raw;
  }) ?? TRIGGER_SCOPES[0];
  const threadLinkTemplate = value('SRE_THREAD_LINK_TEMPLATE', parseThreadLinkTemplate) ?? null;
  const maxPerHour = value('SRE_MAX_INVESTIGATIONS_PER_HOUR', (raw) => {
    const parsed = Number(raw);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 200) throw new Error('Out of range.');
    return parsed;
  }) ?? DEFAULT_MAX_PER_HOUR;
  const itemName = (raw: string) => {
    if (!ITEM_NAME.test(raw)) throw new Error('Invalid item name.');
    return raw;
  };
  const triggerName = value('SRE_TRIGGER_NAME', itemName) ?? 'aiops-http-trigger';
  const dataAgentName = value('AIOPS_DATA_AGENT_NAME', itemName) ?? 'aiops-dataagent';
  const operationsAgentName = value('AIOPS_OPS_AGENT_NAME', itemName) ?? 'aiops-opsagent';

  if (missing.length || invalid.length || !reviewVerified || !tenantId || !callerId || !callerSecret || !trigger || !operators || !ledgerId || !ledgerSecret || !uri || !database) {
    return { ok: false, missing, invalid };
  }
  return {
    ok: true,
    config: {
      tenantId,
      caller: { clientId: callerId, clientSecret: callerSecret, triggerScope },
      ledger: { clientId: ledgerId, clientSecret: ledgerSecret },
      trigger, triggerName, operators, kusto: { uri, database },
      threadLinkTemplate, maxPerHour, dataAgentName, operationsAgentName,
    },
  };
}
