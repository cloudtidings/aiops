import { calculate, defaultScenario, validateScenario } from './model.ts';
import type { Line, Scenario, Stack } from './model.ts';
import { fabricPricing } from './fabricPricing.ts';

export const rumProvisioningAssumption = 'The RUM template defaults to 1 provisioned TU and 2 partitions. Calculator TU estimates do not configure infrastructure. Choose TU and partition counts for peak load before deployment; Standard-tier partition counts cannot be changed after hub creation.';
export const workbookAlignmentNotice = 'Workbook formula alignment pending—source workbook required';
export const nativeDashboardAssumption = 'Native Fabric RTI Real-Time/KQL Dashboards require Fabric capacity, tenant-enabled access, an appropriate Fabric license and item permissions. No Grafana hosting or user meters are included; access is not automatically granted to all viewers.';
export function normalizeFabricRegion(region:string) { return region==='West US 3'?'westus3':region; }
export function regionalFabricPricing(region:string) {
  return fabricPricing.regions.find(item=>item.id===normalizeFabricRegion(region)) ?? null;
}

const reference = {
  standardUnitHour: .0342,
  userMonth: 6,
  cpuSecond: .000024,
  memoryGBSecond: .000003,
  lowerCUHoursPerGB: 23 / 1000,
  continuousCUHoursPerGB: 817 / 2500,
  headroom: 1.3,
  compression: 5,
  collectorGBDayPerReplica: 250,
  appInsightsGB: 2.30,
  eventHubsTUHour: .03,
  eventHubsHours: 730,
  eventHubsIngressMBSecond: 1,
  eventHubsMaxTUs: 40,
};

export function normalizedAutomaticScenario(scenario: Scenario): Scenario {
  const defaults = defaultScenario();
  return {
    ...scenario,
    grafanaHours: String(Number(scenario.days) * 24),
    fabricRate: '', allocation: defaults.allocation, storageGB: defaults.storageGB, storageRate: '',
    cacheGB: defaults.cacheGB, cacheRate: '', grafanaRate: '', users: defaults.users, userRate: '',
    collector: '', diagnostics: '', aks: '', aksShare: defaults.aksShare, notifications: '', targetExtras: '',
    targetDiscount: defaults.targetDiscount,
    storageEnabled: false, cacheEnabled: false, diagnosticsEnabled: false, notificationsEnabled: false,
    targetExtrasEnabled: false, fabricMode: 'incremental', fabricSKU: 'custom', runtime: 'collector',
    grafanaSize: 'X1', region: normalizeFabricRegion(scenario.region), azureExample: false,
  };
}

export function validateAutomaticScenario(scenario: Scenario, vendor: 'Datadog' | 'Coralogix' = 'Datadog') {
  return validateScenario(normalizedAutomaticScenario(scenario), vendor);
}

function capacity(required: number) {
  if(!Number.isFinite(required) || required<0) return null;
  const units = Math.max(2, 2 ** Math.ceil(Math.log2(Math.max(1, required))));
  return units <= 1024 ? units : null;
}

function pricedLine(id: string, label: string, quantity: number, rate: number | null, formula: string, source: string): Line {
  return { id, label, quantity, rate, amount: rate === null ? null : quantity * rate, formula, source };
}

function ledger(lines: Line[]): Stack {
  const missing = lines.filter(line => line.amount === null).length;
  return { lines, total: lines.reduce((sum, line) => sum + (line.amount ?? 0), 0), complete: missing === 0, missing, discount: 0 };
}

export function calculateAutomatic(scenario: Scenario, vendor: 'Datadog' | 'Coralogix' = 'Datadog') {
  const original = calculate(normalizedAutomaticScenario(scenario), vendor);
  const region = regionalFabricPricing(scenario.region);
  const cuRate = scenario.fabricReservation ? (region?.reservedCUYear==null?null:region.reservedCUYear/12) : region?.paygCUHour ?? null;
  const storageRate = region?.storageGBMonth ?? null;
  const baselineDailyGB = Number(scenario.logsGB) + Number(scenario.traceGB) + Number(scenario.metricGB);
  const days = Number(scenario.days);
  const hours = Number(scenario.hours);
  const calendarHours = days * 24;
  const sizingHours = hours || calendarHours;
  const baselineMonthlyGB = baselineDailyGB * days;
  const rumEnabled = vendor === 'Datadog' ? scenario.rum : scenario.cxRum;
  const measuredRumVolume = vendor === 'Coralogix' || scenario.rumMonthlyGB.trim() !== '';
  const rumMonthlyGB = !rumEnabled ? 0 : vendor === 'Coralogix'
    ? Number(scenario.cxRumMonthlyGB)
    : measuredRumVolume ? Number(scenario.rumMonthlyGB) : Number(scenario.rumSessions) * Number(scenario.rumKBPerSession) / 1e6;
  const rumDailyGB = rumMonthlyGB / days;
  const dailyGB = baselineDailyGB + rumDailyGB;
  const monthlyGB = baselineMonthlyGB + rumMonthlyGB;
  const volumeBasis = !rumEnabled ? 'Not included' : measuredRumVolume
    ? 'Entered source volume used as an approximate 1:1 target-volume proxy'
    : `Estimate: ${scenario.rumSessions} sessions × ${scenario.rumKBPerSession} assumed KB/session ÷ 1,000,000`;
  const retentionDays = Number(scenario.fabricRetentionDays);
  const retainedGB = dailyGB * retentionDays / reference.compression;
  // Browser telemetry bypasses the existing OTel Collector.
  const collectorReplicas = Math.max(1, Math.ceil(baselineDailyGB / reference.collectorGBDayPerReplica));
  const collectorRate = .5 * reference.cpuSecond + reference.memoryGBSecond;
  const requiredThroughputUnits = rumEnabled
    ? Math.max(1, Math.ceil(rumMonthlyGB * 1000 / (reference.eventHubsHours * 3600 * reference.eventHubsIngressMBSecond)))
    : 0;
  const incrementalThroughputUnits = Math.max(0, requiredThroughputUnits - (scenario.rumSharedEventHub ? 1 : 0));
  const eventHubsLimitExceeded = requiredThroughputUnits > reference.eventHubsMaxTUs;
  const eventHubsLimitExplanation = eventHubsLimitExceeded
    ? `RUM average ingress requires ${requiredThroughputUnits} TUs, exceeding the ${reference.eventHubsMaxTUs}-TU limit for one Event Hubs Standard namespace${scenario.rumSharedEventHub ? ' even with a shared-TU credit' : ''}. Multiple namespaces or another tier require separate sizing and pricing; no Event Hubs price, complete target estimate or savings is calculated.`
    : null;
  const common = [
    pricedLine('storage', 'Estimated retained OneLake storage', baselineDailyGB * retentionDays / reference.compression, storageRate,
      `${baselineDailyGB} GB/day × ${retentionDays} independent Fabric retention days ÷ 5 assumed compression × ${storageRate===null?'regional quote required':`$${storageRate}/GB-month`}`, 'azure-retail-fabric'),
    ...(rumEnabled ? [
      pricedLine('rum-appinsights', 'Application Insights · browser ingestion', rumMonthlyGB, reference.appInsightsGB,
        `${rumMonthlyGB} estimated GB/month × $2.30/GB; no account-level free allowance assumed. ${volumeBasis}.`, 'appinsights-pricing'),
      pricedLine('rum-eventhubs', eventHubsLimitExceeded ? 'Event Hubs Standard · exceeds single-namespace limit' : 'Event Hubs Standard · incremental throughput',
        incrementalThroughputUnits * reference.eventHubsHours, eventHubsLimitExceeded ? null : reference.eventHubsTUHour,
        eventHubsLimitExplanation ?? `${requiredThroughputUnits} required TU(s) (minimum 1; sized from average ingress) − ${scenario.rumSharedEventHub && requiredThroughputUnits ? 1 : 0} assumed spare shared TU(s) = ${incrementalThroughputUnits} additional × 730 hours × $0.03/TU-hour. Excludes $0.028/million billable 64-KB ingress units; diagnostic batching is unknown.`,
        eventHubsLimitExceeded ? 'eventhubs-limits' : 'eventhubs-pricing'),
      pricedLine('rum-storage', 'Fabric · additional browser OneLake storage', rumDailyGB * retentionDays / reference.compression, storageRate,
        `${rumMonthlyGB} GB/month ÷ ${days} days × ${retentionDays} independent Fabric retention days ÷ 5 assumed compression × ${storageRate===null?'regional quote required':`$${storageRate}/GB-month`}`, 'azure-retail-fabric'),
    ] : []),
    ...(scenario.dashboard==='grafana'?[
    pricedLine('grafana', 'Grafana Standard X1 hosting', calendarHours * 2, reference.standardUnitHour,
      `2 Standard Units × ${calendarHours} hours × $0.0342/SU-hour; West US 3 reference, not a selected-region quote`, 'grafana-price'),
    pricedLine('users', 'Grafana active users · assumed team of 5', 5, reference.userMonth,
      '5 assumed monthly active users × $6/user-month', 'azure-retail-grafana'),
    ]:[]),
    pricedLine('runtime', 'Estimated Collector compute baseline', collectorReplicas * calendarHours * 3600, collectorRate,
      `${collectorReplicas} assumed replica(s) × ${calendarHours} hours × 3,600 × (0.5 vCPU × $0.000024 + 1 GiB × $0.000003)/second; before grants; West US 3 reference`, 'azure-retail-collector'),
    ...(hours===0&&monthlyGB>0?[pricedLine('inactive-capacity','No active processing window',1,null,'Recurring data cannot be processed with zero active hours. Enter a processing window or validate a separate design.','fabric-cost-drivers')]:[]),
  ];
  function project(ratio: number) {
    const baselineUnits = capacity(baselineMonthlyGB * ratio / sizingHours * reference.headroom);
    const units = capacity(monthlyGB * ratio / sizingHours * reference.headroom);
    const quantity = scenario.fabricReservation ? 1 : hours;
    const rateDescription = scenario.fabricReservation
      ? `${region?.reservedCUYear==null?'quote required':`$${region.reservedCUYear}/CU-year`} ÷ 12; full one-year commitment, independent of active hours or billing days; unused hourly coverage is lost`
      : `${hours} active hours × ${region?`$${region.paygCUHour}/CU-hour`:'regional quote required'}`;
    const baseline = pricedLine('fabric', baselineUnits === null ? 'Fabric capacity · beyond reference range' : `Illustrative baseline Fabric capacity · F${baselineUnits}`,
      quantity, baselineUnits === null || cuRate===null ? null : baselineUnits * cuRate,
      `Reference ${ratio} CU-hours/GB × ${baselineMonthlyGB} GB ÷ ${sizingHours} sizing hours × 1.3 planning headroom; rounded F SKU, minimum F2. CUs × ${rateDescription} · ${region?.label??scenario.region}`, 'azure-retail-fabric');
    const incremental = rumEnabled ? [
      pricedLine('rum-fabric', 'Fabric · incremental browser capacity', quantity,
        units === null || baselineUnits === null || cuRate===null ? null : (units - baselineUnits) * cuRate,
        `Combined ${units === null ? 'beyond reference range' : `F${units}`} minus baseline ${baselineUnits === null ? 'beyond reference range' : `F${baselineUnits}`}; only added capacity is charged. ${rateDescription}`, 'azure-retail-fabric'),
    ] : [];
    return { units, stack: ledger([baseline, ...incremental, ...common]) };
  }
  const lower = project(reference.lowerCUHoursPerGB);
  const continuous = project(reference.continuousCUHoursPerGB);
  const source = vendor === 'Datadog' ? original.datadog : original.coralogix;
  const target = continuous.stack;
  const automatic = {
    dailyGB, monthlyGB, retentionDays, hours, retainedGB, collectorReplicas,
    rum: { enabled: rumEnabled, monthlyGB: rumMonthlyGB, dailyGB: rumDailyGB, volumeBasis, requiredThroughputUnits, incrementalThroughputUnits, eventHubsLimitExceeded, eventHubsLimitExplanation },
    region: region?.label??scenario.region,
    regionId: normalizeFabricRegion(scenario.region),
    pricing: { checkedAt:fabricPricing.checkedAt, source:fabricPricing.source, paygCUHour:region?.paygCUHour??null, reservedCUYear:region?.reservedCUYear??null, storageGBMonth:storageRate, meters:region?.meters??null },
    reservation: scenario.fabricReservation,
    dashboard: scenario.dashboard,
    workbookAlignment: workbookAlignmentNotice,
    capacitySKU: continuous.units === null ? 'Beyond F1024 reference range' : `F${continuous.units}`,
    capacityUnits: continuous.units,
    lowerMonthly: lower.stack.complete ? lower.stack.total : null,
    upperMonthly: target.complete ? target.total : null,
    basis: 'Automatic planning projection from source usage using two published Eventhouse examples and explicit application assumptions; not a Microsoft sizing formula or quote.',
    assumptions: [
      workbookAlignmentNotice,
      `Fabric and OneLake use exact regional USD retail meters for ${region?.label??scenario.region}, checked ${fabricPricing.checkedAt}. Missing regional prices require a quote; no other region is substituted.`,
      scenario.fabricReservation
        ? 'One-year Fabric reservation: monthly amortization = CUs × regional annual price ÷ 12. This is a full annual commitment, including paused and shorter months. Hourly coverage is regional, unused hours are lost and cannot be carried forward.'
        : 'Fabric PAYG: CUs × entered active hours × exact regional CU-hour rate. Paused hours do not incur modeled capacity charges.',
      'Non-Fabric services retain explicitly illustrative West US 3 reference rates checked 2026-11-21; changing Fabric region does not turn these into regional quotes.',
      `All three entered signals are retained: ${baselineDailyGB} original GB/day and ${baselineMonthlyGB} GB per ${days}-day month.`,
      'Two Microsoft production examples supply sensitivity references: 23 CU-hours/1,000 GB (infrequent access) and 817 CU-hours/2,500 GB (continuous queries). Their ratios are extrapolated, not published sizing guarantees.',
      `New dedicated capacity has ${hours} active hours/month. Average reference CU demand gets 30% application-assumed headroom and rounds up to a listed F SKU, minimum F2. Existing shared capacity is not presumed free; pausing affects availability.`,
      `Steady-state retained storage uses ${retentionDays} independent Fabric days for all signals and assumed 5:1 compression. Source ${vendor} retention is ${vendor==='Datadog'?scenario.retention:scenario.cxRetentionDays} days and does not change Fabric storage. Review like-for-like retention.`,
      scenario.dashboard==='fabric'?nativeDashboardAssumption:'Grafana Standard X1 uses 2 Standard Units and an assumed team of 5 active users. Service accounts and API keys count as users. No trial discount is assumed.',
      'Collector planning assumes one 0.5-vCPU/1-GiB active replica per 250 GB/day, at least one replica. The 250 GB/day threshold is an application assumption, not a benchmark. Compute is priced before shared free grants. Browser telemetry bypasses this Collector.',
      'Eventhouse uses the entered capacity window; no separately billed hot-cache line is added. No additional Eventhouse CU charge is added on top of dedicated capacity.',
      ...(rumEnabled ? [
        `Browser path: Application Insights browser SDK → Azure Monitor diagnostic settings → Event Hubs → Fabric Eventhouse; no custom intake. ${volumeBasis}.`,
        'The source RUM volume is an estimated 1:1 proxy for Application Insights ingestion and exported Fabric volume. Export JSON bytes can differ from billed ingestion bytes; SDK events, sampling, serialization and enrichment also change actual GB. Exclude this volume from the entered logs, traces and metrics.',
        `RUM storage is estimated using ${retentionDays} independent Fabric retention days. fabric/rum.kql defaults RUMEnvelopes retention to 7 days; review like-for-like retention before comparing costs.`,
        `Application Insights Analytics is $2.30/GB before any billing-account free grant; no 5 GB grant is presumed available. Event Hubs Standard is $0.03/TU-hour for a fixed 730 hours/month.`,
        `Event Hubs requires ${requiredThroughputUnits} TU(s), with a 1-TU minimum even at zero traffic, sized by average ingress at 1 MB/s per TU${scenario.rumSharedEventHub ? eventHubsLimitExceeded ? '; a shared-TU credit cannot bypass the namespace limit' : '; one already-paid TU with confirmed spare capacity is credited' : '; no existing TU is credited'}.`,
        'infra/optional/rum.bicep provisions a dedicated Event Hubs namespace. The shared-TU credit represents an alternative existing SAS-compatible namespace and connection with confirmed spare capacity; it is not provisioned by this template.',
        rumProvisioningAssumption,
        'Microsoft currently lists no separate diagnostic export charge for AppPageViews, AppBrowserTimings, AppEvents, AppExceptions and AppDependencies; only these browser categories are assumed. Other categories or future prices can differ.',
        'The Fabric browser-capacity line is only the difference between combined and baseline rounded SKUs; browser storage is incremental. No replay or full RUM capability is implied.',
      ] : []),
    ],
    limitations: [
      'The two reference totals are not a confidence interval. Real costs can fall outside them; query concurrency, transformations, schemas, peak load and cache needs require a measured pilot.',
      'Average CU extrapolation cannot guarantee that a capacity handles peaks or meets latency requirements. A listed SKU is illustrative, not a deployment recommendation.',
      'Collector throughput, memory, retries and autoscaling require load testing. Request charges, diagnostics, networking, redundancy, support, setup labor and specialist/on-call replacements are excluded.',
      ...(rumEnabled ? [
        'Event Hubs ingress event charges are excluded and variable: $0.028 per million billable 64-KB units in West US 3. Each message rounds up, and diagnostic batching is unknown. Capture, network, peak throughput, event rate and additional readers are also excluded; 730-hour average volume is not peak sizing.',
        'Application Insights retention beyond included terms, sampling differences and browser instrumentation scope can change costs. Application Insights browser telemetry is not session replay or full vendor RUM parity.',
      ] : []),
      ...(eventHubsLimitExplanation ? [eventHubsLimitExplanation] : []),
      ...(!region?['Unknown restored region: reselect a catalog region or obtain a quote. No fallback price or complete comparison is available.']:[]),
      ...(region&&scenario.fabricReservation&&region.reservedCUYear===null?['No published one-year reservation offer for this region. Obtain a quote or explicitly choose PAYG.']:[]),
      ...(region&&storageRate===null?['No published OneLake storage rate for this region; a matching quote is required.']:[]),
      ...(continuous.units === null ? ['This workload exceeds the supported F2–F1024 reference range. No full target total or difference is calculated.'] : []),
    ],
  };
  const oneTime=calculateOneTimeLoad(scenario,continuous.units);
  return { ...original, target, automatic, oneTime,
    firstMonthTotal:target.complete&&oneTime.complete&&oneTime.total!==null?target.total+oneTime.total:null,
    savings: source.complete && target.complete ? source.total - target.total : null };
}

/** Separate, additive PAYG burst; never added to recurring ingestion, storage or savings. */
export function calculateOneTimeLoad(scenario:Scenario,recurringUnits:number|null) {
  const enabled=scenario.oneTimeLoadEnabled;
  const gb=enabled?Number(scenario.oneTimeLoadGB):0;
  const hours=Number(scenario.oneTimeLoadHours);
  const days=Number(scenario.days),retention=Number(scenario.fabricRetentionDays);
  const valid=Number.isFinite(gb)&&gb>=0&&gb<=1e12&&scenario.oneTimeLoadGB.trim()!==''&&Number.isFinite(hours)&&hours>0&&hours<=days*24
    &&Number.isFinite(days)&&days>=1&&days<=31&&Number.isInteger(retention)&&retention>=1&&retention<=3650;
  if(enabled&&!valid) throw new Error('Enter valid load GB, a positive processing window within the billing month and valid Fabric retention days.');
  const region=regionalFabricPricing(scenario.region);
  const units=!enabled||gb===0?0:valid?capacity(gb*reference.continuousCUHoursPerGB/hours*reference.headroom):null;
  const combined=units===null||recurringUnits===null?null:recurringUnits+units;
  const peakCapacityUnits=combined!==null&&Number.isFinite(combined)&&combined>=0&&combined<=1024?combined:null;
  const inRange=units!==null&&(units===0||peakCapacityUnits!==null);
  const computeCost=!enabled||gb===0?0:valid&&inRange&&region?units!*hours*region.paygCUHour:null;
  const retainedGB=gb/reference.compression;
  const storageMonthlyWhileRetained=!enabled||gb===0?0:valid&&region?.storageGBMonth!=null?retainedGB*region.storageGBMonth:null;
  const firstMonthStorage=!enabled||gb===0?0:storageMonthlyWhileRetained===null?null:storageMonthlyWhileRetained*Math.min(retention,days)/days;
  const complete=(!enabled||valid)&&computeCost!==null&&firstMonthStorage!==null;
  return {enabled,gb,hours,capacityUnits:units,peakCapacityUnits,computeCost,retainedGB,storageMonthlyWhileRetained,firstMonthStorage,complete,
    total:complete?computeCost!+firstMonthStorage!:null,
    assumptions:[
      'Illustrative setup estimate only; workbook formula alignment pending—source workbook required.',
      `${gb} one-time GB × 817/2500 reference CU-hours/GB × 1.3 assumed headroom ÷ ${hours} processing hours; rounded to a separate PAYG burst F SKU (minimum F2 for nonzero load). No second annual reservation; no recurring ingestion volume added.`,
      `Dedicated additional burst capacity runs concurrently with the recurring workload; aggregate peak budget ${peakCapacityUnits===null?'outside the supported 1024-CU aggregate planning range':`${peakCapacityUnits} CUs across separate capacities`}. No existing reserved spare headroom is assumed. The aggregate guard is conservative, not a single-SKU recommendation, measured peak throughput or a deployment guarantee.`,
      `${retainedGB} GB retained using assumed 5:1 compression and ${scenario.fabricRetentionDays} Fabric retention days. Storage shown separately at the selected regional GB-month rate. First-month estimate conservatively assumes all data is present at month start, prorated only if retention expires during that month.`,
      'Storage can continue in later months until this finite load expires; the monthly-equivalent storage line is not included in perpetual recurring totals or savings. Transfer, ingestion pipeline/runtime, networking, validation and setup labor are excluded.',
      ...(!complete?['Estimate incomplete: invalid processing window, unavailable regional rate or aggregate peak beyond the supported reference range. Obtain a measured pilot/quote; no first-month total is calculated.']:[]),
    ]};
}
