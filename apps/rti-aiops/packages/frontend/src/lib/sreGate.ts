import type { SreStatus } from '../../../functions/src/sre-contract.ts';

export type Gate =
  | { kind: 'unavailable' | 'signin' | 'loading' | 'ready' }
  | { kind: 'error' | 'unconfigured' | 'forbidden' | 'ledger'; message: string; missing?: string[] };

/** What stands between this operator and a new investigation, in the order a person can fix it. */
export function gateOf({ configured, connected, status, error }: { configured: boolean; connected: boolean; status: SreStatus | null; error: string | null }): Gate {
  if (!configured) return { kind: 'unavailable' };
  if (!connected) return { kind: 'signin' };
  if (!status) return error ? { kind: 'error', message: error } : { kind: 'loading' };
  if (!status.configured) return { kind: 'unconfigured', message: 'The SRE Agent integration is not configured for this app.', missing: status.missing };
  if (!status.operatorAllowed) return { kind: 'forbidden', message: 'Your account is not on the list of operators who may start SRE Agent investigations.' };
  if (status.ledger !== 'ready') {
    const text = { missing: 'The SreAgentInvestigations table does not exist yet. Apply fabric/sre-agent.kql.', schema_mismatch: 'The SreAgentInvestigations table does not match the expected schema. Apply the reviewed fabric/sre-agent.kql.', unavailable: 'The investigation ledger could not be reached by the function.', unconfigured: 'The investigation ledger is not configured.', ready: '' }[status.ledger];
    return { kind: 'ledger', message: text };
  }
  return { kind: 'ready' };
}
