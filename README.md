# OpenTelemetry on Azure + Fabric: Logs, Traces, Metrics, and On-Call

[![Deploy to Azure](https://img.shields.io/static/v1?style=for-the-badge&label=Azure&message=Bicep+%2B+Terraform&color=0078D4&logo=microsoftazure)](#quick-start-azure-recommended)
[![Run with Docker](https://img.shields.io/static/v1?style=for-the-badge&label=Docker&message=Local+Debug&color=2496ED&logo=docker)](#local-development)
[![Dashboards + Apps + AI Agents](https://img.shields.io/static/v1?style=for-the-badge&label=Interfaces&message=Dashboards+Apps+AI+Agents&color=blue)](#capabilities)

This sample collects **OpenTelemetry logs, traces, and metrics** in Microsoft
Fabric Eventhouse and turns them into correlated investigations, dashboards,
and optional observability and on-call apps.

It combines managed-identity ingestion, minute-level KQL aggregation, Azure
Managed Grafana, and native Fabric Real-Time Dashboards. A bounded synthetic
Container Apps job demonstrates the complete flow without an existing
application; an optional AKS workload keeps telemetry flowing continuously.

## Capabilities

The sample provides several delivery surfaces over one telemetry store:

| Surface | Tech | Primary Use | Output |
| --- | --- | --- | --- |
| **Grafana dashboards** | Azure Managed Grafana + KQL | Operational exploration | Metrics, Logs, and Traces dashboards with a trace waterfall and service map |
| **Fabric dashboards** | Fabric Real-Time Dashboards | Native workspace visualization | Three matching dashboards with linked filters and trace investigation |
| **RTI On-Call (optional)** | Rayfin + Fabric Functions + Activator | Explore on-call workflows and author alerts | Simulated pages and schedules plus persistent, live Teams/email alert rules |
| **RTI AIOps (optional)** | Rayfin + Eventhouse + Entra | Manage an on-call roster with real identities | Registered users, teams, schedules, escalation policies and telemetry evidence |
| **AI agents (optional)** | Eventhouse/Grafana MCP + Agent Skills | Natural-language investigation | Queries and correlated evidence from the same telemetry |

Core functionality includes:

- **Three-signal OTLP ingestion** through OpenTelemetry Collector Contrib, with
  managed identity on Container Apps and workload identity on optional AKS.
- **Correlated logs and traces** using run, trace, and span IDs, without
  high-cardinality identifiers in metric dimensions.
- **Three minute-level materialized views** and reusable KQL serving functions.
- **Repeatable Azure setup** with Bicep or Terraform, followed by Fabric REST
  bootstrap and a separate database ingestor grant.
- **Two workload modes:** a finite job with four synthetic service contexts, or
  six instrumented AKS microservices with continuous traffic.

---

## Prerequisites

Prepare only the tools and access needed for your chosen path.

### Required Tooling

| Path | Tooling |
| --- | --- |
| Azure demonstration | Current Azure CLI, Python 3.10+, and either Bicep through `az bicep` or Terraform |
| Local collector debug | Python 3.10+, Docker, and Docker Compose |
| Optional AKS workload | Bicep or Terraform, Azure CLI, `kubectl`, `kubelogin`, and Helm |
| Optional Fabric apps | Node.js 24, npm, Azure CLI, and [Rayfin CLI with encrypted token storage](docs/deployment.md#rayfin-token-storage) |

Deployment scripts and the finite producer use the Python standard library.
The [validation workflow](.github/workflows/validate.yml) tests the scripts on
Python 3.10 and 3.15.3. Demo containers default to `python:3.15.3-slim`; only
the [AKS shop](docs/aks-demo.md) needs the locked OpenTelemetry packages.
The baseline Azure demonstration does **not** require Docker, Kubernetes,
or an image build. Include Node.js 24+ if deploying the Fabric Operations Agent.

### Azure and Fabric Access

- An Azure subscription with permission to create resources and required role
  assignments in a dedicated demo resource group.
- A Fabric tenant with an eligible active capacity or trial, workspace-creation
  permission, and permission to assign that capacity.
- A Fabric database administrator to grant the collector **ingestor** access.
  Azure resource permissions alone do not grant Fabric data access.
- For Grafana, an operator assigned Grafana access and its managed identity
  granted **Viewer on the dedicated Fabric workspace**.

Sign in before running live setup or query commands:

```shell
az login --tenant <tenant-id>
az account set --subscription <subscription-id>
az account show
```

See the deployment guides for provider registration, regional availability, and
service-principal tenant settings. Local debug and offline checks need no Azure
login.

### Configuration

Keep deployment-specific values in git-ignored private files:
`infra/main.local.bicepparam` for Bicep or
`infra/terraform/devenv.local.tfvars` for Terraform.
The bootstrap result belongs in `output/fabric.local.json`.

The optional apps read that result or these environment variables:

```shell
export KUSTO_CLUSTER_URI='https://<query-service-host>.kusto.fabric.microsoft.com'
export KUSTO_DATABASE='Observability'
```

Use the **query service URI**, not the ingestion URI. The cloud collectors use
managed identities, not client secrets. Do not commit credentials, deployment
output, or customer telemetry.

---

## Quick Start: Azure (recommended)

After signing in, run the guided Bicep deployment in Bash (Git Bash on Windows):

```bash
bash setup.sh --interactive
```

Choose each stage when prompted. Enter keeps the displayed setting, including
any environment override. By default, all stages except private Key Vault are
enabled, including AKS provisioning, demo execution and schema updates.

Setup reuses the selected Log Analytics workspace for platform diagnostics
and optional RUM, creating it only if missing. Azure Monitor mirroring includes
**all current and future tables** and defaults to **Fabric Workspace Identity**:
sign in as a user in the same tenant, without an SP profile or client secret.
**Service Principal** remains an explicit option. To omit mirroring, answer
`n` to all three `ENABLE_AZMON_*` prompts.

RTI AIOps and the Fabric agents use OpenTelemetry together with available
Azure Monitor tables. With catalog sync enabled, setup checks every ready
table and rescans the entire Log Analytics workspace after the selected stages
finish. Provision [accelerated OneLake shortcuts in the target KQL database](docs/deployment.md#use-the-existing-eventhouse)
separately. Missing shortcuts block sync once tables are ready. Empty discovery
or tables still syncing do not block app publishing or agent setup. If either persists, setup prints
[sync instructions](docs/deployment.md#create-the-mirrored-catalog).

Review the summary and type `yes` to deploy. Pressing Enter at the final
prompt cancels. See
[sign-in and permissions](docs/deployment.md#sign-in-and-check-permissions)
and [private Key Vault setup](docs/deployment.md#optional-private-key-vault).

For automation, [`setup.sh`](setup.sh) defaults to an offline plan; `--apply`
uses environment variables without prompting. `--check-permissions`, `--apply`
and confirmed interactive runs [install missing Azure CLI tools](docs/deployment.md#permission-checks)
for the selected stages in your active CLI profile. `--check-permissions`
then runs read-only Azure and Fabric checks without deploying.
After those checks, each deployment creates or reuses the Fabric workspace and
verifies Contributor access for
`AZURE_DEPLOYMENT_APP_ID` and Admin access for `FABRIC_ADMIN_PRINCIPAL_ID`
(an Entra user or group object ID). When `ENABLE_AZMON_CONNECTION=true`,
setup looks for a matching [Azure Monitor connection](docs/deployment.md#create-the-azure-monitor-connection)
before creating one and verifies or grants both principals **Owner**.
Leave `AZMON_CONNECTION_NAME` unset to reuse only, or supply a name to allow
creation if no match is visible. For a new workspace with `--apply`, use
the [new workspace example](docs/deployment.md#main-deployment-script):
the unattended defaults include AKS, demo execution, and integrations that require
existing Fabric tables and permissions. Setup creates or reuses a separate
demo resource group for the synthetic job and optional AKS cluster and verifies
Azure Contributor or Owner access there for the deployment app. The optional
[Event Hubs receiver](docs/deployment.md#event-hubs-receiver) uses the Fabric
workspace identity, discovered automatically. See the
[script configuration](docs/deployment.md#main-deployment-script) for variables,
permissions, and costs. The individual IaC templates still keep billable
switches off by default. Use one IaC owner per Azure resource.

### 1. Provision the foundation and bootstrap Fabric

Choose the [Bicep deployment guide](docs/deployment.md) or
[Terraform deployment guide](docs/terraform-deployment.md). Follow its order:

1. Create the collector identity and optionally Managed Grafana or a new capacity.
2. Bootstrap the dedicated Fabric workspace and the `Observability` Eventhouse
   with its default `Observability` KQL database.
3. Grant the collector identity database ingestor access.
4. Enable the cloud collector and bounded synthetic job.

> **Important:** A Fabric capacity UUID is not its Azure ARM resource ID.
> Collector client IDs and Grafana principal object IDs are also different
> identifiers. The guides show which value belongs in each step.

### 2. Run the synthetic job

For a manual deployment, use the resource group containing `DEMO_JOB_NAME`.
The main script uses `DEMO_RESOURCE_GROUP` and starts one execution when
`RUN_DEMO=true`. Choose `n` for `RUN_DEMO` to create the job without starting it.

```shell
az containerapp job start \
  --name "$DEMO_JOB_NAME" --resource-group "${DEMO_RESOURCE_GROUP:-$RESOURCE_GROUP}"
az containerapp job execution list \
  --name "$DEMO_JOB_NAME" --resource-group "${DEMO_RESOURCE_GROUP:-$RESOURCE_GROUP}" -o table
```

The manual job sends 60 requests, simulates an error every fifth request, and
exits. An isolated successful run produces **240 spans, 60 logs, and 120 metric
points**, with **60 root requests and 12 root errors**.
Collector acknowledgement is not proof of Fabric ingestion; verify rows using
[`fabric/queries.kql`](fabric/queries.kql) and save the run ID for correlation.

### 3. Open the dashboards

Configure the Grafana managed-identity data source and import
[`metrics.json`](grafana/metrics.json), [`logs.json`](grafana/logs.json), and
[`traces.json`](grafana/traces.json) using the Grafana import screen.
Optionally publish the three native Fabric dashboards with
[`scripts/deploy-fabric-dashboard.py`](scripts/deploy-fabric-dashboard.py), as
described in the deployment guide.

Use the [guided demonstration](docs/demo-guide.md) to explore a healthy request,
a simulated error, the rollups, and a correlated trace.

### 4. Add continuous traffic or apps (optional)

The [AKS workload demo](docs/aks-demo.md) supports Bicep and Terraform. It adds
six services, a load generator, and an in-cluster collector to keep dashboards
live. AKS records use environment `aks`; the finite job uses `demo`.

The [Fabric apps guide](docs/mock-apps.md) covers RTI On-Call and RTI AIOps.
RTI On-Call can use the local loopback API or a labeled snapshot. Configured
deployments query Eventhouse directly with the viewer's Entra identity.
RTI AIOps requires live sign-in for its roster. RTI On-Call's
authenticated alert backend separately creates live
Activator rules. Its current backend expects a KQL database named
`observability` in the app's workspace; follow the app-specific setup guidance
rather than assuming the baseline `Observability` name works unchanged.

The [Azure SRE Agent runbook](docs/sre-agent.md) stages a review-only hand-off
from RTI AIOps pages to an Azure SRE Agent, plus a Fabric Data Agent and
Operations Agent over the same KQL database. The main script selects Operations
Agent by default but leaves it stopped for portal review.

---

## Local Development

### 1. Inspect payloads without cloud access

From the repository root:

```shell
python3 demo/emit.py --dry-run
```

This prints one request's log, trace, and metric payloads without sending them.

### 2. Run the local collector with Docker

```shell
docker compose -f collector/compose.yaml up -d
curl --fail http://127.0.0.1:13133/
python3 demo/emit.py --endpoint http://127.0.0.1:4318 --count 12 --interval 0.2
docker compose -f collector/compose.yaml logs collector
docker compose -f collector/compose.yaml down
```

Ports are published on loopback only. This collector filters and transforms
synthetic telemetry and writes it to a **debug exporter**, not Fabric. The Azure
collector's internal endpoint cannot be called directly from a laptop.

### 3. Run RTI On-Call

With readable telemetry in Fabric and Azure CLI signed in:

```shell
cd apps
npm ci --ignore-scripts
npm ci --ignore-scripts --prefix rti-oncall/packages/functions
npm run api
```

In a separate terminal, from `apps/`, start the frontend:

```shell
npm run dev:rti-oncall    # http://localhost:5184
```

The read-only API listens on `127.0.0.1:8787`. RTI On-Call refreshes every 30 seconds
and falls back to a bundled snapshot, if available, when the API is unavailable.
Deployment, direct Eventhouse sign-in, Fabric SSO, and live alert authoring require the additional steps in
the [apps guide](docs/mock-apps.md).

---

## API Endpoints

The optional apps' local telemetry API is read-only and uses the operator's Azure
CLI sign-in. It is not a public or deployed Fabric API.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Local API health and configured database |
| `GET` | `/api/telemetry?minutes=60` | Services, dependencies, traces, logs, metrics, and on-call history |

Fabric workspace/item management uses the Fabric REST API through the bootstrap
scripts. RTI On-Call's `alertRules` function is a separate authenticated Fabric
Functions backend, not an endpoint on this local API.

---

## Telemetry Model

| Layer | Assets | Purpose |
| --- | --- | --- |
| Raw records | `OTELLogs`, `OTELTraces`, `OTELMetrics` | Detailed investigation, correlation, and metric samples; seven-day raw retention |
| Minute rollups | `Logs1m`, `Requests1m`, `Metrics1m` | Incrementally maintained log counts, root-request health, and metric summaries |
| Serving functions | `LogsOverview`, `RequestsOverview`, `MetricDurationOverview` | Time-bounded query contracts for consumers |

Only root spans count as requests; child spans do not inflate request totals.
Run IDs are kept in trace/log detail, not metric dimensions or rollups.
The demo emits `demo.requests` and `demo.request.duration`; the duration serving
function summarizes gauge samples, not request rate.

See [KQL and materialized views](docs/kql-and-materialized-views.md) for schema,
aggregation semantics, and retention policies.

---

## Technical Architecture Overview

The solution separates telemetry collection, storage, aggregation, and
consumption so each can evolve independently.

![Baseline architecture: Container Apps and optional AKS workloads send OTLP to internal collectors and Fabric Eventhouse; the optional browser RUM path is shown below.](docs/assets/architecture-azure.png)

The RUM architecture combines Azure Monitor and Fabric as one monitoring
solution. A browser sends telemetry to Application Insights, while AKS
simulates the customer backend. Mirror Azure Monitor makes the browser data
available alongside backend telemetry in the Eventhouse:

![Browser RUM: a browser sends telemetry to Application Insights and calls a simulated customer backend on AKS; Mirror Azure Monitor exposes browser data alongside backend telemetry in Fabric Eventhouse.](docs/assets/rum-real-world-architecture.png)

The [interactive diagram](docs/diagrams/rum-real-world.html) and
[editable specification](docs/diagrams/rum-real-world-mirrored.architecture.json)
show this design. Mirror Azure Monitor is in public preview and is not yet
deployed in the sample; the existing synthetic feed still uses Event Hubs and
an AKS bridge. The private demo needs an approved external network path, and
its synthetic-only queries and dashboard must be adapted for real users.

See the [RUM guide](docs/rum.md) for both the target and current paths.

### Main Components

- **Producers (`demo/`, `k8s/`)**: finite synthetic job or optional continuously
  instrumented AKS services.
- **Collectors (`collector/`, `k8s/otel-demo/`)**: OTLP receivers, demo-contract
  filtering, attribute transformation, batching, and Eventhouse export.
- **Azure infrastructure (`infra/`)**: identities, optional capacity, Grafana,
  collector/job hosting, platform diagnostics, and optional AKS.
- **Fabric bootstrap (`scripts/`)**: workspace, Eventhouse, database/schema,
  Grafana Viewer grant, and optional native dashboard publishing.
- **Browser RUM (`k8s/otel-demo/`, `fabric/rum-mirror.kql`)**: opt-in
  Application Insights browser telemetry with a staged Mirror Azure Monitor
  source. The currently deployed path uses Event Hubs and an AKS bridge; a
  native Eventhouse connection is an alternative. See the [RUM guide](docs/rum.md).
- **Analytics (`fabric/`)**: raw tables, materialized views, serving functions,
  and investigation queries.
- **Consumers (`grafana/`, `apps/`, `.github/skills/`)**: dashboards, optional
  observability/on-call apps, and schema-aware agent investigation.

### Why this design?

- Keeps **Azure provisioning**, **Fabric item management**, and **Kusto
  permissions/schema** separate and explicit.
- Reuses **one telemetry contract** across dashboards, apps, and AI agents.
- Demonstrates **secretless collector authentication** and bounded generation
  without requiring an application or cluster.
- Keeps continuous traffic, alerting, and additional consumers opt-in.

This is a reference sample, not a production observability platform. Internal
Container Apps ingress is not end-to-end private networking; export queues are
in-memory, and retries can duplicate records. The baseline creates no alert
rules. Optional RTI On-Call alert authoring can create real Activator Teams/email
actions, while its schedules, paging, and escalation workflows remain simulated.
Power BI, notebooks, OneLake, the data agent, and other consumers require
additional configuration.

See [architecture](docs/architecture.md),
[consumer options](docs/consume.md), and
[security and operations](docs/security-and-operations.md).
The [buffered OTLP ingestion option](docs/buffered-architecture.md) includes an
Event Hubs foundation, not a complete Eventstream ingestion pipeline. It is
separate from the optional browser RUM path above.
Generated illustrations are explanatory; the IaC, collector configuration, KQL,
and [editable diagrams](docs/diagrams/) define the technical contract.

---

## Project Structure

```text
fabric-rti-monitoring/
├── infra/
│   ├── main.bicep
│   ├── terraform/
│   ├── terraform-state/
│   └── optional/
├── collector/
├── demo/emit.py
├── k8s/otel-demo/
├── fabric/
│   ├── schema.kql
│   ├── queries.kql
│   └── dashboards/
├── grafana/
├── apps/
│   ├── telemetry/
│   ├── oncall/
│   ├── rti-aiops/
│   └── rti-oncall/
├── scripts/
├── tests/
├── .github/skills/
└── docs/
```

---

## Development Workflow

### Run tests and documentation checks

```shell
python3 -m unittest discover -s tests -v
python3 scripts/validate_repository.py
```

For the optional apps, after installing their dependencies:

```shell
cd apps
npm test
npm run typecheck
npm run build
```

### Infrastructure and collector checks

CI compiles Bicep, validates and tests mocked Terraform plans for both roots,
lints/renders the AKS Helm chart, validates all three collector configurations,
and runs collector smoke tests. For local commands and the separate **cloud
acceptance checklist**, see [validation](docs/validation.md).

Passing offline checks does not prove tenant permissions, service availability,
managed-identity ingestion, or dashboard rendering in your deployment.

---

## Troubleshooting

### Authentication or permission errors

```shell
az account show
az login --tenant <tenant-id>
az account set --subscription <subscription-id>
```

Check Azure RBAC and Fabric permissions separately. Verify the collector's
**client ID** is the database ingestor and Grafana's **principal object ID** is
the workspace Viewer. A broader Azure role does not fix missing Fabric access.

### No telemetry or empty dashboards

- Confirm the manual job completed or the optional AKS pods are running.
- Check collector console logs, capacity state, query URI, and database name.
- Query raw tables before diagnosing rollups; allow for ingestion delay.
- Select a time range containing the run and the correct environment/service.
- Import Grafana dashboards through the UI so `DS_FABRIC` is resolved.

### Local Docker startup issues

```shell
docker compose -f collector/compose.yaml logs collector
curl --fail http://127.0.0.1:13133/
```

Check that ports 4317, 4318, and 13133 are available. Local debug records appear
in collector logs, not in Fabric.

### App snapshots or Fabric sign-in

For automatic deployed updates, run `python3 scripts/configure-mock-live.py`
for RTI On-Call or add `--apps rti-aiops` for RTI AIOps. Rebuild and redeploy
the selected app, then select **Connect live data**. The viewer needs KQL
database read access and may need consent for the
delegated Azure Data Explorer permission. A snapshot label means the displayed
data is not live; `npm run snapshot -- 60` from `apps/` refreshes only the RTI On-Call fallback.
Use the generated `hostingUrl` and allow the Fabric and live-data sign-in popups.
Starting live Activator rules can send real notifications;
save them stopped if you only want to demonstrate authoring.

For teardown, follow the deployment guide: Azure resources and Fabric items are
managed separately. Stop optional continuous workloads and remove unused
billable resources after the demonstration.

---

## Contributing

1. Describe the scenario in an issue or pull request.
2. Update the implementation, documentation, and focused tests together.
3. Run the relevant checks and distinguish local results from cloud acceptance.
4. Open a pull request without credentials, tenant exports, or customer telemetry.

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and
[extending the sample](docs/extending.md).

## References

- [OpenTelemetry exporter for Fabric Eventhouse](https://learn.microsoft.com/en-us/azure/data-explorer/open-telemetry-connector)
- [Azure Managed Grafana managed-identity data sources](https://learn.microsoft.com/en-us/azure/managed-grafana/how-to-data-source-plugins-managed-identity)
- [Architecture asset sources and notices](docs/assets/README.md)

## License

Sample code is [MIT licensed](LICENSE). Third-party software and product assets
retain their respective licenses and usage terms in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
