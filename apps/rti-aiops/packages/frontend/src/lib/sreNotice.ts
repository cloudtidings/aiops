import type { InvestigationRecord, LedgerStatus, SreResponse } from '../../../functions/src/sre-contract.ts';

export type Tone = 'success' | 'info' | 'warning' | 'danger' | 'neutral';

export interface Notice {
  tone: Tone;
  text: string;
  threadUrl?: string | null;
  record?: InvestigationRecord | null;
  /** The operator must confirm this earlier attempt before another request can be sent. */
  confirm?: InvestigationRecord | null;
}

/** Wording is deliberate: Accepted means the agent took the request, never that the analysis finished. */
export const STATUS_LABEL: Record<LedgerStatus, { label: string; tone: Tone; hint: string }> = {
  Requested: { label: 'Request pending', tone: 'warning', hint: 'The request was recorded but its outcome was not. It may be in flight or interrupted.' },
  Accepted: { label: 'Accepted, not complete', tone: 'info', hint: 'The SRE Agent accepted the request and created a thread. Refresh to follow it; accepted does not mean finished.' },
  Running: { label: 'Running', tone: 'info', hint: 'The thread is still working or waiting for a person to review it.' },
  Completed: { label: 'Completed', tone: 'success', hint: 'The thread reports completion. Read its findings in the SRE Agent portal.' },
  Failed: { label: 'Agent run failed', tone: 'danger', hint: 'The thread ended without completing. Open it in the SRE Agent portal.' },
  Rejected: { label: 'Not started', tone: 'neutral', hint: 'The SRE Agent refused the request. No thread was created.' },
  Ambiguous: { label: 'Outcome unknown', tone: 'warning', hint: 'The request may have created a thread. Check the SRE Agent portal before sending another one.' },
  Unrecognized: { label: 'State not recognized', tone: 'warning', hint: 'A thread exists but its state could not be understood. The agent API may have changed.' },
};

const DETAIL: Record<string, string> = {
  trigger_accepted: 'Trigger accepted',
  trigger_refused: 'The trigger refused the request',
  caller_token: 'The caller credential could not get a token, so nothing was sent',
  redirect: 'The trigger URL redirected, so nothing was followed',
  timeout: 'The trigger did not answer in time',
  network: 'The trigger could not be reached',
  malformed_response: 'The trigger answered in an unexpected format',
  operator_linked: 'Thread linked by an operator',
  thread_running: 'Thread is running',
  thread_completed: 'Thread completed',
  thread_failed: 'Thread failed',
  thread_state_unrecognized: 'Thread state not recognized',
};

export function detailText(code: string | null): string | null {
  if (!code) return null;
  const http = /^http_(\d{3})$/.exec(code);
  if (http) return `The SRE Agent answered HTTP ${http[1]}`;
  return DETAIL[code] ?? 'Unrecognized detail code';
}

/** Turns a function response into one calm, accurate message. */
export function describeResponse(response: SreResponse): Notice {
  if (!response.ok) {
    return {
      tone: response.code === 'confirm_required' || response.code === 'in_progress' ? 'warning' : 'danger',
      text: response.message,
      record: response.record ?? null,
      confirm: response.code === 'confirm_required' ? response.record ?? null : null,
    };
  }
  switch (response.operation) {
    case 'dataAgentLink':
      return { tone: 'neutral', text: `Data Agent link: ${response.link.state}.` };
    case 'status':
      return { tone: 'neutral', text: 'Status refreshed.' };
    case 'investigate': {
      const tone: Tone = response.outcome === 'started' ? 'success' : response.outcome === 'existing' ? 'info' : response.outcome === 'rejected' ? 'danger' : 'warning';
      return { tone, text: response.message, threadUrl: response.threadUrl, record: response.record };
    }
    case 'refresh': {
      const { observed } = response;
      const text = observed.state === 'unavailable' ? `The thread could not be read (${observed.reason.replace('_', ' ')}). The recorded state is unchanged.`
        : observed.state === 'unrecognized' ? `The thread responded with fields this app does not understand (${observed.fields.join(', ') || 'none'}). Its state is shown as not recognized.`
          : observed.state === 'none' ? 'This investigation has no thread yet.'
            : `The thread is ${observed.state}.`;
      return {
        tone: observed.state === 'completed' ? 'success' : observed.state === 'failed' ? 'danger' : observed.state === 'running' ? 'info' : 'warning',
        text: response.persisted ? text : `${text} The new state could not be saved to the ledger.`,
        threadUrl: response.threadUrl, record: response.record,
      };
    }
    case 'record':
      return { tone: response.persisted ? 'success' : 'warning', text: response.persisted ? 'Thread linked to this investigation.' : 'The thread exists, but linking it in the ledger failed. Try again.', threadUrl: response.threadUrl, record: response.record };
  }
}

/** The newer of two views of the same investigation. */
export function newest(a: InvestigationRecord | null | undefined, b: InvestigationRecord | null | undefined): InvestigationRecord | null {
  if (!a || !b) return a ?? b ?? null;
  return Date.parse(b.updatedAt) > Date.parse(a.updatedAt) ? b : a;
}
