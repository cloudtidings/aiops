# Browser real user monitoring

The sample's optional synthetic RUM path sends browser telemetry to the
Microsoft-managed Application Insights endpoint, then exports selected
categories through Azure Event Hubs to Fabric. Its last hop is either the native
Eventhouse Event Hubs connection (SAS) or the optional in-cluster `rum-bridge`
collector (Entra workload identity). The shorter Mirror Azure Monitor path
below is a reference design, not the current sample deployment.
The source chart includes the `web-vitals` integration described below;
deployments using an older chart revision still report approximate INP.

The Application Insights JavaScript SDK is not OpenTelemetry. The optional
advisor integration is a small example for a React application; instrument
other web applications separately. The advisor sends fixed page views to
`AppPageViews` and navigation/FCP timings as a custom `AppEvents` event; it does
not send `AppBrowserTimings`, dependencies, or exceptions. It does not measure
sessions, LCP, INP, or CLS, or provide Datadog-compatible session replay or full
RUM feature parity.

## Real-user reference architecture

![A real-user browser sends telemetry through Application Insights and Mirror Azure Monitor into a shared Fabric Eventhouse, while calls go to demo backend services in simulated customer AKS.](assets/rum-real-world-architecture.png)

[Interactive diagram](diagrams/rum-real-world.html) ·
[Editable diagram specification](diagrams/rum-real-world-mirrored.architecture.json)

This is a **reference design**, not a claim that the sample is monitoring real
users. A browser uses the Application Insights JavaScript SDK plus the
open-source
[`web-vitals`](https://github.com/GoogleChrome/web-vitals) library, which reports
LCP, INP and CLS as Application Insights events or metrics. Application
Insights provides the managed browser intake and stores workspace-based
telemetry in Log Analytics. The Fabric
[**Mirror Azure Monitor**](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor)
item exposes those tables without an export pipeline or duplicate storage; a
[OneLake shortcut](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial)
makes the mirrored tables available in the Eventhouse alongside backend
telemetry. The mirrored data is read-only and updates in Fabric in minutes.
Mirror Azure Monitor is currently in public preview.

AKS simulates the customer environment: the browser calls the demo backend
services there, and its OpenTelemetry collector exports metrics, logs and
traces directly to the shared Eventhouse. When configured, W3C trace context
connects browser dependencies to backend traces. Unlike the deployed synthetic
sample path described below, this reference does not use Event Hubs or an AKS
RUM bridge.

The demo gateway and `rum-web` are internal ClusterIP services with restricted
ingress. An external browser cannot currently reach them: real-user access
requires an approved ingress or network path and suitable network-policy rules.

Before using this design with real users:

- Instrument the customer site and configure the required exported categories
  and trace propagation. The sample forwards selected `web-vitals` values as
  explicit Application Insights events; adapt that integration to the real
  site's consent and privacy requirements. Other synthetic signals are not
  automatically provided by the SDK.
- Adapt the KQL and dashboard to the customer's event schema and application
  scope. `RUMBrowserEvents()` currently filters for `synthetic=true` and
  `service.name=aks-rum-demo`, so the existing RUM dashboard will not show
  ordinary real-user sessions.
- Design consent, data minimization, access, sampling and retention for real
  data. Session replay and Activator notifications are not configured.

## Architecture deployed by this sample

![Synthetic RUM browser telemetry flows through Application Insights, Event Hubs and the AKS bridge into Fabric, with backend trace correlation.](assets/rum-architecture.png)

[Editable RUM diagram](diagrams/rum-architecture.mmd)

## Synthetic browser sessions on AKS

The optional AKS chart also contains an internal storefront (`rum-web`) and a
real Chromium simulator (`rum-simulator`). Unlike the advisor's limited example,
this demo explicitly emits page views, short-lived synthetic session IDs,
interactions, browser-performance events, intentional JavaScript errors and
gateway dependency timings. It never creates real orders or payments.
Navigation load and supported FCP, LCP, CLS and INP values are collected;
missing measurements are not reported as zeros. CLS can legitimately be zero.
This does not implement session replay, identified-user monitoring or full
Datadog RUM parity.

The simulator opens a fresh browser context, browses and checks out, exercises a
deliberately inert control for dead/rage-click signals, triggers an intentional
client error, flushes the SDK, then waits 60 seconds before the next session.
Both workloads run on the existing AKS node with restricted pod settings and
internal-only ClusterIP networking. Chromium runs without its sandbox solely
against this fixed, trusted synthetic application; do not repurpose it to browse
arbitrary untrusted websites.

Enable it after provisioning Application Insights and reviewing the ongoing
AKS and telemetry costs. Obtain the **public Application Insights connection
string**, never an Event Hubs key, and keep it in private deployment values:

```bash
helm upgrade --install otel-demo k8s/otel-demo \
  --namespace otel-demo --values k8s/aks.local.yaml \
  --set rum.enabled=true \
  --set-string rum.connectionString="$APPLICATIONINSIGHTS_CONNECTION_STRING" \
  --wait --timeout 10m
```

Preserve any existing Helm overrides when upgrading. `rum.simulatorEnabled`
can disable ongoing sessions while leaving the internal demo available;
`rum.enabled=false` removes both optional workloads. Set
`rum.sessionIntervalSeconds` to change the delay between sessions.

Select the monitoring cluster explicitly, preferably with an isolated
kubeconfig, rather than relying on a possibly unrelated default context.
On a small node, an Azure AKS command-runner pod can consume the CPU needed by
the browser while `helm --wait` waits for it. Run Helm through that isolated
kubeconfig, or allow the remote upgrade command to exit before separately
checking rollout readiness; do not reduce system workloads to make room.

The browser sends directly to Application Insights; the web server only serves
the demonstration and proxies synthetic gateway requests, not telemetry.
Valid W3C trace context flows to the six-service backend. Each browser dependency
includes a `traceId` property matching `OTELTraces.TraceID`. The locally served
`web-vitals` 5.1.0 browser SDK reports FCP, LCP, CLS and INP
when supported. Only bounded numeric values are forwarded, not SDK entries,
element references, attribution or metric IDs. The INP property is tagged
`inpMethod=web_vitals`; historical `event_timing_max_approximation` events
remain distinct in their original properties. Existing dashboard queries and
alert candidates can mix both methods and must not be interpreted as a pure
web-vitals series. Supported Long Task entries are aggregated. No
general browser click text, URLs, identity, stack traces or network bodies are
collected.

The vendored non-attribution bundle is the unmodified
[`web-vitals` 5.1.0 npm distribution](https://www.npmjs.com/package/web-vitals/v/5.1.0)
(Google LLC, Apache-2.0; [license](../k8s/otel-demo/files/web-vitals.LICENSE)).
Its npm tarball integrity is
`sha512-ArI3kx5jI0atlTtmV0fWU3fjpLmq/nD3Zr1iFFlJLaqa5wLBkUSzINwBPySCX/8jRyjlmy1Volw1kz1g9XE4Jg==`;
the vendored bundle SHA-256 is
`8890ec954757ea8e4801f49958afb76e2b8837c47fec5b16598fc20cbd49c220`.
It adds no runtime CDN request. The separate Application Insights SDK still
uses its existing CDN.

The simulator's `flush()` remains an end-of-session checkpoint. Since
`web-vitals` does not expose a flush API, a visible checkpoint briefly yields
to paint and idle callbacks (up to 250 ms); a hidden/pagehide transition sends
the latest available values synchronously. Very late or unsupported browser
measurements can still be absent, and SDK flush completion does not prove
ingestion. A hidden or flushed session is not reopened on a later page restore.

Simulator readiness requires recent ingestion acknowledgements from Application
Insights. **A ready simulator does not prove Fabric ingestion.** The separately
configured diagnostic export and an Event Hubs → Eventhouse hop must both be
operational. The native Fabric connection uses SAS authentication, so it does
not work when the namespace disables local authentication. Use the bridge below
instead of re-enabling SAS.

### Event Hubs bridge with workload identity (no SAS)

`rum.bridge` deploys `rum-bridge`, a separate OpenTelemetry Collector Contrib
(v0.166.0) that reads the hub with the `azure_event_hub` receiver and
`azure_auth` workload identity, keeps each `{"records":[...]}` message verbatim
through the `text_encoding` extension, and writes it to `RUMBridgeLogs` with the
same identity as the baseline collector. No key is created, stored or rotated.
It reuses the `otel-collector` service account, so the existing federated
credential and Eventhouse ingestor grant apply. Grant that identity only
**Azure Event Hubs Data Receiver** on the hub:

```bash
az role assignment create --assignee-object-id "$COLLECTOR_PRINCIPAL_ID" \
  --assignee-principal-type ServicePrincipal \
  --role "Azure Event Hubs Data Receiver" --scope "$BROWSER_RUM_HUB_ID"
helm upgrade otel-demo k8s/otel-demo -n otel-demo --reuse-values \
  --set rum.bridge.enabled=true \
  --set rum.bridge.eventHubNamespace=<namespace>.servicebus.windows.net \
  --wait --timeout 10m
```

Apply `fabric/rum.kql` first; `RUMEvents()` reads both `RUMEnvelopes` and
`RUMBridgeLogs`. Checkpoints live in a pod-local volume, so a rescheduled pod
resumes from the latest offset and can skip events that arrived while it was
down. Run one replica per consumer group.

## Fabric RUM dashboard

Apply the optional schema below, then deploy the separate native dashboard:

```bash
python3 scripts/deploy-fabric-dashboard.py --subjects rum
```

This creates or updates **Fabric RTI RUM (Synthetic)** without modifying the
existing Metrics, Logs or Traces dashboards. It shows page views, synthetic
sessions and duration, browser performance and mixed-method interaction latency, long tasks,
frustration heuristics, a page-view funnel, browser/OS/device breakdowns,
feature-flag evaluations, error groups, dependency timings, backend logs joined
by trace ID, and ingestion freshness. `RUMBrowserEvents()` normalizes common
Azure Monitor export property casings and filters for `synthetic=true` and
`service.name=aks-rum-demo`.

Empty or stale panels indicate missing data, not a healthy zero. Inspect the
actual export schema and each pipeline stage before claiming end-to-end success.

## Feature parity with Datadog RUM

Compared with Datadog Browser RUM, for the synthetic AKS demo above. ✅ parity,
🟡 partial, ❌ gap. "Data present" means the field already reaches Fabric but no
tile uses it yet.

| Datadog RUM capability | This demo (App Insights SDK → Event Hubs → Eventhouse) | Status |
|---|---|---|
| Sessions and views | Synthetic session IDs, explicit page views, and simulator-flush session duration; it is not a real-user session | 🟡 |
| Actions (auto-named clicks) | Explicit app interactions plus allowlisted synthetic frustration signals; no general automatic action capture | 🟡 |
| Resources (XHR/fetch, assets) | Fetch calls to the gateway as `AppDependencies` with status and duration; automatic AJAX and asset resource timing are disabled | 🟡 |
| Errors with stack traces | Intentional `AppExceptions` with fixed type/message; stack and source URL are deliberately removed | 🟡 |
| Error Tracking (issues, source maps, regression, assignment) | KQL grouping only; no source-map unminification or issue workflow | ❌ |
| Core Web Vitals | web-vitals LCP, CLS, FCP and INP when available, plus navigation load; historical INP approximations can mix in dashboard queries | 🟡 |
| Long tasks and frozen UI | Aggregated `PerformanceObserver` long-task count and maximum duration; no frozen-UI diagnosis | 🟡 |
| Frustration signals (rage, dead, error clicks) | Synthetic heuristics for repeated clicks, a deliberately inert demo control and the intentional client-error action; not Datadog's detector | 🟡 |
| Session Replay | Not available in Application Insights (Microsoft Clarity is the closest add-on) | ❌ |
| Heatmaps and scroll maps | Not available (Microsoft Clarity) | ❌ |
| RUM ↔ APM trace correlation | W3C `traceparent` to the six-service backend; dependency `traceId` equals `OTELTraces.TraceID` | ✅ |
| RUM ↔ logs correlation | Dashboard table joins browser dependency TraceIds to `OTELLogs`; TraceIds can also be opened in the Traces dashboard | ✅ |
| Browser, OS, device facets | Dashboard groups page views by Application Insights browser, OS and device fields; no geo facets | 🟡 |
| Identified users and user attributes | Deliberately not collected (synthetic, no PII); SDK supports authenticated user context | ❌ by design |
| Feature flag tracking | One fixed synthetic flag/variant evaluation per session, shown in a dashboard; no targeting or real flag-provider integration | 🟡 |
| Funnels, conversion, retention (Product Analytics) | Catalog → checkout → confirmation funnel from synthetic page views; no general product analytics or cohort retention | 🟡 |
| Custom metrics from RUM events | KQL functions and materialized views over `RUMEvents()` | ✅ |
| Monitors and alerts on RUM | Dashboard shows freshness/LCP/INP/long-task alert candidates; Activator notification/action is not configured | 🟡 |
| Anomaly detection (Watchdog) | Dashboard shows a `series_decompose_anomalies` baseline for synthetic browser exceptions; low volume is illustrative | 🟡 |
| Faceted RUM explorer | Fabric RTI dashboard and ad-hoc KQL; no point-and-click facet explorer | 🟡 |
| Mobile RUM (iOS, Android, React Native, Flutter) | Browser only in this demo | ❌ |
| Synthetic browser tests | Playwright Chromium simulator sessions on AKS; no managed test scheduler, assertions or SLA reports | 🟡 |
| Sampling and retention control | SDK sampling; Eventhouse retention policies (7 days on `RUMBridgeLogs`) | ✅ |
| Privacy controls | Telemetry initializer allowlists properties; Application Insights stores the client IP as 0.0.0.0 by default; no replay to mask | ✅ |
| Data freshness | Minutes, through Application Insights diagnostic export and Event Hubs; Datadog shows events within seconds | 🟡 |

Summary: 5 at parity, 15 partial, and 5 gaps (identified users are excluded by
design). The demo now includes browser/OS/device breakdowns, a page-view funnel,
RUM-to-logs correlation, web-vitals INP, long-task summaries, synthetic
frustration heuristics, session duration, and a fixed feature-flag evaluation.
These are deliberately bounded demo equivalents, not claims of Datadog's
production-grade detection.

`RUMAlertCandidates()` reports a stale feed after 300 seconds, LCP p75 above
2500 ms, mixed-method interaction latency p98 above 200 ms, or a long task above 200 ms. To send
notifications, create an Activator alert from a KQL Queryset and choose the
frequency and action destination in the tenant; the alert query and dashboard
do not create an external action. See [Create Activator alerts from KQL query
results](https://learn.microsoft.com/en-us/fabric/real-time-intelligence/data-activator/activator-alert-queryset).

Session Replay and heatmaps need a separately consented replay product such as
Clarity; mobile RUM needs mobile SDKs; source-map Error Tracking needs a
build/release pipeline. Those are not enabled against this synthetic site.

## Alternative: Azure Monitor mirroring (preview)

Microsoft Fabric also offers [Mirrored Azure Monitor](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor)
in public preview. It exposes Log Analytics tables through Eventhouse shortcuts
without Event Hubs, a custom intake, or duplicate storage. Data remains in Azure
Monitor, is read-only in Fabric, and typically appears within minutes; Fabric
query capacity and Azure Monitor ingestion/retention are still billable.

The preview exposes only new data, requires tenant enablement, and makes all
tables in the connected workspace available regardless of Azure Monitor
table-level protections. Some system columns, including `Type`, are unavailable,
and data purges require separate Azure Monitor and lake purge operations. Review
workspace isolation and access before using it. This repository implements and
estimates the separately provisioned Event Hubs path below; it does not
provision or estimate the preview alternative. The optional
[`rum-mirror.kql`](../fabric/rum-mirror.kql) stages a replacement RUM source
for the five mirrored tables. Apply it only after the shortcuts are queryable
and their data and access have been verified; it is not deployed by default.

## Costs, privacy, and network boundaries

- The standalone Bicep template creates a billable Standard Event Hubs
  namespace with one throughput unit and two partitions by default, an
  Application Insights resource, and a diagnostic setting. Application Insights
  ingestion/retention, Event Hubs
  throughput and ingress events, and Fabric compute/storage may all incur
  charges. Microsoft currently lists the five selected Application Insights
  categories as [free to export](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/supported-logs/microsoft-insights-components-logs);
  verify current terms before adding other categories. Use an existing Fabric
  capacity only when it has sufficient headroom.
- Size Event Hubs throughput units and partitions for peak ingress, event rate,
  egress, and reader concurrency before provisioning. Set
  `eventHubsThroughputUnits` and `eventHubPartitionCount` in the Bicep deployment
  if the defaults are insufficient. Auto-inflate is disabled. Standard-tier
  event hub partition counts cannot be changed after creation; a calculator
  estimate based on monthly averages is not a peak-sizing guarantee.
- Use a workspace-based Application Insights resource and an existing Log
  Analytics workspace in the same Azure region. The SDK's connection string is
  visible to browsers: it is not an authentication secret. Browser telemetry can
  therefore be forged; do not use it as an authorization or billing signal.
- Diagnostic export requires a namespace SAS policy with Manage, Send, and
  Listen permissions. The documented native Eventhouse connection also uses a
  shared access key and a Manage policy. The template isolates these in a
  dedicated namespace; it does not weaken the existing identity-only optional
  OTLP broker. Keep keys out of source, logs, browser configuration, and
  Terraform state; restrict access, rotate them, and update the Fabric
  connection after rotation.
- The documented Eventhouse Event Hubs connector requires public network
  access and does not support a firewall or private link. TLS is enabled. This
  example is not an end-to-end private network design.
- Raw events can contain page URLs, anonymous identifiers, browser properties,
  location, and application-defined data. Instrumentation must avoid sensitive
  values and honor applicable consent and retention policies. The sample
  Eventhouse table retains data for seven days; Log Analytics retention is
  independent. The calculator instead models browser retention at the selected
  Datadog log-retention period or an assumed 30 days for Coralogix; align the
  assumptions and actual policies before comparing costs. Review both stores'
  policies before collecting real customer traffic.
- Azure Monitor diagnostic export can lag and its first delivery may take up
  to 90 minutes. Event Hubs retains messages for one day; a prolonged outage
  can result in loss. The sample is not a replay or exactly-once system.

## Provision the Azure resources

Start from an existing deployment with a Log Analytics workspace and Fabric
Eventhouse. The following creates a separate set of resources; it does not
transfer ownership of the baseline Terraform resources to Bicep.

```bash
export RESOURCE_GROUP='<existing resource group>'
export LOG_WORKSPACE='<existing Log Analytics workspace name>'
export LOG_WORKSPACE_ID="$(az monitor log-analytics workspace show \
  --resource-group "$RESOURCE_GROUP" --workspace-name "$LOG_WORKSPACE" \
  --query id -o tsv)"

az bicep build --file infra/optional/rum.bicep --stdout > /dev/null
az deployment group what-if --resource-group "$RESOURCE_GROUP" \
  --template-file infra/optional/rum.bicep \
  --parameters logAnalyticsWorkspaceId="$LOG_WORKSPACE_ID"
```

Optionally add `eventHubsThroughputUnits=<1-40>` and
`eventHubPartitionCount=<1-32>` to the `--parameters` argument after reviewing
the expected peak load and [Event Hubs scaling guidance](https://learn.microsoft.com/en-us/azure/event-hubs/event-hubs-scalability).
Use the same parameter values for the what-if and deployment.

Review the changes and charges before deploying:

```bash
az deployment group create --name browser-rum \
  --resource-group "$RESOURCE_GROUP" --template-file infra/optional/rum.bicep \
  --parameters logAnalyticsWorkspaceId="$LOG_WORKSPACE_ID" \
  --query properties.outputs -o json
```

Record the resource names from the non-secret deployment outputs. Do not copy
Event Hubs keys into a parameter file or source control. The template does not
output keys or automatically configure a Fabric connection.

## Enable the advisor example

After provisioning, an operator can use the Application Insights connection
string at build time:

```bash
export APP_INSIGHTS_NAME='<Application Insights resource name>'
export VITE_APPLICATIONINSIGHTS_CONNECTION_STRING="$(az resource show \
  --resource-group "$RESOURCE_GROUP" --resource-type Microsoft.Insights/components \
  --name "$APP_INSIGHTS_NAME" --api-version 2020-02-02 \
  --query properties.ConnectionString -o tsv)"
cd apps
npm run -w @rti-mock/migration-advisor-frontend build
```

For Fabric static hosting, set the same environment variable for the Rayfin
build/publish command. The connection string is public in the bundle and
must never be replaced with an Event Hubs SAS key. The integration is disabled
when the variable is blank; see the [advisor guide](migration-advisor.md) for
its data collection and consent boundaries.

## Create the Eventhouse schema

The existing bootstrap script can apply just the optional RUM schema to an
existing database. Supply the actual Fabric capacity UUID, workspace UUID,
Eventhouse name, and database name from the baseline deployment:

```bash
python3 scripts/bootstrap-fabric.py \
  --capacity-id '<Fabric capacity UUID>' \
  --workspace-id '<Fabric workspace UUID>' \
  --eventhouse-name '<Eventhouse name>' \
  --database-name '<KQL database name>' \
  --schema-file fabric/rum.kql --update-schema
```

`RUMEnvelopes` stores each Azure Monitor message's `records` array as a dynamic
column. `RUMEvents(24h)` expands every item and accepts the Application Insights
`type` field as well as the `category` field used by other resource logs.
Source-specific fields remain in the returned record; inspect the actual
export schema before creating derived dimensions.

## Connect Event Hubs to Eventhouse

Skip this section when using the [workload-identity bridge](#event-hubs-bridge-with-workload-identity-no-sas).
In the KQL database, choose **Get data** > **Event Hubs** and create a cloud
connection to the namespace and event hub from the deployment outputs. Use the
`rum-fabric-connection` event-hub policy and its key from the Azure portal;
enter it only in the Fabric connection dialog. Select the `fabric-rum` consumer
group, the existing `RUMEnvelopes` table, JSON format, and the existing
`RUMAzureMonitorMapping` mapping. If preview data is not yet available, first
enable a browser client and allow time for diagnostic export.

To include retained events that arrived before the connection was created,
specify a retrieval start time within the event hub's one-day retention period.
See [Get data from Azure Event Hubs](https://learn.microsoft.com/en-us/fabric/real-time-intelligence/get-data-event-hub).

## Verify

Enable the browser SDK for a test application, visit its pages, and query:

```kusto
RUMEvents(24h)
| summarize Events=count(), Latest=max(Timestamp) by Type
| order by Events desc
```

For a time series of page views, replace the `where` value with any other
exported category:

```kusto
RUMEvents(24h)
| where Type == "AppPageViews"
| summarize PageViews=count() by Window=bin(Timestamp, 5m)
| order by Window asc
```

The Application Insights resource also provides its own browser performance
and usage views. These views query Application Insights data, not Eventhouse.

To validate the expansion function against an existing Fabric database without
writing sample rows, run
`RUN_FABRIC_RUM_INTEGRATION=1 python3 -m unittest tests.test_telemetry.RumQueryIntegrationTests`
from the repository root. This uses the ignored `output/fabric.local.json` and
the current Azure CLI identity; it does not test the Event Hubs connection.
For the bridge, also check `kubectl logs -n otel-demo deploy/rum-bridge` and
`RUMBridgeLogs | summarize Rows=count(), Latest=max(ingestion_time())`.

Check Application Insights and its Log Analytics workspace first if no browser
events arrive. Then check the diagnostic setting, Event Hubs incoming messages,
and the Eventhouse connection/mapping. A successful browser request or an
Event Hubs message alone does not prove that records reached Eventhouse.

References: [Application Insights JavaScript SDK](https://learn.microsoft.com/en-us/azure/azure-monitor/app/javascript-sdk),
[diagnostic settings](https://learn.microsoft.com/en-us/azure/azure-monitor/data-collection/diagnostic-settings),
and [Azure Monitor resource-log schema](https://learn.microsoft.com/en-us/azure/azure-monitor/logs/resource-logs-schema).
