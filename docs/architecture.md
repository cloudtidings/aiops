# Architecture and data flow

The sample separates collecting telemetry, storing and summarizing it, and
presenting it. The baseline uses OTLP/HTTP into the collector, the Azure Data
Explorer exporter into Eventhouse, and KQL query results into Grafana. Optional
browser RUM uses Microsoft-managed ingestion instead of that collector.

![Baseline: Container Apps and optional AKS collectors export to Fabric raw tables, materialized views, and KQL functions. The optional browser RUM path is shown separately below.](assets/architecture-azure.png)

### Optional browser RUM

![Synthetic browser RUM through Application Insights, Event Hubs and the AKS workload-identity bridge to Fabric; browser and backend telemetry correlate by trace ID.](assets/rum-architecture.png)

[Editable RUM diagram](diagrams/rum-architecture.mmd)

The browser sends to Application Insights, not to the backend OTLP collector,
Event Hubs, or Eventhouse. The RUM bridge reads Event Hubs using workload
identity and exports to Eventhouse. A native Eventhouse connection is an
alternative that requires SAS. Eventstream is not required. The
[RUM deployment guide](rum.md) covers authentication, privacy, retention and costs.
For a real browser calling a customer backend on AKS, see the
[real-user reference architecture](rum.md#real-user-reference-architecture);
the private demo requires an approved external network path, and its
synthetic-only queries and dashboard require adaptation.

## Components

| Component | Responsibility |
| --- | --- |
| Synthetic Container Apps job | One producer fabricates four correlated service contexts and related logs/metrics. It has no access to Fabric. |
| Container Apps collector | Receives OTLP on port 4318 behind an environment-internal ingress, filters demo signals, transforms attributes, batches records, and exports them. |
| Collector user-assigned managed identity | Authenticates to Fabric as a database ingestor. No client secret is supplied to the cloud collector. |
| Fabric capacity | Supplies compute for the workspace. Reuse an eligible active capacity or explicitly create one. |
| Eventhouse / KQL database | Stores typed raw telemetry and incrementally maintained materialized views. |
| KQL serving functions | Expose time-bounded summaries with stable column names for dashboards. |
| Managed Grafana | Queries the Fabric query endpoint using its own read-only identity. |
| Other consumers | Power BI, notebooks, Activator, MCP servers, Agent Skills, and the Fabric data agent read the same KQL database. See [Consume the telemetry](consume.md). |
| Log Analytics | Stores Container Apps platform and collector console diagnostics so the telemetry pipeline can itself be investigated. Application OTLP records go to Fabric. |
| Application Insights browser SDK and resource | Optional browser page-view and timing telemetry through a Microsoft-managed intake; the workspace-based resource also stores telemetry in Log Analytics. |
| RUM Event Hubs namespace | Optional dedicated broker for Application Insights diagnostic export; the RUM bridge reads it using workload identity. A native Eventhouse connection is an alternative requiring SAS. |
| `RUMBridgeLogs` / `RUMEnvelopes` / `RUMEvents` | Optional bridge and native-connection tables retain Azure Monitor envelopes; `RUMEvents` expands their `records` arrays. |

The Container Apps environment is a managed public-network environment with an
**internal application ingress**. Other applications in the same environment can
reach the collector. This is not a claim of VNet isolation or private connectivity
to Fabric. The job uses HTTPS at the ingress; the ingress forwards to the OTLP
receiver inside the environment.

The main [`setup.sh`](../setup.sh) deployment keeps the collector, its identity
and environment in the monitoring resource group. Platform diagnostics and
optional RUM use the [selected Log Analytics workspace](deployment.md#log-analytics-for-platform-diagnostics),
which can be in another resource group in the same subscription. The
synthetic job and optional AKS cluster belong to a separate demo resource group.
The job still uses the collector's Container Apps environment; resource-group
separation does not require public collector ingress. The original individual
Bicep/Terraform paths retain their single-group defaults.

## One event through the system

![Telemetry data flow from a finite producer through raw tables, incremental summaries and KQL into a dashboard.](assets/data-flow.png)

1. The job creates a synthetic request across gateway, checkout, payment, and
   postgres contexts. It records four related spans, a log, and metric samples.
   Selected requests simulate failures. A run ID identifies the batch in trace/log
   detail and is excluded from metric dimensions.
2. The collector accepts only the demo signal contract. Resource and record
   attributes are restricted, log bodies are replaced, span events are dropped,
   and batches limit export overhead. These are sample controls for synthetic
   data, not a general-purpose sensitive-data classifier.
3. The exporter authenticates with the collector identity and sends the three
   signal types into typed tables. Managed streaming can fall back to queued
   ingestion, introducing delay; receiving
   an OTLP success response does not prove that the rows are queryable yet.
4. Eventhouse maintains minute-level materialized summaries. Trace identifiers
   stay in detail tables instead of becoming metric dimensions.
5. Grafana calls the serving functions for summaries and queries the raw tables
   for logs and trace detail. A view query includes its unmaterialized delta;
   materialization lag and ingestion lag are different things.

## Deployment surfaces

| Surface | Defined here | Why it is separate |
| --- | --- | --- |
| Azure Resource Manager | Bicep or Terraform: identity, optional capacity, Grafana, collector environment, job, and platform diagnostics. | These are Azure resources. |
| Fabric service API | Python bootstrap: workspace, Eventhouse, KQL database, and workspace roles (Contributor for the deployment service principal, Admin for the selected user or group, optional Viewer for Grafana). | These are Fabric service objects with Fabric permissions. |
| Kusto data plane | KQL: tables, mappings, policies, materialized views, functions, and database ingestor grants. | These define data storage, query behavior, and data access. |
| Kubernetes API (optional) | Helm chart: AKS collector, instrumented services, load generator, and network policies. | These are cluster workloads, installed after Terraform creates the cluster. |
| Browser RUM (optional) | Separate Bicep deployment, browser SDK, diagnostic export, and AKS workload-identity bridge or native Eventhouse connection. | The browser SDK does not send OTLP; the native connection uses SAS. |

Creating Azure resources does not grant access to Fabric data. A capacity ARM
resource ID is also different from the Fabric capacity UUID used to assign a
workspace. The deployment guide makes both distinctions explicit.

## Design choices

The collector runs as one warm replica for a predictable demonstration. The
producer is a manual job so no background traffic runs after the demonstration.
The baseline uses managed streaming with queued fallback, short raw retention, and compact rollups.
It leaves application instrumentation, continuous generation, alert routing,
high availability, and private network integration as deliberate extensions.

The optional [AKS workload demo](aks-demo.md) covers the first two. Six
OpenTelemetry SDK services and a load generator send OTLP to an in-cluster
collector. That collector exchanges a Kubernetes service account token for the
same collector managed identity through a federated credential, so it reuses the
existing ingestor grant and stores no secret. Its records use the environment
`aks`, so they remain distinguishable from the `demo` job.

An observability outage should not control application authorization or
transactional state. When adding a workload, preserve that separation and define
the acceptable telemetry loss and recovery behavior.

For a retained broker handoff, see the separate
[Event Hubs and Eventstream option](buffered-architecture.md). Its Bicep/Terraform broker
foundation is available; the complete buffered ingestion and projection profile
requires additional implementation. The primary deployment stays direct.

See the [editable Mermaid sources](diagrams/) and the
[Microsoft Fabric Eventhouse overview](https://learn.microsoft.com/en-us/fabric/real-time-intelligence/eventhouse).
