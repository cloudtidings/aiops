import { GUID } from '../../../functions/src/fabric.ts';
import { OPTIONAL_SECRETS, REQUIRED_SECRETS } from '../../../functions/src/sre-config.ts';
import type { SreStatus } from '../../../functions/src/sre-contract.ts';

export type Gate =
  | { kind: 'unavailable' | 'signin' | 'loading' | 'ready' }
  | { kind: 'error' | 'unconfigured' | 'forbidden' | 'ledger'; message: string; missing?: string[] };

export interface ReadinessCheck {
  label: string;
  ok: boolean | null;
  detail?: string;
}

export function agentSetupCommand(missing: string[], tenantId: string, workspaceId: string, itemId: string) {
  // Only locally declared names and validated deployment IDs may enter a shell command.
  const names = new Set(missing);
  if (names.has('SRE_TRIGGER_URL')) names.add('SRE_TRIGGER_REVIEW_VERIFIED');
  const settings = [...REQUIRED_SECRETS, ...OPTIONAL_SECRETS].filter((key) => !key.startsWith('AIOPS_MIRROR_') && names.has(key));
  if (!settings.length || settings.length !== names.size || ![tenantId, workspaceId, itemId].every((id) => GUID.test(id))) return null;
  return `python scripts\\configure-aiops-agents.py --tenant-id ${tenantId} --workspace-id ${workspaceId} --item-id ${itemId} --settings ${settings.join(' ')} --apply`;
}

export function readinessChecks(status: SreStatus): ReadinessCheck[] {
  // The function returns false placeholders when it stops at configuration or operator access.
  const checked = status.configured && status.operatorAllowed;
  const check = (label: string, ok: boolean | null, detail: string, ran = checked): ReadinessCheck =>
    ran ? { label, ok, detail } : { label, ok: null, detail: 'Not checked.' };
  return [
    { label: 'Rayfin secrets', ok: status.configured, detail: status.configured ? 'Required settings validated.' : 'See missing or invalid settings above.' },
    check('Operator access', status.operatorAllowed, status.operatorAllowed ? 'Your account is on the operator list.' : 'Your account is not on the operator list.', status.configured),
    check('Caller credential', status.callerCredential, status.callerCredential ? 'Trigger token obtained.' : 'Could not obtain the trigger token.'),
    check('Thread API token', status.canRefresh, status.canRefresh ? 'Thread API token obtained.' : 'Could not obtain the thread API token.'),
    check('Investigation ledger', status.ledger === 'ready', status.ledger === 'ready' ? `Ready in ${status.database}.` : status.ledger.replace('_', ' ')),
    check('Agent host', status.agentHost !== null, status.agentHost ?? 'Unavailable.'),
    check('Thread deep links', status.threadLinkTemplate ? true : null, status.threadLinkTemplate ? 'Configured.' : 'Optional. Set SRE_THREAD_LINK_TEMPLATE to link threads.'),
    check('Hourly budget', true, `${status.maxPerHour} investigations`),
  ];
}

/** What stands between this operator and a new investigation, in the order a person can fix it. */
export function gateOf({ configured, connected, status, error }: { configured: boolean; connected: boolean; status: SreStatus | null; error: string | null }): Gate {
  if (!configured) return { kind: 'unavailable' };
  if (!connected) return { kind: 'signin' };
  if (!status) return error ? { kind: 'error', message: error } : { kind: 'loading' };
  if (!status.configured) {
    const review = status.missing.includes('SRE_TRIGGER_REVIEW_VERIFIED');
    const message = review
      ? 'Investigations stay off until a person verifies in the SRE Agent portal that this trigger on this agent host runs in Review mode and records it in SRE_TRIGGER_REVIEW_VERIFIED. A changed host or trigger needs a new verification.'
      : 'The SRE Agent integration is not configured for this app.';
    return { kind: 'unconfigured', message, missing: status.missing };
  }
  if (!status.operatorAllowed) return { kind: 'forbidden', message: 'Your account is not on the list of operators who may start SRE Agent investigations.' };
  if (status.ledger !== 'ready') {
    const text = { missing: 'The SreAgentInvestigations table does not exist yet. Apply fabric/sre-agent.kql.', schema_mismatch: 'The SreAgentInvestigations table does not match the expected schema. Apply the reviewed fabric/sre-agent.kql.', unavailable: 'The investigation ledger could not be reached by the function.', unconfigured: 'The investigation ledger is not configured.', ready: '' }[status.ledger];
    return { kind: 'ledger', message: text };
  }
  return { kind: 'ready' };
}
