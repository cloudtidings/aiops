import { LEDGER_COLUMNS, effectiveRecords, parseLedgerRecord, type InvestigationRecord } from '../../../functions/src/sre-contract.ts';

export const LEDGER_TABLE = 'SreAgentInvestigations';

/** Filter by one page, or omit for the newest investigations. All values are numbers, so nothing is concatenated from text. */
export function ledgerQuery(filter?: { pageId: number; triggeredAt: number }): string {
  const scope = filter
    ? (() => {
      if (!Number.isSafeInteger(filter.pageId) || !Number.isSafeInteger(filter.triggeredAt)) throw new Error('Invalid ledger filter.');
      return `PageId == ${filter.pageId} and PageTriggeredAt == datetime(${new Date(filter.triggeredAt).toISOString()})`;
    })()
    : 'UpdatedAt > ago(30d)';
  return `${LEDGER_TABLE} | where ${scope} | summarize arg_max(UpdatedAt, *) by InvestigationId, Attempt | order by UpdatedAt desc | take 200 | project ${LEDGER_COLUMNS.map(([name]) => name).join(', ')}`;
}

export function parseLedgerRows(rows: Record<string, unknown>[]): InvestigationRecord[] | null {
  const records: InvestigationRecord[] = [];
  for (const row of rows) {
    const record = parseLedgerRecord(row);
    if (!record) return null;
    records.push(record);
  }
  return effectiveRecords(records);
}
