# Azure SRE Agent integration (proposed design)

**Status: design only.** Nothing in this document is deployed by the sample
yet. It adapts the progressive Discovery, Basic, and Advanced journey of
[franmer2/Agent-SRE_Fabric](https://github.com/franmer2/Agent-SRE_Fabric/blob/main/docs/deployment.en.md)
to this repository's telemetry pipeline. Review the
[verification gates](#verification-gates-before-implementation) before any
implementation work.

## Why add Azure SRE Agent

The sample already exposes its telemetry to AI clients through MCP servers and
the [`otel-eventhouse-investigation`](../.github/skills/otel-eventhouse-investigation/SKILL.md)
skill (see [Consume the telemetry](consume.md)). Those clients answer questions
when asked. [Azure SRE Agent](https://learn.microsoft.com/azure/sre-agent/overview)
adds what an operator needs during an incident:

- **Incident intake**: Azure Monitor alerts, scheduled checks, and HTTP
  triggers start investigations without a person copying context.
- **Both halves of the system**: built-in Azure tools see the pipeline itself
  (Container Apps collector, Log Analytics diagnostics, AKS), while connectors
  read the workload telemetry in Eventhouse. Today no single consumer sees both.
- **Governance**: run modes, per-tool selection, and human approval for any
  write action.
- **Memory and notifications**: findings are kept with the thread and posted to
  Teams or Outlook.

## Architecture

![Proposed Azure SRE Agent integration: a synthetic telemetry job, AKS microservices and a browser send OpenTelemetry and RUM data through Azure Resources into the Fabric Eventhouse; built-in tools read Azure Resources, read-only connectors query the Eventhouse, alerts, a scheduled task and on-call page hand-offs start investigations, and a person approves any change. Numbered badges mark the Discovery, Basic and Advanced levels.](assets/sre-agent-architecture.svg)

The illustration is explanatory. The diagram below and its editable source,
[`diagrams/sre-agent-integration.mmd`](diagrams/sre-agent-integration.mmd),
define the design. Dashed components are proposed, and the colours show the
level that introduces them.

```mermaid
flowchart LR
  subgraph legend["Legend"]
    direction TB
    lgExisting["Existing in this sample"]
    lgDiscovery["Discovery · proposed"]
    lgBasic["Basic · proposed"]
    lgAdvanced["Advanced · proposed"]
  end

  subgraph people["People"]
    operator["On-call operator\nsre.azure.com chat · Teams"]
    approver["Approver\nApproves one exact plan"]
  end

  subgraph azure["Azure Resources"]
    collector["OpenTelemetry Collector\nContainer Apps · internal ingress"]
    aks["Optional AKS · otel-demo\nServices + in-cluster collector"]
    la["Log Analytics\nPlatform and collector diagnostics"]
    grafana["Azure Managed Grafana\nMCP endpoint /api/azure-mcp"]
    amalerts["Azure Monitor alert rules\nCollector restarts · exporter errors · AKS health"]
    actionid["Action identity\nNarrow write scope · approval only"]
  end

  subgraph fabric["Microsoft Fabric workspace"]
    eh[("Eventhouse · Observability\nOTEL raw tables · 1m views · serving functions")]
    activator["Activator rules\nRTI On-Call alerts"]
    fabricmcp["Fabric Core MCP\nWorkspace and item reads"]
    app["RTI AIOps Rayfin app\nSRE Agent page"]
    fn["Rayfin Functions backend\nHand-off and status writer"]
    invtable[("SreAgentInvestigations\nPage ↔ thread · status")]
  end

  subgraph sre["Azure SRE Agent · *.azuresre.ai"]
    agent["meta_agent\nRead-only by default · Review run mode"]
    uami["Agent user-assigned identity\nReader on RG · database Viewer"]
    builtin["Built-in tools\nAzure Monitor · Log Analytics · Resource Graph · AKS diagnostics"]
    investigator["Custom agent otel-investigator\nSkill workflow + 7 Kusto tools"]
    knowledge["Knowledge\notel-eventhouse-investigation · runbooks"]
    incident["Incident platform · Azure Monitor\nResponse plans by severity"]
    sched["Scheduled task\nTelemetry freshness · environment aks"]
    trigger["HTTP trigger\nthreads/write on the agent"]
    subgraph connectors["Connectors"]
      kusto["eventhouse-otel\nAzure Data Explorer · Azure MCP Kusto"]
      fabricsre["FabricSRE\nFabric Core MCP · read tools only"]
      code["Code access\nThis GitHub repository · read"]
      grafanamcp["grafana · fallback\nMCP Streamable HTTP · Viewer token"]
      notify["Teams · Outlook\nNotifications"]
    end
  end

  collector -->|"OTLP export · ingestor identity"| eh
  aks -->|"OTLP export"| eh
  collector -.->|"Diagnostics"| la
  grafana -->|"Grafana identity · Viewer"| eh
  eh -->|"KQL rules"| activator

  operator -->|"Ask"| agent
  uami -.-> builtin
  uami -.-> kusto
  agent --> builtin
  builtin -->|"Reader"| collector
  builtin -->|"Reader"| la
  builtin -->|"kubectl read"| aks
  agent --> kusto
  agent --> fabricsre
  agent --> code
  kusto -->|"Read-only KQL"| eh
  fabricsre --> fabricmcp

  agent --> investigator
  knowledge -.->|"Instructions"| investigator
  investigator --> kusto
  investigator --> grafanamcp
  grafanamcp --> grafana
  amalerts -->|"Alerts"| incident
  incident -->|"Start investigation"| agent
  sched -->|"Every 15 min"| agent
  agent -->|"Summaries"| notify
  notify --> operator

  activator -->|"Page created"| app
  app -->|"Investigate with SRE Agent"| fn
  fn -->|"Page context · ARM caller via secret or Logic App"| trigger
  trigger -->|"New thread"| agent
  fn -->|"Thread ID · user's Fabric token"| invtable
  invtable -->|"Read-only KQL · signed-in viewer"| app
  app -.->|"Deep link to thread"| agent
  agent -->|"Approval request"| approver
  approver -->|"Approve once"| actionid
  actionid -.->|"Approved change only"| aks

  classDef existing fill:#e6f3f0,stroke:#117865,color:#0b3d33
  classDef discovery fill:#eaf2fb,stroke:#0f6cbd,stroke-dasharray:5 4,color:#0f3a66
  classDef basic fill:#f2ecfa,stroke:#7a4fb5,stroke-dasharray:5 4,color:#3b2163
  classDef advanced fill:#fdf0e6,stroke:#ca5010,stroke-dasharray:5 4,color:#5c2406

  class lgExisting,collector,aks,la,grafana,eh,activator existing
  class lgDiscovery,agent,uami,builtin,kusto,fabricsre,fabricmcp,code discovery
  class lgBasic,investigator,knowledge,incident,sched,amalerts,grafanamcp,notify basic
  class lgAdvanced,app,fn,invtable,trigger,actionid advanced
```

The ingestion path does not change. The agent never calls the collector's
internal OTLP ingress and never uses the collector's ingestor identity.

## Progression levels

| Capability | Discovery | Basic | Advanced |
| --- | :---: | :---: | :---: |
| Agent with built-in Azure tools over the demo resource group | Yes | Yes | Yes |
| `eventhouse-otel` read-only telemetry connector | Yes | Yes | Yes |
| `FabricSRE` Fabric Core MCP read tools | Yes | Yes | Yes |
| Code access to this repository | Optional | Yes | Yes |
| Versioned agent YAML, `otel-investigator` custom agent, and Kusto tools | No | Yes | Yes |
| Azure Monitor incident platform, alert rules, and response plans | No | Yes | Yes |
| Freshness scheduled task and Teams notifications | No | Yes | Yes |
| Page hand-off from RTI AIOps through the HTTP trigger | No | No | Yes |
| `SreAgentInvestigations` table and a live SRE Agent page | No | No | Yes |
| Approved corrective actions through a separate identity | No | No | Optional |

**Discovery** needs no repository change: create the agent at
<https://sre.azure.com>, add the demo resource group, connect `eventhouse-otel`
and `FabricSRE` with read tools only, and ask questions.
**Basic** adds configuration as code and incident intake.
**Advanced** connects RTI On-Call pages to investigations.

### Differences from the reference

The reference targets Fabric tenant administration: tenant inventory through a
custom Fabric Admin MCP service, capacity units from Capacity Metrics, and a
Lakehouse with 60 days of history. This sample targets workload telemetry, so:

- The `FabricSRE` Fabric Core connector is reused unchanged for workspace and
  item context.
- The Fabric Admin MCP Container App and the `Fabric Administration` Lakehouse
  are not needed. Eventhouse already holds the raw tables, rollups, and serving
  functions the agent queries.
- The reference Live Report role is filled by the existing Grafana and Fabric
  dashboards, and by the RTI AIOps SRE Agent page.
- Capacity consumption can be added later by following the reference's Basic
  level if capacity health becomes in scope.

## Identities

| Identity | New | Grants | Never grant |
| --- | --- | --- | --- |
| Agent user-assigned identity | Yes | Reader, Monitoring Reader, and Log Analytics Reader on the demo resource group; `viewers` on the KQL database | Ingestor, database admin, Contributor |
| Collector identity | No | Database ingestor only, unchanged | Do not reuse it for the agent |
| Grafana system identity | No | Workspace Viewer, unchanged | Editor rights for agent use |
| Trigger caller (Advanced) | Yes | `Microsoft.App/agents/threads/write` on the agent only | Any other Azure role |
| RTI AIOps users (Advanced) | No | Table Ingestor on `SreAgentInvestigations`, as for `OnCallRoster` | Database admin |
| Action identity (Advanced, optional) | Yes | Narrow write scope, for example the `otel-demo` namespace | Any use without an approved plan |

Grant database read access with the agent identity's client ID:

```kusto
.add database Observability viewers ('aadapp=<agent-identity-client-id>;<tenant-id>') 'Azure SRE Agent (read-only)'
```

Fabric Core MCP visibility depends on the calling identity's Fabric
permissions, as the reference explains. Workspace Viewer should be enough to
read this workspace's items; do not grant capacity administrator to complete an
inventory.

## Connectors

| Name | Type | Target | Authentication | Tools |
| --- | --- | --- | --- | --- |
| `eventhouse-otel` | Azure Data Explorer (Azure MCP Kusto) | Eventhouse query URI and database `Observability` | Agent identity | Query, table list, table schema |
| `FabricSRE` | MCP | Approved Fabric Core MCP endpoint | As approved for the tenant | Workspace and item read tools only |
| `grafana` (fallback) | MCP, Streamable HTTP | `https://<grafana-endpoint>/api/azure-mcp` | Bearer token for a Grafana Viewer service account | `amgmcp_kusto_query`, `amgmcp_dashboard_search`, `amgmcp_alert_list` |
| Code access | GitHub | This repository | OAuth | Read |
| Teams, Outlook | Notification | On-call channel or mailbox | OAuth with an identity broker | Post summary |

Use the Grafana connector only if `eventhouse-otel` cannot reach the Fabric
query URI. It queries through the Grafana data source and its identity.
Keep the agent under the 80-tool limit by selecting tools explicitly.

## Agent configuration (Basic)

Store a sanitized export beside the other consumers, for example
`sre-agent/meta-agent.yaml`, using the reference's format:

```yaml
api_version: azuresre.ai/v1
kind: AgentConfiguration
metadata:
  name: meta_agent
spec:
  name: meta_agent
  agent_type: Autonomous
  system_prompt: |
    You investigate the OpenTelemetry sample stored in the Observability
    Eventhouse and the Azure pipeline that feeds it. Follow the
    otel-eventhouse-investigation workflow: freshness, overview, hotspots,
    dependencies, trace drill-down, report. Bound every query by time and
    row count, and never run management commands. The telemetry is
    synthetic; never present it as production evidence.
    Start with the conclusion, the time window, and data freshness. Separate
    observations, hypotheses, and recommendations.
    You are read-only by default. Propose a change only as an exact plan
    naming the resource, current state, target state, impact, rollback, a
    unique ID, and an expiry. Act only after explicit approval of that plan.
  mcp_tools:
    - eventhouse-otel/*
    - FabricSRE_list_workspaces
    - FabricSRE_list_items
    - FabricSRE_get_item
```

Validate the field names against a portal export before committing; the
format above follows the reference repository and is not yet verified here.

Register the seven skill recipes as reusable
[Kusto tools](https://learn.microsoft.com/azure/sre-agent/kusto-tools):
`OtelFreshness`, `RequestsOverview`, `ErrorHotspots`, `ServiceDependencies`,
`SlowestRoots`, `TraceWaterfall`, and `TraceLogs`. Upload the skill and the
troubleshooting table in [security and operations](security-and-operations.md)
as knowledge.

Incident intake and checks:

- **Azure Monitor** is the incident platform. Only one platform can be active.
  The baseline creates no alert rules, so Basic adds a small opt-in set:
  collector replica restarts, exporter failures in Log Analytics, and AKS node
  health.
- **Response plans**: Sev0 to Sev2 investigate in Review run mode; Sev3 and
  Sev4 gather information only.
- **Scheduled task**: every 15 minutes, run `OtelFreshness` for environment
  `aks` only while the cluster runs. The finite `demo` job stops by design and
  must not raise freshness alerts.

## On-call hand-off (Advanced)

1. An Activator rule creates an RTI On-Call page, as today.
2. The operator selects **Investigate with SRE Agent** on the page.
3. The RTI AIOps Functions backend calls the agent's
   [HTTP trigger](https://learn.microsoft.com/azure/sre-agent/http-triggers)
   with the page ID, service, time window, rule name, and sample trace IDs. It
   sends no tokens or personal data. The backend currently receives only the
   signed-in user's Fabric token, and the trigger requires an Azure Resource
   Manager token. Either store a dedicated trigger caller's credential as a
   Rayfin secret, or call a Logic App bridge whose managed identity calls the
   trigger.
4. The backend records the returned thread ID in `SreAgentInvestigations` with
   the user's Fabric token, as it does for `OnCallRoster`.
5. The agent investigates, posts a summary to Teams, and requests approval for
   any change.
6. The SRE Agent page lists investigations with the signed-in viewer's
   read-only Eventhouse access and links to each thread.

Proposed table:

```kusto
.create-merge table SreAgentInvestigations (PageId:long, ThreadId:string, Trigger:string, Status:string, Summary:string, UpdatedAt:datetime, UpdatedBy:string)
```

## Guardrails

- Read-only by default, in Review run mode.
- Every write requires explicit approval of one exact plan. An ambiguous or
  expired approval is not consent. Revalidate state, act once, and verify.
- Separate read and action identities. The collector identity is never reused.
- Time-bounded, row-limited KQL only; no management commands.
- Report missing data, 401 and 403 errors, and retention limits explicitly.
  Absent telemetry is not a healthy signal.
- Keep IDs, tokens, and endpoints out of committed configuration.
- Allow outbound access to `*.azuresre.ai`. Azure SRE Agent is billed
  separately from this sample; review its pricing before enabling scheduled
  tasks.

## Verification gates before implementation

1. **Eventhouse connector**: confirm that the Azure Data Explorer connector
   accepts the Fabric query URI
   (`https://<host>.kusto.fabric.microsoft.com/Observability`) with the agent
   identity, then ask the agent to list the tables. The documented URL format
   shows `kusto.windows.net` clusters. If it fails, use the Grafana fallback.
2. **Fabric Core MCP**: obtain an approved endpoint and authentication method,
   as the reference requires.
3. **HTTP trigger**: confirm the API version, the role that grants
   `Microsoft.App/agents/threads/write`, how investigation status can be read
   back after the initial thread ID, and whether the trigger caller uses a
   Rayfin secret or a Logic App bridge.
4. **Region and scope**: confirm Azure SRE Agent availability in the target
   region and which resource groups it manages.
5. **Notifications**: confirm Teams or Outlook consent for the on-call channel.

## Mockup

The standalone RTI AIOps app has a static **SRE Agent** page at `#/sre-agent`
([`SreAgent.tsx`](../apps/rti-aiops/packages/frontend/src/views/SreAgent.tsx)).
It shows the Advanced experience: investigations, agent steps, findings, an
approval request, connector plan, and guardrails. It sends no requests, and
every investigation and value on it is fictional.
