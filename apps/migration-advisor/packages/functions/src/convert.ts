import { createHash } from 'node:crypto';
import { reflexDefinition } from '../../../../oncall/src/activator.ts';
import type { Monitor } from '../../../../oncall/src/types.ts';
import type { GaugeMapping, MigrationItem, MigrationOptions, SourceSelection } from '../../../shared/migration.ts';

export interface Target {
  workspaceId: string;
  databaseId: string;
  queryUri: string;
  name: string;
}
export type Source = SourceSelection & { definition: Record<string, any> };
export const CONVERTER = 'datadog-gauge-v1';
export const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export class MigrationError extends Error {}
export function requireThat(value: unknown, message: string): asserts value {
  if (!value) throw new MigrationError(message);
}
function canonical(value: any): any {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object') return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
  return value;
}
export const digest = (value: unknown) => createHash('sha256').update(JSON.stringify(canonical(value))).digest('hex');
function id(seed: string) {
  const hex = digest(seed);
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-4${hex.slice(13, 16)}-8${hex.slice(17, 20)}-${hex.slice(20, 32)}`;
}
const encode = (value: unknown) => Buffer.from(JSON.stringify(value)).toString('base64');
const literal = (value: string) => JSON.stringify(value);

export function validateOptions(value: MigrationOptions) {
  requireThat(value && GUID.test(value.databaseId), 'Choose a KQL database in this app workspace.');
  requireThat(Array.isArray(value.gaugeMappings) && value.gaugeMappings.length <= 50, 'Use at most 50 gauge mappings.');
  const names = new Set<string>();
  for (const mapping of value.gaugeMappings) {
    requireThat(mapping && /^[A-Za-z0-9_.-]{1,200}$/.test(mapping.sourceMetric) && /^[A-Za-z0-9_.-]{1,200}$/.test(mapping.targetMetric), 'Metric mappings require simple metric names, not queries.');
    requireThat(!names.has(mapping.sourceMetric), 'Each source metric can have only one mapping.');
    names.add(mapping.sourceMetric);
  }
  requireThat(typeof value.notificationEmail === 'string' && value.notificationEmail.length <= 254
    && (!value.notificationEmail || /^[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+$/.test(value.notificationEmail)), 'Use a valid notification email or leave it blank for dashboard-only migration.');
}

export function metricQuery(query: string, mappings: GaugeMapping[], timeFilter: string, timeSeries: boolean) {
  requireThat(typeof query === 'string' && query.length <= 2000, 'Metric queries must be under 2,000 characters.');
  const match = /^(avg|min|max):([A-Za-z0-9_.-]+)\{([^{}]*)\}(?: by \{(service)\})?$/.exec(query.trim());
  requireThat(match, 'Only single avg/min/max gauge queries with exact service/env/version tags and optional service grouping are supported. Rates, formulas, rollups and counters need manual conversion.');
  const [, aggregation, metric, scope, group] = match;
  const mapping = mappings.find(item => item.sourceMetric === metric);
  requireThat(mapping, `Map gauge metric "${metric}" to its verified OTELMetrics name before migration.`);
  const tags: string[] = [];
  if (scope !== '*') {
    requireThat(scope.length > 0, 'Use a global * scope or exact supported tag filters.');
    for (const part of scope.split(',')) {
      const filter = /^(service|env|version):([A-Za-z0-9_.:/-]+)$/.exec(part.trim());
      requireThat(filter, 'Tag filters must be exact service, env or version matches; wildcards and Boolean filters need manual conversion.');
      const key = { service: 'service.name', env: 'deployment.environment.name', version: 'service.version' }[filter[1]]!;
      tags.push(`| where tostring(ResourceAttributes[${literal(key)}]) == ${literal(filter[2])}`);
    }
  }
  const by = [timeSeries ? 'Timestamp=bin(Timestamp, 1m)' : '', group ? 'Service=tostring(ResourceAttributes["service.name"])' : ''].filter(Boolean);
  return [
    'OTELMetrics', `| where ${timeFilter}`, `| where MetricName == ${literal(mapping.targetMetric)} and MetricType =~ "Gauge"`,
    ...tags, `| summarize Value=${aggregation}(MetricValue)${by.length ? ` by ${by.join(', ')}` : ''}`,
    ...(timeSeries ? ['| order by Timestamp asc'] : []),
  ].join('\n');
}

function widgetQuery(definition: any) {
  requireThat(Array.isArray(definition.requests) && definition.requests.length === 1, 'Only widgets with one metric request are supported.');
  const request = definition.requests[0];
  if (typeof request.q === 'string') {
    requireThat(!request.formulas?.length && !request.queries?.length, 'Mixed query/formula requests need manual conversion.');
    return request.q;
  }
  requireThat(Array.isArray(request.queries) && request.queries.length === 1 && request.queries[0].data_source === 'metrics', 'Only a single metrics query is supported.');
  const source = request.queries[0];
  requireThat(!request.formulas?.length || request.formulas.length === 1 && request.formulas[0].formula === source.name, 'Arithmetic formulas need manual conversion.');
  return source.query;
}

function dashboard(source: Source, options: MigrationOptions, target: Target, name: string): MigrationItem {
  const item: MigrationItem = { kind: source.kind, id: source.id, name, status: 'unsupported', issues: [], queries: [] };
  const widgets = source.definition.widgets;
  requireThat(Array.isArray(widgets) && widgets.length <= 100, 'A dashboard must contain at most 100 widgets.');
  const page = id(`${source.id}:page`), data = id(`${source.id}:data`);
  const tiles: any[] = [], queries: any[] = [];
  if (source.definition.template_variables?.length) {
    item.issues.push('Dashboard template variables cannot be translated. The entire dashboard requires manual conversion so filters are not silently lost.');
    return item;
  }
  for (const [index, widget] of widgets.entries()) {
    try {
      const definition = widget?.definition;
      requireThat(definition && ['timeseries', 'query_value'].includes(definition.type), 'Only timeseries and query_value gauge widgets are supported.');
      const series = definition.type === 'timeseries';
      const text = metricQuery(widgetQuery(definition), options.gaugeMappings, 'Timestamp between (_startTime .. _endTime)', series);
      const queryId = id(`${source.id}:query:${index}`);
      const title = String(definition.title || `Widget ${index + 1}`).slice(0, 200);
      queries.push({ id: queryId, dataSource: { kind: 'inline', dataSourceId: data }, text, usedVariables: ['_startTime', '_endTime'] });
      tiles.push({
        id: id(`${source.id}:tile:${index}`), title, pageId: page,
        layout: { x: tiles.length % 2 * 6, y: Math.floor(tiles.length / 2) * 6, width: 6, height: 6 },
        visualType: series ? 'timechart' : 'card', queryRef: { kind: 'query', queryId },
        visualOptions: series
          ? { xColumn: 'Timestamp', yColumns: ['Value'], seriesColumns: text.includes('by Timestamp=bin(Timestamp, 1m), Service=') ? ['Service'] : [], hideLegend: false, crossFilterDisabled: true, drillthroughDisabled: true, crossFilter: [], drillthrough: [] }
          : { multiStat__valueColumn: 'Value', multiStat__textSize: 'large', colorRulesDisabled: true, colorRules: [] },
      });
      item.queries.push(text);
    } catch (error) {
      item.issues.push(`Widget ${index + 1}: ${error instanceof Error ? error.message : 'Manual conversion required.'}`);
    }
  }
  if (!tiles.length) return item;
  item.issues.push('Pilot conversion: layout, styling, units, scalar aggregation and sampling/rollup semantics must be checked against Datadog. Unsupported widgets are omitted.');
  item.status = 'partial';
  item.body = {
    displayName: `DD dashboard ${source.id} ${name}`.slice(0, 120), description: '', type: 'KQLDashboard',
    definition: { parts: [{ path: 'RealTimeDashboard.json', payloadType: 'InlineBase64', payload: encode({
      schema_version: 75, title: name, autoRefresh: { enabled: true, defaultInterval: '30s', minInterval: '30s' },
      tiles, queries, pages: [{ id: page, name: 'Migrated' }], baseQueries: [], embeddedApps: [],
      parameters: [{ kind: 'duration', id: id(`${source.id}:time`), displayName: 'Time range', description: '', beginVariableName: '_startTime', endVariableName: '_endTime', defaultValue: { kind: 'dynamic', count: 30, unit: 'minutes' }, showOnPages: { kind: 'all' } }],
      dataSources: [{ id: data, kind: 'kusto-trident', name: target.name, clusterUri: target.queryUri, databaseArtifactId: target.databaseId, database: target.databaseId, workspace: target.workspaceId }],
    }) }] },
  };
  return item;
}

function monitor(source: Source, options: MigrationOptions, target: Target, name: string): MigrationItem {
  const definition = source.definition;
  requireThat(definition.type === 'metric alert', 'Only simple gauge metric alerts are supported. Logs, composites, anomalies, SLO and other monitor types require manual conversion.');
  const match = /^(avg|min|max)\(last_(\d+)m\):(.+?)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)$/.exec(String(definition.query));
  requireThat(match && Number(match[2]) >= 1 && Number(match[2]) <= 60, 'Use a simple 1-60 minute gauge threshold, without arithmetic or grouping.');
  const [, aggregate, duration, expression, operator, threshold] = match;
  requireThat(Number.isFinite(Number(threshold)), 'Use a finite numeric monitor threshold.');
  requireThat(!expression.includes(' by ') && expression.startsWith(`${aggregate}:`), 'Monitor grouping and differing time/space aggregations require manual conversion.');
  const opts = definition.options || {};
  const advanced = ['notify_no_data', 'no_data_timeframe', 'on_missing_data', 'require_full_window', 'evaluation_delay', 'timeout_h', 'renotify_interval', 'renotify_occurrences', 'renotify_statuses', 'scheduling_options', 'new_group_delay', 'threshold_windows', 'group_retention_duration'];
  requireThat(!advanced.some(key => opts[key] && (!Array.isArray(opts[key]) || opts[key].length)), 'No-data, full-window, delay, renotification and scheduling options require manual conversion.');
  requireThat(!Object.entries(opts.thresholds || {}).some(([key, value]) => key !== 'critical' && value !== null && value !== undefined), 'Warning and recovery thresholds require manual conversion.');
  requireThat(opts.thresholds?.critical === undefined || Number(opts.thresholds.critical) === Number(threshold), 'The monitor query and critical threshold disagree.');
  requireThat(options.notificationEmail && !/\.(example|invalid|test)$/i.test(options.notificationEmail), 'Choose a real target email recipient for the stopped Activator definition.');
  const metric = metricQuery(expression, options.gaugeMappings, `Timestamp > endTime - ${duration}m and Timestamp <= endTime`, false);
  const query = `declare query_parameters(startTime:datetime, endTime:datetime);\n${metric}\n| extend Timestamp=endTime, Service="migrated", Value=iff(Value ${operator} ${threshold}, 1.0, 0.0)\n| project Timestamp, Service, Value`;
  const translated: Monitor = {
    id: parseInt(digest(source.id).slice(0, 10), 16), name, type: 'apm', signal: 'request_rate', service: null,
    env: '', teamId: 'migration', priority: 3, windowMinutes: 5, warn: null, alert: 1, comparison: 'above', unit: 'ratio',
    query: String(definition.query), message: 'Migrated pilot rule. Validate values, recipients and recovery behavior before starting.',
    authored: { enabled: false, createdAt: 0, updatedAt: 0, createdBy: 'migration-advisor', actions: { page: null, teams: null, email: { to: [options.notificationEmail] } } },
  };
  const exported = reflexDefinition(translated, { workspaceId: target.workspaceId, databaseItemId: target.databaseId }, 'Migration', { start: false, placeholderRecipient: '', now: Date.now() });
  const entities = exported.entities as any[];
  entities.find(entity => entity.type === 'kqlSource-v1').payload.query.queryString = query;
  return {
    kind: source.kind, id: source.id, name, status: 'partial',
    issues: ['Created STOPPED. Activator evaluates every five minutes and uses transition-based notifications. Validate missing-data, recovery, sampling, aggregation, notification destinations and source mute/schedule behavior before activation. Datadog routing and messages are not migrated.'],
    queries: [query],
    body: { ...exported.createBody, displayName: `DD monitor ${source.id} ${name}`.slice(0, 120), definition: { parts: [{ path: 'ReflexEntities.json', payloadType: 'InlineBase64', payload: encode(entities) }] } },
  };
}

export function sourceConfig(source: Source) {
  const keys = source.kind === 'dashboard'
    ? ['id', 'title', 'widgets', 'template_variables', 'layout_type', 'description']
    : ['id', 'name', 'type', 'query', 'options', 'message', 'tags', 'priority'];
  return Object.fromEntries(keys.filter(key => source.definition[key] !== undefined).map(key => [key, source.definition[key]]));
}
export function convert(source: Source, options: MigrationOptions, target: Target): MigrationItem {
  const name = String(source.definition.title || source.definition.name || `${source.kind} ${source.id}`).slice(0, 200);
  try {
    return source.kind === 'dashboard' ? dashboard(source, options, target, name) : monitor(source, options, target, name);
  } catch (error) {
    return { kind: source.kind, id: source.id, name, status: 'unsupported', issues: [error instanceof Error ? error.message : 'Manual conversion required.'], queries: [] };
  }
}
