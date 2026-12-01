export const datadogSites = ['datadoghq.com', 'datadoghq.eu', 'us3.datadoghq.com', 'us5.datadoghq.com', 'ap1.datadoghq.com', 'ap2.datadoghq.com'] as const;
export type DatadogSite = typeof datadogSites[number];
export interface DatadogCredentials { site: DatadogSite; apiKey: string; applicationKey: string }
export interface SourceSelection { kind: 'dashboard' | 'monitor'; id: string }
export interface SourceSummary extends SourceSelection { name: string; sourceType?: string }
export interface GaugeMapping { sourceMetric: string; targetMetric: string }
export interface MigrationOptions {
  databaseId: string;
  gaugeMappings: GaugeMapping[];
  notificationEmail: string;
}
export interface MigrationTarget { databaseId: string; name: string }
export interface FabricCreateBody {
  displayName: string;
  description: string;
  type: 'KQLDashboard' | 'Reflex';
  definition: { parts: { path: string; payload: string; payloadType: 'InlineBase64' }[] };
}
export interface MigrationItem extends SourceSummary {
  status: 'ready' | 'partial' | 'unsupported';
  issues: string[];
  queries: string[];
  body?: FabricCreateBody;
}
export interface MigrationPlan {
  version: 1;
  hash: string;
  items: MigrationItem[];
  warnings: string[];
}
export type MigrationRequest =
  | { operation: 'targets' }
  | { operation: 'inventory'; credentials: DatadogCredentials }
  | {
    operation: 'preview' | 'apply';
    credentials: DatadogCredentials;
    selection: SourceSelection[];
    options: MigrationOptions;
    previewHash?: string;
    confirmed?: boolean;
    acceptPartial?: boolean;
  };
export interface MigrationResponse {
  targets?: MigrationTarget[];
  inventory?: { items: SourceSummary[]; warnings: string[] };
  plan?: MigrationPlan;
  results?: { kind: SourceSelection['kind']; id: string; name: string; status: 'created' | 'exists' | 'failed'; url?: string; error?: string }[];
}
