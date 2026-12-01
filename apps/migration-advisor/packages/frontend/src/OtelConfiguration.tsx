import { generateOtel, signals, validateOtel } from './otel';
import type { OtelSettings } from './otel';
export { OtelConfiguration } from './OtelFlow';

export function OtelPrintReport({ settings }: { settings: OtelSettings | null }) {
  const generated = settings && Object.keys(validateOtel(settings)).length === 0 ? generateOtel(settings) : null;
  if (!settings || !generated) return <><h2>OTel configuration</h2><p>No submitted valid configuration. Review inputs and generate a configuration first.</p></>;
  return <>
    <h2>OTel configuration suggestions</h2>
    <p>Existing source: {settings.source === 'datadog-agent' ? `Datadog Agent · ${settings.agentRoute === 'otlp' ? 'Selected app instrumentation OTLP pilot; existing native Agent data is not mirrored.' : 'Native delivery unchanged; checklist only, no YAML.'}` : settings.mode === 'dual' ? 'OpenTelemetry Collector · Add Fabric; keep existing exporters. Additive fragment, not a complete file.' : 'OpenTelemetry Collector · New local OTLP baseline.'} Authentication: {settings.auth}. Signals: {signals.filter(signal => settings[signal]).join(', ')}. Local planning only; nothing applied.</p>
    <p>Fabric workspace: {settings.workspaceName || 'Not specified'} · Database: {settings.database} · Query URI: {settings.queryUri}</p>
    {([['yaml', 'Collector YAML'], ['environment', 'Environment references'], ['verification', 'KQL verification'], ['requirements', 'Agent coexistence requirements']] as const).filter(([key]) => generated[key]).map(([key, label]) => <section key={key}><h3>{label}</h3><pre><code>{generated[key]}</code></pre></section>)}
    <p>{settings.source === 'collector' && settings.mode === 'dual' ? 'Merge only the exporter mapping and named pipeline exporter lists. ' : ''}Preserve original settings for rollback. Pin the exporter and review schemas, identity, permissions and capacity. Credentials are environment references only. Synthetic-only sample ingress is not for customer data. Fan-out is not atomic or exactly-once; redact before branching and monitor queues/retries.</p>
  </>;
}
