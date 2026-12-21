import { useMemo } from 'react';
import type { Monitor, Page } from '@oncall';
import type { InvestigationRecord, SreStatus } from '../../../functions/src/sre-contract.ts';
import { pageEvidence } from './evidence';
import { useData, useOnCall } from './oncall';
import { rayfinConfigured } from './rayfin';
import { useSreActions, useSreLedger, useSreStatus } from './sreAgent';
import { gateOf, type Gate } from './sreGate';
import { newest } from './sreNotice';
import { buildInvestigationContext, type ContextResult } from './sreContext';

export interface PageInvestigation {
  gate: Gate;
  status: SreStatus | null;
  context: ContextResult;
  record: InvestigationRecord | null;
  ledger: ReturnType<typeof useSreLedger>['view'];
  actions: ReturnType<typeof useSreActions>;
  /** A new request can be sent from here. */
  canStart: boolean;
  /** Why not, in a sentence an operator can act on. */
  blocked: string | null;
  needsConfirm: boolean;
  refreshStatus: () => Promise<void>;
  connected: boolean;
}

export function usePageInvestigation(page: Page): PageInvestigation {
  const data = useData();
  const { model, now, liveAlerts } = useOnCall();
  const monitor: Monitor | undefined = model.monitors.find((item) => item.id === page.monitorId);
  const traceKey = data.bundle ? pageEvidence(data.bundle, page).traces.map((trace) => trace.traceId).join(',') : '';
  const context = useMemo(
    () => buildInvestigationContext(page, monitor, traceKey ? traceKey.split(',') : [], Date.now()),
    // `now` advances the demo clock, which moves the window end for open pages.
    [page, monitor, traceKey, now],
  );
  const connected = rayfinConfigured && liveAlerts.connected;
  const sre = useSreStatus(connected);
  const ledger = useSreLedger(data, { pageId: page.id, triggeredAt: page.triggeredAt });
  const actions = useSreActions(ledger.refresh);
  const gate = gateOf({ configured: rayfinConfigured, connected, status: sre.status, error: sre.error });
  const record = newest(ledger.view.state === 'disabled' ? null : ledger.view.records.find((item) => item.pageId === page.id) ?? null, actions.notice?.record?.pageId === page.id ? actions.notice.record : null);
  const hasThread = Boolean(record?.threadId);
  const needsConfirm = record?.status === 'Requested' || record?.status === 'Ambiguous';
  const blocked = gate.kind !== 'ready' ? (gate.kind === 'signin' ? 'Sign in to Fabric to use the SRE Agent.' : gate.kind === 'loading' ? 'Checking the SRE Agent setup.' : 'message' in gate ? gate.message : 'The SRE Agent is not available in this deployment.')
    : !context.ok ? context.reason
      : ledger.view.state === 'schema' ? 'The investigation ledger has an unexpected schema.'
        : ledger.view.state === 'error' && !ledger.view.records.length ? 'The investigation ledger could not be read, so a duplicate cannot be ruled out.'
          : ledger.view.state === 'loading' && !ledger.view.records.length ? 'Reading the investigation ledger.'
            : hasThread ? 'An investigation already exists for this page.'
              : actions.busy ? 'A request is already in progress.' : null;
  return { gate, status: sre.status, context, record, ledger: ledger.view, actions, canStart: blocked === null, blocked, needsConfirm, refreshStatus: sre.refresh, connected };
}
