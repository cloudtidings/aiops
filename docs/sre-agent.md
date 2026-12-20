# Azure SRE Agent, Data Agent and Operations Agent for RTI AIOps

This is the operator runbook for the **Advanced** level of the
[franmer2/Agent-SRE_Fabric](https://github.com/franmer2/Agent-SRE_Fabric/blob/main/docs/deployment.en.md)
progression, adapted to this repository. The code, KQL, prompts, setup script
and tests are in the repository. **Nothing is deployed by the repository.** Every
cloud step below is run by an operator, and the setup script is a dry run until
you add `--apply`.

The integration is **review only**. An operator selects **Investigate with SRE
Agent** on a monitoring page, a Review-mode HTTP trigger starts one read-only
investigation thread, and the agent reports to a person. Nothing in this design
restarts, scales, rolls back, approves or deletes anything, and no stage enables
an action. Automatic remediation is out of scope.

| Piece | Name | Where it is configured |
| --- | --- | --- |
| Fabric workspace | `AIops Workspace` | Existing |
| Eventhouse and KQL database | `AIops` and `AIops` | Existing; [`fabric/sre-agent.kql`](../fabric/sre-agent.kql) adds the ledger and read-only functions |
| App | `rti-aiops-app` ([`apps/rti-aiops`](../apps/rti-aiops)) | Rayfin: gated button on the page detail, live **SRE Agent** page, `sreAgent` function |
| Azure resource group | `rg-aiops` | Azure |
| Azure SRE Agent | `sre-aiops` | Azure portal (<https://sre.azure.com>) plus reviewed commands |
| Fabric Data Agent | `aiops-dataagent` | [`scripts/setup-sre-agent.py`](../scripts/setup-sre-agent.py) |
| Fabric Operations Agent | `aiops-opsagent` | Same script, then a portal gate |

Every name is an input. Defaults match the table; override them with the script
flags `--workspace`, `--eventhouse`, `--database`, `--app`, `--resource-group`,
`--sre-agent`, `--data-agent` and `--ops-agent`.

## Architecture

![Azure SRE Agent integration illustration: a synthetic telemetry job, AKS microservices and a browser send OpenTelemetry and RUM data through Azure Resources into the Fabric Eventhouse; built-in tools read Azure Resources, read-only connectors query the Eventhouse, and page hand-offs start investigations. Numbered badges mark the Discovery, Basic and Advanced levels.](assets/sre-agent-architecture.svg)

The illustration is the original explanatory picture of the full progression,
and its "proposed" wording predates this implementation. The diagram below,
whose editable source is
[`diagrams/sre-agent-integration.mmd`](diagrams/sre-agent-integration.mmd), is
authoritative for what the repository implements. Remediation parts of the
illustration are not implemented.

```mermaid
flowchart LR
  subgraph legend["Legend"]
    direction TB
    lgExisting["Existing in this sample"]
    lgStaged["Staged by setup-sre-agent.py · dry run first"]
    lgPortal["Portal or role administrator gate"]
  end

  subgraph people["People"]
    operator["Operator\nRTI AIOps page · sre.azure.com"]
  end

  subgraph sources["Telemetry sources"]
    otel["OpenTelemetry\nOTELLogs · OTELTraces"]
    azmon["Azure Monitor\nAppTraces · AppRequests · ContainerLogV2"]
  end

  subgraph fabric["Microsoft Fabric · AIops Workspace"]
    eh[("Eventhouse and KQL database · AIops\nAiopsLogs · AiopsRequests contract")]
    activator["Activator rules\nMonitoring pages"]
    app["RTI AIOps app · rti-aiops-app\nPage detail · SRE Agent page"]
    fn["Rayfin Functions · sreAgent\nOperator check · validation · one POST"]
    secrets["Rayfin managed secrets\nCaller and ledger credentials"]
    ledger[("SreAgentInvestigations\nAppend-only ledger · 90 days")]
    tools["SreAgent functions\nBounded read-only KQL"]
    dataagent["Data Agent · aiops-dataagent\nDraft bound to the KQL database"]
    opsagent["Operations Agent · aiops-opsagent\nStopped · no actions · playbook in portal"]
  end

  subgraph sre["Azure SRE Agent · sre-aiops · rg-aiops"]
    trigger["HTTP trigger · Review mode\nOne thread per page"]
    agent["Agent · read-only tools\nReview run mode"]
    connector["Eventhouse connector\nDatabase Viewer only"]
    builtin["Built-in Azure tools\nReader on the resource group"]
  end

  otel -->|"OTLP"| eh
  azmon -->|"Mirror or exporter"| eh
  eh -->|"KQL rules"| activator
  activator -->|"Page created"| app
  operator -->|"Investigate with SRE Agent"| app
  app -->|"Validated page context · session token"| fn
  secrets -.-> fn
  fn -->|"ARM token · POST once"| trigger
  trigger -->|"202 · threadId"| fn
  fn -->|"Append status · ledger identity"| ledger
  fn -->|"azuresre.dev token · GET thread"| agent
  ledger -->|"Read-only KQL · signed-in viewer"| app
  app -.->|"Deep link"| agent

  trigger --> agent
  agent --> connector
  connector -->|"Read-only KQL"| tools
  tools --> eh
  agent --> builtin
  dataagent --> tools
  opsagent -->|"OpsAgentIncidentBins"| tools
  operator -->|"Ask"| dataagent
  agent -->|"Report · no changes"| operator
  opsagent -.->|"Message destination · portal"| operator

  classDef existing fill:#e6f3f0,stroke:#117865,color:#0b3d33
  classDef staged fill:#fdf0e6,stroke:#ca5010,color:#5c2406
  classDef portal fill:#f2ecfa,stroke:#7a4fb5,stroke-dasharray:5 4,color:#3b2163

  class lgExisting,otel,azmon,eh,activator,app existing
  class lgStaged,fn,ledger,tools,dataagent,opsagent staged
  class lgPortal,trigger,agent,connector,builtin,secrets portal
```

## Prerequisites

- **Telemetry contract.** The monitoring profile in
  [RTI AIOps monitoring](aiops-monitoring.md) installs `AiopsLogs(lookback)`
  (Timestamp, Source, Service, SeverityNumber, Body, TraceID, SpanID) and
  `AiopsRequests(lookback)` (Timestamp, Source, Service, DurationMs, Failed,
  TraceID, SpanID). Every function and prompt here is built on that contract, so
  the agents see OpenTelemetry, Application Insights and Container Insights
  alike and name the `Source` of each finding. The KQL stage refuses to run
  until both functions exist with those columns.
- **Contact and delivery testing** for Activator rules, and the app's
  `VITE_AIOPS_SOURCES=combined` opt-in for browser telemetry, belong to that
  guide. Follow its delivery test before relying on pages to start an
  investigation.
- **Tools.** Python 3.10+, Node 24+, Azure CLI signed in as the right user, and
  the Rayfin CLI (`npx @microsoft/rayfin-cli@2.1.0`). Fabric capacity and tenant
  settings for Data Agent and Operations Agent (a preview item) are a tenant
  administrator decision; check the Fabric documentation for the current
  prerequisites.
- An Azure subscription, permission to create the agent and role definitions in
  `rg-aiops`, and an Entra administrator who can register two applications.

## Permission and cost boundaries

| Identity | Grants | Never grant |
| --- | --- | --- |
| Agent user-assigned identity (new) | `Reader`, `Monitoring Reader`, `Log Analytics Reader` on `rg-aiops`; database **Viewer** on the `AIops` KQL database | Ingestor, admin, Contributor |
| Trigger caller application (new, secret only in Rayfin) | Custom role `RTI AIOps SRE trigger caller` (`Microsoft.App/agents/threads/write`) and `SRE Agent Reader` on the agent resource | `SRE Agent User` or `SRE Agent Administrator` (they can approve), Contributor, Owner |
| Ledger application (new, secret only in Rayfin) | **Table ingestor** on `SreAgentInvestigations` plus database **Viewer** | Database admin. Viewer can read the whole database, so keep its secret in Rayfin only |
| Operators | Existing live connection (database Viewer) so the browser can read the ledger; listed in `SRE_OPERATORS` | Admin or ingestor on telemetry tables |
| Collector identity (existing) | Database ingestor, unchanged | Do not reuse it for any agent |
| Operations Agent creator | A signed-in user (delegated). Service principals and managed identities cannot create it | Shared or break-glass accounts |

Boundaries enforced in code:

- The browser never holds a trigger token. The Rayfin function authorizes the
  signed-in operator by exact email or `@domain` suffix, validates the request
  against an allow-list, and calls the trigger once.
- The agent receives only a bounded context: page id and time, one service, one
  rule id, a signal and level from fixed lists, a time window of at most 24
  hours, and at most five trace ids. No tokens, personal data, user text, raw
  logs, rule messages, titles or URLs are sent.
- Each page maps to one investigation. A stored thread is returned instead of
  starting another. The function also enforces a per-hour budget
  (`SRE_MAX_INVESTIGATIONS_PER_HOUR`, default 20, range 1 to 200).
- Every Kusto function the agents use is time and row bounded, truncates log
  bodies and runs no management command.

Costs, none of which this repository turns on by itself:

- **Azure SRE Agent** is billed separately from Fabric and from this sample.
  Review its pricing before enabling the trigger. Each investigation uses agent
  capacity, which is why the hourly budget exists. Do not add scheduled tasks or
  response plans without a cost review.
- **Data Agent and Operations Agent** use the Fabric capacity of the workspace.
  The Operations Agent is created **stopped** and does nothing until a person
  starts it. Starting it runs its playbook on a schedule.
- **Eventhouse** storage and query load: the ledger keeps 90 days, and the
  functions bound every scan.
- Allow outbound access to `*.azuresre.ai` and `*.sre.azure.com` from the Rayfin
  function host if your network restricts egress.

## Setup, in order

Run every stage once as a dry run first (the default, offline), then with
`--apply` where allowed. Stages are idempotent and refuse to overwrite items they
did not create unless `--adopt` is given.

```powershell
python scripts\setup-sre-agent.py                 # plan and offline consistency checks
python scripts\setup-sre-agent.py --stage smoke   # same checks, no network
```

The plan checks that the KQL ledger matches the Functions contract column by
column, that the Rayfin secret names match the code, that every prompt carries
the same version, and that the generated definitions are review only.

### 1. Azure resources and roles (operator, reviewed commands)

```powershell
python scripts\setup-sre-agent.py --stage azure
```

This prints the commands and a custom role definition. It runs none of them and
never creates a credential. In order:

1. Create the agent `sre-aiops` in `rg-aiops` at <https://sre.azure.com>, attach
   a user-assigned identity, and set the default run mode to **Review**. The
   documented agent-creation schema is not used by the script, so this is a
   portal gate.
2. Give that identity `Reader`, `Monitoring Reader` and `Log Analytics Reader`
   on `rg-aiops`.
3. Discover whether `Microsoft.App/agents/threads/write` is an action or a data
   action (`az provider operation show --namespace Microsoft.App`), then create
   the custom role. Pass `--threads-write-kind dataAction` if it is a data
   action.
4. Register two Entra applications: the **trigger caller** and the **ledger
   writer**. Create each client secret yourself. Assign the caller the custom
   role and `SRE Agent Reader` on the agent. Verify that role name exists in your
   tenant first. Do not assign `SRE Agent User`.

### 2. Eventhouse schema and grants (database admin)

```powershell
python scripts\setup-sre-agent.py --stage kql --apply
python scripts\setup-sre-agent.py --stage grants --apply `
  --tenant-id <tenant-id> --ledger-client-id <ledger-app-client-id> `
  --agent-identity-client-id <agent-identity-client-id>
```

`kql` installs [`fabric/sre-agent.kql`](../fabric/sre-agent.kql) after confirming
the monitoring contract. It creates the `SreAgentInvestigations` table, a 90 day
retention policy and ten functions, and then verifies that the table matches the
contract exactly, with no extra columns. `grants` runs three reviewed commands: ledger
writer as table ingestor, ledger writer as database viewer, agent identity as
database viewer. The ids are not secrets, but they are not committed; pass them
as flags or as `SRE_TENANT_ID`, `SRE_LEDGER_CLIENT_ID` and
`SRE_AGENT_IDENTITY_CLIENT_ID`. Service principals need the Fabric tenant setting
that allows them to use Fabric APIs and Kusto before the grants can work.

### 3. Azure SRE Agent portal configuration (portal gate)

Files are under [`scripts/sre-agent-config`](../scripts/sre-agent-config) and
each starts with a `prompt-version` comment that the script checks.

1. **Connector.** Add the Azure Data Explorer connector for the Eventhouse query
   URI and database `AIops`, authenticated as the agent identity. The documented
   examples use `kusto.windows.net`; confirm that the Fabric query URI is
   accepted, and ask the agent to list the functions. If it is not, use the
   Grafana fallback from the reference, which this repository does not configure.
2. **Instructions.** Paste [`sre-agent-instructions.md`](../scripts/sre-agent-config/sre-agent-instructions.md).
3. **Kusto tools.** Create the tools in
   [`agent-config.json`](../scripts/sre-agent-config/agent-config.json)
   (`kustoTools`). Select only those tools to stay under the tool limit.
4. **HTTP trigger.** Create a trigger named `rti-aiops-page`, set its autonomy to
   **Review** (the default is autonomous), assign the default agent, and paste
   [`trigger-prompt.md`](../scripts/sre-agent-config/trigger-prompt.md). Copy the
   trigger URL for the next stage. It looks like
   `https://<agent>.azuresre.ai/api/v1/httptriggers/trigger/<id>`. The
   [trigger API reference](https://learn.microsoft.com/azure/sre-agent/http-triggers)
   lists a create endpoint, but its request schema is unpublished, so the script
   does not call it.
5. **Notifications.** Teams or Outlook consent is a separate approval. Skip it
   until the destination is approved.

### 4. Rayfin app and secrets

Build, test and deploy as for the rest of the app
(see [Fabric apps](mock-apps.md)), then set the secrets with the printed commands.
Secrets can be set only for an item that is already deployed. The CLI prompts with
a masked input; `--stdin` and `--env-file` also work. Never pass a value on the
command line.

```powershell
npm --prefix apps/rti-aiops/packages/functions test
cd apps\rti-aiops\packages\frontend; npm run typecheck; npm run build; npm test; cd ..\..\..\..
cd apps\rti-aiops
npx @microsoft/rayfin-cli@2.1.0 up functions deploy
cd ..\..
python scripts\setup-sre-agent.py --stage secrets     # prints the commands, never values
```

| Secret | Required | Value |
| --- | :---: | --- |
| `SRE_TENANT_ID` | Yes | Tenant that issues the caller and ledger tokens |
| `SRE_CALLER_CLIENT_ID`, `SRE_CALLER_CLIENT_SECRET` | Yes | Trigger caller application |
| `SRE_TRIGGER_URL` | Yes | Review-mode trigger URL. The host must be `*.azuresre.ai` or `*.sre.azure.com`, the path `/api/v1/httptriggers/trigger/<id>`, with no query, user info or port |
| `SRE_OPERATORS` | Yes | Comma separated emails or `@domain` suffixes allowed to investigate |
| `SRE_LEDGER_CLIENT_ID`, `SRE_LEDGER_CLIENT_SECRET` | Yes | Ledger writer application |
| `AIOPS_KQL_QUERY_URI` | Yes | Eventhouse query URI (`*.kusto.fabric.microsoft.com`) |
| `AIOPS_KQL_DATABASE` | Yes | KQL database name, `AIops` |
| `SRE_TRIGGER_TOKEN_SCOPE` | No | `https://management.azure.com/.default` (default) or the SRE Agent application scope |
| `SRE_THREAD_LINK_TEMPLATE` | No | Portal link containing `{threadId}` once, on an SRE Agent host. Without it the page shows the thread id and no link |
| `SRE_MAX_INVESTIGATIONS_PER_HOUR` | No | 1 to 200, default 20 |
| `AIOPS_DATA_AGENT_NAME`, `AIOPS_OPS_AGENT_NAME` | No | Item names for the page links; defaults `aiops-dataagent` and `aiops-opsagent` |

The names are declared in
[`rayfin.yml`](../apps/rti-aiops/rayfin/rayfin.yml) with no values. The function
may cache a secret for a few minutes after you change it. With any required
secret missing, the function reports `not_configured` with the names only, and
the app shows the setup state and keeps the command disabled. There is no
unauthenticated or demo fallback.

The alert panel no longer assumes a database name: it reads `AIOPS_KQL_DATABASE`,
or else uses the only KQL database in the workspace, and fails with an explicit
error if there are several.

### 5. Data Agent

```powershell
python scripts\setup-sre-agent.py --stage data-agent            # offline preview
python scripts\setup-sre-agent.py --stage data-agent --apply    # draft only
```

Creates or updates `aiops-dataagent` with the documented definition parts
(`data_agent.json`, `stage_config.json`, a `kusto` data source bound to the
`AIops` KQL database item, and few-shot examples), reads the definition back and
checks the data source binding, instructions and examples. It selects only the
`SreAgent*` functions and the two contract functions as data. Publishing is a
separate decision: add `--publish` after you have tried the draft. If Fabric
rejects the definition, retry with `--schema-style version`, and compare with an
export of the item from the portal. The selected-element shape follows the
published schema but is not verified here, so confirm the selected functions in
the portal, or use `--no-elements` and select them there. A warning is printed if
Fabric drops them.

### 6. Operations Agent

```powershell
az login                                                        # as a user, not a service principal
$env:AIOPS_OPS_RECIPIENT = '<user principal name>'              # or AIOPS_OPS_TEAMS_TEAM_ID and AIOPS_OPS_TEAMS_CHANNEL_ID
python scripts\setup-sre-agent.py --stage ops-agent --apply
```

Creates `aiops-opsagent` with `Configurations.json`: the versioned instructions,
the KQL database as a `KustoDatabase` knowledge source, **no actions**, an empty
playbook, `shouldRun` false, and the message destination from the environment (not
committed). The script refuses a service principal or managed identity token,
refuses to change a running agent, and keeps a playbook or destination already set
in the portal. If Fabric reports a different definition part name, pass
`--ops-part`.

**Portal gate.** The definition API can save the instructions while the live
bindings read back as placeholders, and a playbook generated from instructions
alone can fail. Open the agent's **Build** page, confirm the KQL database as the
knowledge source, let the playbook generate from `OpsAgentIncidentBins` (its output
columns are the alert fields), review the thresholds (start with the
proof-of-concept threshold, then switch back), **Save**, and only then **Start**.
Starting is a human decision that this script never makes.

### 7. Smoke checks

```powershell
python scripts\setup-sre-agent.py --stage smoke --live          # read-only, needs sign-in
```

Offline checks plus the live monitoring contract, the exact ledger schema, the
functions, source freshness (silent sources are warnings; absent data is not a
healthy signal) and whether both agents exist. Then check by hand:

1. In the Eventhouse, run `SreAgentFreshness(15m)` and
   `SreAgentInvestigationsEffective() | take 5`.
2. In the app, open **SRE Agent**. Expect: configured, ledger ready, the agent host,
   and your Data Agent and Operations Agent links as found or missing.
3. On a test monitoring page, select **Investigate with SRE Agent**. Expect the
   state **Accepted**, a thread id and, with a link template, a deep link. Refresh
   the page and confirm the same investigation is still attached, and that a second
   click does not start another thread.
4. In the SRE Agent portal, confirm the thread ran in Review mode and made no
   change. Use **Refresh status** in the app to see Running, Completed or Failed.
5. Ask the Data Agent, "Is telemetry still arriving from every source?" and expect
   it to call `SreAgentFreshness`.
6. To test a failure, disable the trigger in the portal (it returns 404) and
   confirm the app reports a rejected request without retrying.

## What operators see

The **Investigate with SRE Agent** command on a monitor page stays disabled, with
the reason on the page, until the function is configured, the signed-in user is an
operator and the ledger is ready. The card on the page shows the setup state
(sign in, unconfigured with the missing secret names, not an operator, ledger
missing or mismatched). Other page types have no command. **SRE Agent** in the
navigation lists investigations read as the signed-in viewer, with loading,
empty, unconfigured and error states, and opens an investigation with the deep
link `#/sre-agent/<id>`. **Refresh from agent** reads the thread state.

| State | Meaning |
| --- | --- |
| **Requested** | The request was recorded and the trigger is being called. After two minutes with no result it counts as stale |
| **Accepted** | The trigger returned HTTP 202 with `success` true and a thread id. **This is not completion.** The agent may still be working |
| **Running**, **Completed**, **Failed** | Observed by reading the thread with a separate `https://azuresre.dev` token, only when the response is recognized |
| **Unrecognized** | The thread exists but its response schema differs from what the parser knows. The page shows the top-level field names to help diagnose drift |
| **Rejected** | The trigger definitely did not start a thread: an explicit refusal (HTTP 400, 401, 403, 404, 405, 415, 422 or 429, a redirect, or `success` false) or no token could be obtained. A new attempt is allowed |
| **Ambiguous** | A timeout, network error, 5xx or malformed 202: the agent may have started a thread. **The POST is never retried automatically.** A new attempt needs an operator confirmation, after checking the SRE Agent trigger executions, or the operator can link the thread they found |

Failure paths are explicit: `started_unrecorded` means the agent accepted the
request but the ledger write failed (the thread id is shown so it is not lost),
and a ledger failure before the POST fails closed so no thread starts without a
record. Duplicate protection uses a deterministic investigation id per page and a
read-after-write nonce check, so two operators clicking together start one thread.

Error codes from the function:

| Code | Meaning and action |
| --- | --- |
| `not_configured` | Secrets are missing. The names are listed; set them |
| `forbidden` | The signed-in user is not in `SRE_OPERATORS` |
| `invalid_request` | The context failed validation, for example a missing service or an over-long window |
| `ledger_unavailable` | Kusto rejected or could not be reached; check the ledger grants and the query URI |
| `ledger_schema` | The table is missing or differs from the contract; run the `kql` stage |
| `in_progress` | Another request for this page is in flight |
| `confirm_required` | The previous attempt's outcome is unknown; check the agent, then confirm |
| `rate_limited` | The hourly investigation budget is used |
| `not_found` | No such investigation, or the thread is gone |
| `agent_unavailable` | The agent could not be reached |

## The ledger and its limits

`SreAgentInvestigations` is append-only. Each row is a full snapshot of one
attempt. Readers take the newest row per attempt, so a status change is a new row
and history is kept for 90 days. Columns, in the order the function and
`.append` require: `InvestigationId`, `Attempt`, `PageId`, `PageTriggeredAt`,
`Service`, `RuleId`, `Signal`, `Level`, `WindowStart`, `WindowEnd`, `TraceIds`,
`ThreadId`, `Status`, `Detail`, `Trigger`, `RequestedBy`, `AgentHost`,
`ContractVersion`, `Nonce`, `UpdatedAt`. `RequestedBy` is a salted hash, not an
address. The function does not assume that the Fabric token Rayfin issues to it is
accepted by Kusto, so it writes and reads the ledger as a separate ledger
application.

Known limits to review before production use:

- **The server cannot attest the page.** Pages are computed in the browser from
  telemetry. The function validates structure, bounds and the operator, not that a
  page truly fired, so an authorized operator can investigate a context of their
  choosing within those bounds. Review-only mode and the budget bound the effect.
- The function's identity claim has no tenant id, so the tenant check is limited
  to the operator allow-list and the Rayfin session.
- Agent responses are not trusted: thread ids and links are re-validated, and a
  link is built only from a validated template on an SRE Agent host.

## Prompts and versions

All prompts start with `prompt-version: v1` and the generated definitions end with
`Prompt version: v1`, so a portal copy can be compared. To change a prompt, edit
the file, change the version in the files and in `PROMPT_VERSION` in
[`setup-sre-agent.py`](../scripts/setup-sre-agent.py) together (the tests fail on
a mismatch), run the stages again, and paste the portal-owned prompts again.

## Rollback

Reverse in this order; each step is independent.

1. **Stop new investigations.** Disable the trigger in the SRE Agent portal, or
   delete the `SRE_TRIGGER_URL` or `SRE_OPERATORS` secret. The command stays
   disabled and the page shows the unconfigured state.
2. **Stop the Operations Agent** in Fabric.
3. **Revoke access.** `python scripts\setup-sre-agent.py --stage rollback --apply --tenant-id <tenant-id> --ledger-client-id <id> --agent-identity-client-id <id>`
   runs the matching `.drop` grants. Remove the Azure role assignments and the
   custom role by hand, and delete the two application secrets.
4. **Remove agents and functions.** Add `--delete-agents` to delete the Data Agent
   and Operations Agent only if this script created them, and `--drop-functions`
   to drop the `SreAgent*` and `OpsAgent*` functions.
5. **Ledger.** The script never drops `SreAgentInvestigations`, which holds the
   audit trail. If you must, run `.drop table SreAgentInvestigations` yourself.
6. Delete `sre-aiops` and its identity in Azure if it is no longer needed.

## Verification gates that remain

The repository is tested offline with fakes. These items could not be verified
without live access and are gates for the first approved deployment.

1. **Trigger authentication.** The trigger documentation says an Azure Resource
   Manager bearer token with `Microsoft.App/agents/threads/write`, while its
   troubleshooting names the SRE Agent application audience, and the API reference
   lists no authentication. The function always sends a token and allows either
   scope through `SRE_TRIGGER_TOKEN_SCOPE`. Confirm which scope your agent accepts.
2. **Review mode.** HTTP triggers default to autonomous. Confirm the trigger is
   set to Review in the portal and that its thread makes no change.
3. **Role names and operation type.** Confirm `SRE Agent Reader` exists in your
   tenant and whether `threads/write` is an action or a data action.
4. **Thread schema and token.** The thread response schema is not published. The
   parser is defensive and reports `Unrecognized` with the field names rather than
   guessing. The data-plane audience is `https://azuresre.dev`.
5. **Deep link.** There is no documented thread URL pattern, so the link template
   is a secret you set after copying a thread link from the portal.
6. **Fabric query URI in the connector** (Azure Data Explorer connector) and the
   **Fabric Core MCP** endpoint, if you want workspace context, as the reference
   requires.
7. **Data Agent definition details**: schema reference style, the selected-element
   shape and publishing.
8. **Operations Agent**: knowledge source binding, playbook generation, message
   destination, start, and the identity it runs as.
9. **Region and scope**: Azure SRE Agent availability in your region, and which
   resource groups it manages.
10. **Not browser-tested.** The UI is covered by type checks, a production build
    and logic tests. It needs a live Fabric sign-in, so exercise it once in a
    protected deployment before relying on it.

## Progression levels

| Capability | Discovery | Basic | Advanced |
| --- | :---: | :---: | :---: |
| Agent with built-in Azure tools over the resource group | Portal | Portal | Portal |
| Read-only Eventhouse connector | Portal | Portal | Portal |
| Versioned prompts and Kusto tools | No | Files | Files |
| Azure Monitor incident platform, response plans, scheduled tasks | No | Portal, optional | Portal, optional |
| Page hand-off from RTI AIOps, ledger and live SRE page | No | No | **Implemented** |
| Data Agent and Operations Agent over the same KQL database | No | No | **Implemented** |
| Approved corrective actions through a separate identity | No | No | Not implemented |

Discovery and Basic have no repository change beyond the prompts: create the agent,
add the resource group and the read-only connector, and ask questions. The reference
targets Fabric tenant administration with a Lakehouse of capacity history; this
sample targets workload telemetry, so those parts are not needed, and capacity
consumption can be added later by following the reference.
