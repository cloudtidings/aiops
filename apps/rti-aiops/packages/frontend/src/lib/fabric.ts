import {
  activatorSourceKql, CAPABILITIES, dateTime, type Capability, type Channel, type Monitor,
} from '@oncall';

const capabilities = new Map(CAPABILITIES.map((item) => [item.id, item]));
export const capability = (id: string): Capability | undefined => capabilities.get(id);

export const CHANNEL_FABRIC: Record<Channel, string> = {
  push: 'Teams notification',
  chat: 'Teams chat',
  email: 'Outlook email',
  sms: 'SMS via ACS',
  voice: 'Voice call via ACS',
};

export const SIGNAL_LABEL: Record<Monitor['signal'], string> = {
  error_rate: 'Error rate',
  p95_latency: 'p95 latency',
  request_rate: 'Request rate',
  no_data: 'Heartbeat',
};

export function ruleKql(monitor: Monitor): string {
  return activatorSourceKql(monitor).replace(/; /g, ';\n').replace(/ \| /g, '\n| ');
}

export function downloadFile(name: string, content: string, type: string): void {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = name;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function downloadCsv(name: string, rows: string[][]) {
  const cell = (value: string) => {
    const safe = /^\s*[=+\-@]/.test(value) ? `'${value}` : value;
    return /[",\r\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
  };
  downloadFile(name, rows.map((row) => row.map(cell).join(',')).join('\r\n'), 'text/csv');
}

export const utc = (ms: number) => `${dateTime(ms)} UTC`;
