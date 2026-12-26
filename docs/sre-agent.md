# Azure SRE Agent, Data Agent and Operations Agent for RTI AIOps

This is the operator runbook for the **Advanced** level of the
[franmer2/Agent-SRE_Fabric](https://github.com/franmer2/Agent-SRE_Fabric/blob/main/docs/deployment.en.md)
progression, adapted to this repository. The code, KQL, prompts, setup script,
Azure provisioning script and tests are in the repository. **Nothing is deployed by the repository.** Every
cloud step below is run by an operator, and both scripts are a dry run until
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
| Azure SRE Agent | `sre-aiops` | [`scripts/provision-sre-agent.py`](../scripts/provision-sre-agent.py) (ARM, Review mode), then [guided integration](#guided-integration) and the [SRE Agent portal](https://sre.azure.com) |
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
    lgStaged["Staged by setup-sre-agent.py and provision-sre-agent.py · dry run first"]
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
    eh[("Eventhouse and KQL database · AIops\nAiopsLogs · AiopsRequests · AiopsRequestSources")]
    activator["Activator rules\nTeams or email notifications"]
    app["RTI AIOps app · rti-aiops-app\nPages computed in the browser\nPage detail · SRE Agent page"]
    fn["Rayfin Functions · sreAgent\nOperator check · validation · one POST"]
    secrets["Rayfin managed secrets\nCaller and ledger credentials\nReview attestation per host and trigger"]
    ledger[("SreAgentInvestigations\nAppend-only ledger · 90 days")]
    tools["SreAgent functions\nBounded, read-only, no log text"]
    dataagent["Data Agent · aiops-dataagent\nDraft bound to the KQL database\nSreAgent functions only"]
    opsagent["Operations Agent · aiops-opsagent\nStopped · no actions · playbook in portal"]
  end

  subgraph sre["Azure SRE Agent · sre-aiops · rg-aiops"]
    trigger["HTTP trigger · Review mode\nOne POST per request · never retried"]
    agent["Agent · Review mode · Low access\nRead-only tools"]
    connector["Eventhouse connector · mandatory\nDatabase Viewer · hidden from meta agent"]
    builtin["Built-in Azure tools\nReader on the resource group"]
  end

  otel -->|"OTLP"| eh
  azmon -->|"Mirror or exporter"| eh
  eh -->|"KQL rules"| activator
  eh -->|"Telemetry read as the signed-in viewer"| app
  activator -.->|"Notification only · not a page source"| operator
  operator -->|"Investigate with SRE Agent"| app
  app -->|"Validated page context · session token"| fn
  secrets -.-> fn
  fn -->|"ARM token · POST once"| trigger
  trigger -->|"202 · threadId"| fn
  fn -->|"Append status · best-effort nonce dedup · ledger identity"| ledger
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
  class lgStaged,fn,ledger,tools,dataagent,opsagent,agent,builtin staged
  class lgPortal,trigger,connector,secrets portal
```

## Prerequisites

- **Telemetry contract.** The monitoring profile in
  [RTI AIOps monitoring](aiops-monitoring.md) installs `AiopsLogs(lookback)`,
  `AiopsRequests(lookback)` (deduplicated: it keeps the OTEL copy when a request
  is also mirrored) and `AiopsRequestSources(lookback)` (every copy, one per
  source). The functions here read `Timestamp`, `Source`, `Service`,
  `SeverityNumber`, `Body` (only its length), `DurationMs`, `Failed`, `TraceID`,
  `SpanID` and `Finite` from them, so the agents see OpenTelemetry, Application
  Insights and Container Insights alike and name the `Source` of each finding.
  Missing mirrors do not block setup. The same functions serve OpenTelemetry
  immediately and include each mirror after [registration](deployment.md#use-the-existing-eventhouse).
  The KQL stage refuses to run until all three functions exist with those
  columns and types. Column order is not part of the contract, and the real
  `AiopsRequests` does not start with `Timestamp`.
- **Contact and delivery testing** for Activator rules, and the app's
  `VITE_AIOPS_SOURCES=combined` opt-in for browser telemetry, belong to that
  guide. Activator sends Teams or email notifications; it does not create the
  pages in the app, which the browser computes from the telemetry it reads. Follow
  that guide's delivery test before relying on notifications, and open the app
  page to start an investigation.
- **Tools.** Python 3.10+, Node 24+, Azure CLI signed in as the right user, and
  the Rayfin CLI (`npx @microsoft/rayfin-cli@2.1.0`). Fabric capacity and tenant
  settings for Data Agent and Operations Agent (a preview item) are a tenant
  administrator decision; check the Fabric documentation for the current
  prerequisites.
- An Azure subscription and, for provisioning, Owner (or Contributor plus User
  Access Administrator) on `rg-aiops`, with the `Microsoft.App` provider already
  registered (the script never registers providers); permission to create role
  definitions if using a custom caller role; and an Entra administrator who can
  register two applications.

## Permission and cost boundaries

| Identity | Grants | Never grant |
| --- | --- | --- |
| Agent user-assigned identity (new) | `Reader`, `Monitoring Reader`, `Log Analytics Reader` on `rg-aiops`; database **Viewer** on the `AIops` KQL database | Ingestor, admin, Contributor |
| Trigger caller application (secret only in Rayfin) | [Thread write and read](#register-the-trigger-caller) on the agent resource only; guided setup offers a thread-only custom role | `SRE Agent Administrator`, Contributor, Owner |
| Ledger application (new, secret only in Rayfin) | **Table ingestor** on `SreAgentInvestigations` plus database **Viewer** | Database admin. Viewer can read the whole database, so keep its secret in Rayfin only |
| Operators | Existing live connection (database Viewer) so the browser can read the ledger; listed in `SRE_OPERATORS` | Admin or ingestor on telemetry tables |
| Collector identity (existing) | Database ingestor, unchanged | Do not reuse it for any agent |
| Operations Agent creator | A signed-in user (delegated). Service principals and managed identities cannot create it | Shared or break-glass accounts |

[Portal access for a person](#sre-agent-portal-access) is separate from the
agent's managed identity, the trigger caller and the app's `SRE_OPERATORS` list.

Boundaries enforced in code:

- The browser never holds a trigger token. The Rayfin function authorizes the
  signed-in operator by exact email or `@domain` suffix, validates the request
  against an allow-list, and calls the trigger once.
- The agent receives only a bounded context: page id and time, one service, one
  rule id, a signal and level from fixed lists, a time window of at most 24
  hours, and at most five trace ids. No tokens, personal data, user text, raw
  logs, rule messages, titles or URLs are sent.
- **Review is attested per agent host and trigger.** Setup can read the trigger's
  data-plane metadata, but that check is not an attestation. The function posts to a
  trigger only when the secret `SRE_TRIGGER_REVIEW_VERIFIED` equals
  `review-verified:<agent host>:<trigger id>`, built from the lowercase host and the
  last path segment of the validated `SRE_TRIGGER_URL`. Guided setup derives and
  saves it after you confirm this exact trigger in the portal. There is no id-only form: a
  different host with the same trigger id, a different trigger id, or an older
  id-only value is rejected, and every investigate, refresh and
  record call returns `not_configured` before any token or network call. The value
  is an operator record, not a live check: it cannot detect a change made in place
  in the portal, such as the same trigger switched to autonomous. Verify again and
  re-record after any change to the trigger, its agent or its host.
- Each page maps to one investigation. A stored thread is returned instead of
  starting another. The function also enforces a per-hour budget
  (`SRE_MAX_INVESTIGATIONS_PER_HOUR`, default 20, range 1 to 200).
- Every Kusto function the agents use is time bounded (clamped to 7 days) and row
  bounded, runs no management command and never returns log message text. The log
  tools return metadata (time, source, severity, trace and span ids, and the
  length of the text), not a truncated body, so privacy does not depend on
  cutting text. They leave out `Finite` demo rows, like the monitoring rules, and
  count unknown outcomes (null `Failed`, null severity, invalid duration) instead
  of treating them as healthy: a rate with unknown rows is empty with a
  `DataState`, never 0 percent.
- **What this does not enforce.** The agent identity holds database **Viewer**,
  which can run ad hoc KQL on the raw tables, message text included. The prompts
  forbid that, the connector is hidden from the meta agent and the agent gets only
  the generated Kusto tools, and the Data Agent selects only the `SreAgent*`
  functions (no table, no `AiopsLogs`, no `AiopsRequests`). The Operations Agent
  is different: its Fabric knowledge source is the whole KQL database and cannot be
  limited to functions, so its instructions are the only restriction there. Only a
  separate read-only database or a restricted view policy approved by the data owner
  removes the access itself; that is a gate in the list at the end, not something
  this repository changes.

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

## Order of operations and the region gate

Do these in order. Each later step reads what an earlier one produced, and every
write needs its own approval; no step approves the next.

1. **Infrastructure.** Complete [RTI AIOps infrastructure](aiops-infrastructure.md)
   through its Fabric section: the empty `rg-aiops`, the paid capacity,
   `AIops Workspace`, the `AIops` Eventhouse and KQL database, and the collector
   ingestion grant.
2. **Monitoring.** Complete [RTI AIOps monitoring](aiops-monitoring.md): the
   `AiopsLogs`, `AiopsRequests` and `AiopsRequestSources` functions, the mirrored or
   direct sources you use, and its contact and delivery test. The KQL stage below
   refuses to run without them.
3. **Region and data approval (cross-geo gate).** Get written approval before the
   first write of this guide. Check each of these against your residency rules:
   - **Azure SRE Agent** is available in Australia East, Sweden Central and East US
     2, and stores its data in the region of the agent. Its default model provider
     in Australia East is Anthropic, and the documentation says that data can be
     processed globally and is not covered by the EU Data Boundary. Azure OpenAI is
     an alternative (`--model-provider` and `--model-name` of the provisioning
     script). Decide, and record the decision.
   - **Fabric** items, the Eventhouse and the Data and Operations Agents run in the
     region of the capacity. `aiops-infrastructure.md` requires you to verify that
     region before any cross-geo copy or access, and not to assume it is Australia
     East. The agent queries the Eventhouse across that boundary if the two regions
     differ. Check, with the Fabric administrator, whether the tenant setting that
     allows Azure OpenAI processing outside the capacity geography must be enabled
     for the Data Agent and Operations Agent.
   - **Cost**: the agent is billed separately, and the Data and Operations Agents
     use the paid capacity. This repository buys no capacity.
   If any answer is "no" or unknown, stop. Do not change region to make a step
   work, and do not use a different Eventhouse.
4. **Azure resources**: step 1 below (plan, what-if, apply, verify).
5. **Eventhouse schema and grants**: step 2.
6. **Portal**: the connector, its connection test (stop if it fails), the Kusto
   tools, and the Review-mode HTTP trigger: step 3.
7. **Rayfin app and secrets**: step 4. Use the [selected RTI AIOps item
   name](deployment.md#rayfin-app-names), never the name of another app.
8. **Data Agent and Operations Agent**: steps 5 and 6.
9. **Smoke checks**: step 7.

## Setup, in order

Run every stage once as a dry run first (the default, offline), then with
`--apply` where allowed. `--adopt` applies to Fabric agent items, not to the
Azure SRE Agent's tools, trigger or app settings.

```powershell
python scripts\setup-sre-agent.py                 # plan and offline consistency checks
python scripts\setup-sre-agent.py --stage smoke   # same checks, no network
```

The plan checks that the KQL ledger matches the Functions contract column by
column, that the Rayfin secret names match the code, that every prompt carries
the same version, and that the generated definitions are review only.

### Guided integration

With both apps and SRE grants enabled, the [main installer](deployment.md#sre-agent-settings)
runs `--stage integrate` after deployment. For an existing deployment, use the
printed retry command or substitute your selected targets below. This stage
does not redeploy the app, provision the agent or repair Eventhouse grants.
It needs the [ledger settings](deployment.md#sre-ledger-credentials) and an
active RTI AIOps Rayfin deployment that matches the workspace, tenant, item
name and ID. Use the actual item name, including any workspace suffix.

From the repository root, sign in to Azure CLI in the selected subscription
and tenant, and to Rayfin. Set `AZURE_SUBSCRIPTION_ID`, `AZURE_TENANT_ID` and
`AZURE_DEPLOYMENT_APP_ID`. Supply `SRE_CALLER_CLIENT_ID` for an existing
caller that needs a role. Keep any `SRE_TRIGGER_NAME` and `SRE_CONNECTOR_NAME`
overrides consistent with the portal.

```powershell
$target = @(
  '--subscription-id', $env:AZURE_SUBSCRIPTION_ID, '--tenant-id', $env:AZURE_TENANT_ID,
  '--workspace', '<workspace-name>', '--workspace-id', '<workspace-id>',
  '--eventhouse', '<eventhouse-name>', '--database', '<database-name>',
  '--app', '<active-item-name>', '--item-id', '<active-item-id>',
  '--resource-group', '<agent-resource-group>', '--sre-agent', '<agent-name>',
  '--ledger-client-id', '<ledger-client-id>', '--agent-identity-client-id', '<reader-client-id>'
)
python scripts\setup-sre-agent.py --stage integrate @target          # offline preview
python scripts\setup-sre-agent.py --stage integrate @target --live   # read-only inventory; no operator confirmations
```

Choose **one** follow-up in an interactive terminal:

- **Configure:** `python scripts\setup-sre-agent.py --stage integrate @target --apply`.
  Use a user login. Approvals are separate for the caller registration and
  credential, missing settings, missing instructions and tools, trigger and
  caller role. Existing credentials are never rotated. Only the named trigger's
  prompt can be repaired; an existing Review record blocks definition edits.
- **Verify only:** `python scripts\setup-sre-agent.py --stage integrate @target --live --interactive`.
  The installer makes no writes. Confirm the [portal checks](#3-azure-sre-agent-portal-configuration-portal-gate)
  and return the fresh **Installer check** from **Settings > Agent setup > Check again**.

The code is valid for five minutes. Generate it **after** the terminal prompt.
The signed-in app issues it only for an allowed operator after validating
settings, reading the ledger schema and obtaining both caller tokens. The
installer compares the tenant, workspace, app item, caller, ledger, trigger URL,
Eventhouse query URI and database. The code is a consistency check, not a
credential or proof of trigger execution. Never enter a token, URL or password
at this prompt.

For live integration, exit `0` means the configuration checks and operator
confirmations passed. Exit `3` means **pending**, including missing evidence
or skipped confirmations. Other errors stop verification; inspect persisted
state before retrying. No setup stage starts an investigation. A real
end-to-end test is a separate operator decision in [step 7](#7-smoke-checks).

### 1. Azure resources and roles (operator)

The agent, its identity and its three read roles come from
[`scripts/provision-sre-agent.py`](../scripts/provision-sre-agent.py), a single
resource group ARM deployment with `Microsoft.App/agents@2026-07-01`. It is
offline by default and has no flag for Autonomous mode or High access: the agent is
created with `actionConfiguration.mode` **Review** and `accessLevel` **Low**.

```powershell
$sub = '<subscription-id>'   # from your own session; not committed
python scripts\provision-sre-agent.py --subscription-id $sub --out "$env:TEMP\sre-aiops"  # offline plan and digest
python scripts\provision-sre-agent.py --subscription-id $sub --stage what-if --live  # read-only ARM what-if
python scripts\provision-sre-agent.py --subscription-id $sub --stage apply --apply `
  --reviewed-sha256 <digest-from-plan-with-this-subscription> --approve-region australiaeast
python scripts\provision-sre-agent.py --subscription-id $sub --stage verify --live
```

- `plan` prints the resources, the SHA-256 of the exact template, parameters,
  scope and conditional creator grant, and the approval gates. Run it with `--subscription-id` to get the final
  digest. `--out` writes the two JSON files, which hold no secrets, for review.
- `what-if` checks that the Azure CLI is signed in to the intended subscription (and
  `--tenant-id` if given), that `rg-aiops` exists in the target region, that
  `Microsoft.App` is registered, and that no unmanaged agent of the same name exists
  (`--adopt` overrides). Then it runs `az deployment group what-if`.
- `apply` refuses without `--apply`, the matching `--reviewed-sha256` and a typed
  `--approve-region`. It runs the same checks, then one `az deployment group create`.
  A failed or timed out request is **never retried**: inspect the deployment and run
  `verify`. The script does not create the resource group, register providers or
  change the region.
- `verify` reads the agent back and requires successful provisioning, Running
  power and runtime states, Review mode, Low access and the expected identity
  for actions and the knowledge graph. Missing, conditional or unexpected
  direct roles in the resource group fail verification. Inherited access is not checked.
  The [portal user and HTTP trigger checks](#sre-agent-portal-access) are advisory.
- It prints the agent identity client id. That is not a secret, and it is the value
  for `--agent-identity-client-id` in step 2.
- Names and region are inputs: `--resource-group`, `--location`, `--sre-agent`,
  `--identity-name`, `--upgrade-channel`, and `--model-provider` with `--model-name`
  (omit both for the service default). Regions outside the documented list
  (`australiaeast`, `eastus2`, `swedencentral`) need `--allow-unlisted-region`.
- The schema comes from the
  [Microsoft.App/agents template reference](https://learn.microsoft.com/azure/templates/microsoft.app/agents)
  and the identity and role pattern from the
  [microsoft/sre-agent templates](https://github.com/microsoft/sre-agent/tree/main/sreagent-templates).
  The `what-if` and `apply` stages have not been run: the first one is your
  validation.

The ARM provisioning script does **not** configure the integration:

- **The Azure Data Explorer connector.** Its tool-access and meta-agent visibility
  settings have no documented ARM property, so a connector created from ARM could
  leave raw tables, including `AiopsLogs`, visible to the agent. Create it in the
  portal in step 3.
- **The HTTP trigger, instructions, tools, caller and Rayfin settings** are
  handled separately by [guided integration](#guided-integration). Agent
  Application Insights log configuration is optional and remains manual.

Then print the remaining reviewed commands:

```powershell
python scripts\setup-sre-agent.py --stage azure
```

This prints the manual commands and a custom role definition. It runs none of them
and never creates a credential. In order:

1. Create the agent, identity and roles with the script above. (Creating the agent
   in <https://sre.azure.com> with the same settings is equivalent, but then give
   its identity the three roles on `rg-aiops` yourself.)
2. Register the [trigger caller](#register-the-trigger-caller) and the [ledger
   writer](#register-the-sre-ledger-writer) separately. Review the caller's
   access before assigning any role.

#### Register the trigger caller

Use a dedicated **single-tenant** app registration with no redirect URI, for
example `sre-aiops-trigger-caller`. Do not reuse the deployment app, ledger
writer or agent's managed identity. Check for an existing caller first.

In the agent's tenant, look up the enterprise application using its
**Application (client) ID**:

```powershell
$callerClientId = '<trigger caller application client ID>'
az ad sp show --id $callerClientId --query "{name:displayName,clientId:appId,objectId:id,enabled:accountEnabled}" -o table
```

If a new registration has no service principal, create it once with
`az ad sp create --id $callerClientId` after approval, then repeat the lookup.
Use **`objectId`** for the Azure role assignment (`--assignee-object-id` with
`--assignee-principal-type ServicePrincipal`), not the app registration's
object ID. Use **`clientId`** for `SRE_CALLER_CLIENT_ID` in Rayfin.
[Interactive setup](deployment.md#sre-agent-settings) can generate the missing
credential and store it directly. For manual setup, enter its value only at the
[masked Rayfin prompt](#4-rayfin-app-and-secrets).

The [HTTP trigger](https://learn.microsoft.com/azure/sre-agent/http-triggers)
needs `Microsoft.App/agents/threads/write`; status refresh needs `threads/read`.
Guided integration verifies the caller's assignments separately from the
signed-in user's. It accepts only direct, unconditional agent assignments
with the required data actions. Inherited, conditional, unrecognized or
overprivileged custom assignments require manual review.

With `GRANT`, setup checks both provider operations are data actions, then
creates or reuses `RTI AIOps SRE threads <scope-hash>` with only these two
permissions. The resource group is the *assignable* scope; the assignment is
on the **agent resource** only. It re-reads the role and assignment. A name
match alone never authorizes a grant. Creating the role requires role
definition write permission; assigning it requires role assignment write.

For manual installation instead, choose **one** of these agent-scoped options:

- **Narrower access:** assign the printed `RTI AIOps SRE trigger caller` custom
  role plus `SRE Agent Reader`. The template puts `threads/write` under
  `DataActions`. Check `isDataAction` with the printed provider command before
  creating the definition. The resource group is the role's *assignable* scope,
  not the scope to grant.
- **Built-in alternative:** `SRE Agent Standard User` covers both operations
  without a custom role. It also allows knowledge and scheduled task changes,
  so obtain approval for that extra access. Do not add Reader or the custom role.

Neither option sets the trigger's run mode. Verify **Review** in the portal.

#### SRE Agent portal access

On **new agent creation only**, `apply` checks the deployed resource ID and
Azure's `systemData.createdBy` against the signed-in Azure CLI user. It verifies
or grants **SRE Agent Administrator** to that creator on that agent only. This
post-deployment grant is in the plan digest, not the ARM what-if. A creator
mismatch stops the grant. Updates, adoption and service-principal deployments
do not grant a user role.

`bash setup.sh --check-permissions` (with `ENABLE_SRE_AGENT=true`) and
`--stage verify --live` read the signed-in Azure CLI user's data actions on
the agent. They also [list HTTP triggers](https://learn.microsoft.com/azure/sre-agent/http-triggers#api-reference)
on that agent and look for one exact name, `aiops-http-trigger` by default.
For another approved trigger, set `SRE_TRIGGER_NAME` in the shell before running
setup. Use the display name, **not** the URL or ID. These checks skip service
principals, never send a message and never grant access. Use the same tenant,
account and agent in the portal and Azure CLI.

`PASS` for the trigger means there is one match, its URL matches the agent and
trigger ID, it is **On** in **Review**, and its prompt matches the local RTI
prompt. `UNVERIFIED` includes missing, ambiguous or unreadable triggers and
configuration differences. For example, `On; Review; RTI prompt differs`
means the trigger exists but is not configured for this hand-off. Follow
[step 3](#3-azure-sre-agent-portal-configuration-portal-gate) rather than creating
a duplicate. The read-only checks do not print the URL, ID or remote prompt, test
the tools, compare Rayfin secret values or set `SRE_TRIGGER_REVIEW_VERIFIED`.

`view threads=granted; chat=not granted` means the user has
`Microsoft.App/agents/threads/read` but not `Microsoft.App/agents/threads/write`.
**SRE Agent Reader** permits viewing, not sending messages. Azure Owner or
Contributor alone does not grant either data action.

If chat is approved, open the **agent resource** in the Azure portal, not the
resource group. Under **Access control (IAM) > Add role assignment**, select
**SRE Agent Standard User**, choose the person's account and review the
assignment. This [built-in role](https://learn.microsoft.com/azure/sre-agent/user-roles)
also permits knowledge uploads and scheduled task management, but not action
approval. After the assignment propagates, sign back in and repeat the check.

#### Register the SRE ledger writer

Register this app **before** running [the installer](deployment.md#sre-agent-approval-and-identity)
with `ENABLE_SRE_GRANTS=true`. Use a dedicated app, not `AZURE_DEPLOYMENT_APP_ID`,
the trigger caller or the agent's read-only managed identity. The Rayfin function
uses the ledger app's credentials at runtime.

1. In the [Microsoft Entra admin center](https://entra.microsoft.com), select
   the Fabric tenant. Go to **Entra ID > App registrations > New registration**.
2. Name it `SRE_LEDGER` (example), choose **Single tenant**, leave **Redirect URI**
   blank and select **Register**.
3. On **Overview**, confirm the **Directory (tenant) ID** matches `AZURE_TENANT_ID`.
   Copy the **Application (client) ID**, not the Object ID. Paste it at the
   installer prompt or set it in the Bash session:

   ```bash
   export SRE_LEDGER_CLIENT_ID='<ledger application client ID>'
   ```

4. Have the Fabric administrator confirm the ledger service principal is allowed
   by the tenant's [service principal settings](https://learn.microsoft.com/fabric/admin/service-admin-portal-developer#service-principals-can-call-fabric-public-apis).
   Setup grants database **Viewer** and **Table Ingestor** on `SreAgentInvestigations`
   only. Do not grant Azure Contributor, SRE Agent roles or Microsoft Graph
   application permissions to the ledger app.
5. With `ENABLE_APPS=true` and `ENABLE_SRE_GRANTS=true`, [setup.sh](deployment.md#sre-ledger-credentials)
   fills missing tenant, ledger and Eventhouse settings after deployment. It
   creates a 365-day Entra secret only if `SRE_LEDGER_CLIENT_SECRET` is missing.
   Existing values are kept, not rotated. No manual copying is needed.

   **Manual alternative:** After deploying RTI AIOps, select **Certificates
   & secrets > Client secrets > New client secret** on the ledger registration.
   Choose an expiry and select **Add**. Enter the **Value**, not the secret ID,
   at the [Rayfin masked prompt](#4-rayfin-app-and-secrets) for `SRE_LEDGER_CLIENT_SECRET`.
   Set `SRE_LEDGER_CLIENT_ID` and `SRE_TENANT_ID` in Rayfin too. Never put the
   secret in a command line or repository file.

### 2. Eventhouse schema and grants (database admin)

```powershell
python scripts\setup-sre-agent.py --stage kql --apply
python scripts\setup-sre-agent.py --stage grants --apply `
  --tenant-id <tenant-id> --ledger-client-id <ledger-app-client-id> `
  --agent-identity-client-id <agent-identity-client-id>
```

`kql` installs [`fabric/sre-agent.kql`](../fabric/sre-agent.kql) after confirming
the monitoring contract (all three functions, by column name and type). It creates
the `SreAgentInvestigations` table, a 90 day retention policy and ten functions,
and verifies the exact ordered schema and 90-day soft-delete period. `grants`
reads the current assignments, adds only missing grants and checks them again:
ledger writer as table ingestor, ledger writer as database viewer, agent identity
as database viewer. Only `grants --apply` adds these roles; `integrate` and
`smoke` never do. The ids are not secrets, but they are not committed; pass them
as flags or as `SRE_TENANT_ID`, `SRE_LEDGER_CLIENT_ID` and
`SRE_AGENT_IDENTITY_CLIENT_ID`. Service principals need the Fabric tenant setting
that allows them to use Fabric APIs and Kusto before the grants can work.

### 3. Azure SRE Agent portal configuration (portal gate)

Files are under [`scripts/sre-agent-config`](../scripts/sre-agent-config) and
each starts with a `prompt-version` comment that the script checks.

Caller access lets the app start and read threads. It does **not** connect data
sources. For separate Azure diagnostics, check the agent managed identity's
inherited access and the intended Log Analytics workspace before adding roles.
AKS resource discovery is not Kubernetes data access, and GitHub repository
access requires separate authorization. None replaces the Eventhouse connector
and six bounded tools below.

Guided integration uses the [Azure SRE Agent provider's configuration APIs](https://github.com/microsoft/terraform-provider-sreagent)
for instructions, tools and HTTP triggers. It checks stored definitions after
writes; an accepted request or trigger ID is not enough. The portal steps
below also describe the manual path when an API is unavailable.

1. **Connector (mandatory).** The Eventhouse is the only telemetry source for this
   agent, so there is no alternative path. In **Build + setup > Extensions >
   Connectors > Add connector > Telemetry**, add the **Azure Data Explorer** card
   (the Azure MCP Kusto path, per the
   [Kusto connector tutorial](https://learn.microsoft.com/azure/sre-agent/kusto-connector)).
   Name it `aiops-eventhouse` (or pass `--connector-name`), select the agent
   identity, add the Eventhouse query URI with the selected database as
   `<query-uri>/<database>` (`AIops` in this example), and leave **visible to
   the meta agent** off. Select **Test
   connection**. The tutorials show `kusto.windows.net` clusters and the viewer
   grant `.add database <db> viewers`; they do not show a Fabric Eventhouse. **If
   the test does not show Connected, stop.** Fix the query URI or the viewer grant
   (`.show database AIops principals`) and test again. Do not continue to the
   trigger, and do not switch to another telemetry path. If the Fabric query URI
   is never accepted, record the failure and leave the integration unconfigured.
   Confirm `CONNECTED` only for a single cluster with that database and
   identity. Setup also checks the named ARM connector's type, successful
   provisioning, identity and endpoint. The [ARM readback](https://github.com/Azure/azure-rest-api-specs/blob/main/specification/app/resource-manager/Microsoft.App/SreAgent/stable/2026-07-01/examples/AgentsConnectors_Get.json)
   can show only the cluster origin. It cannot prove group membership, visibility
   or connectivity. Missing or mismatched metadata stays unverified; do not
   substitute a legacy connector.
2. **Instructions.** `INSTALL` fills empty custom instructions from the text
   below the separator in [`sre-agent-instructions.md`](../scripts/sre-agent-config/sre-agent-instructions.md).
   Different existing text requires manual review. For manual setup, paste only
   the text below that separator.
3. **Kusto tools.** Use the command printed by setup for the selected agent and
   database, or substitute their names in this example:

   ```powershell
   python scripts\setup-sre-agent.py --stage tools --sre-agent sre-aiops --database AIops --connector-name aiops-eventhouse
   ```

   The output is one `ExtendedAgentTool` YAML document per tool (Query mode, the
   documented `##parameter##` placeholders, string parameters, a fixed call of one
   `SreAgent*` function), from `kustoTools` in
   [`agent-config.json`](../scripts/sre-agent-config/agent-config.json).
   `INSTALL` adds missing definitions only. For manual setup use
   **Agent Canvas > Create > Tool > Kusto tool**. Run **Test** with
   real values for all six, and attach **only these tools** to the agent. Then ask the agent
   to list the tables in the database and to show raw log text: it must have no
   tool for either. If it can, stop and review the connector visibility and tool
   attachments before going on. Confirm `TESTED` only after all six pass.
4. **Check for an existing HTTP trigger.** In the [SRE Agent portal](https://sre.azure.com),
   open the selected agent, choose **Automation** in the sidebar and select the
   [**HTTP triggers** type filter](https://learn.microsoft.com/azure/sre-agent/create-http-trigger#open-http-triggers).
   Reuse `aiops-http-trigger` (or the approved `SRE_TRIGGER_NAME`). If setup
   reports **no HTTP triggers visible**, clear the search and status filters
   and confirm the agent, tenant and your access. If other triggers are visible
   but the name does not match, check `SRE_TRIGGER_NAME` before proceeding.
   Do not create a duplicate. Guided setup offers `CREATE` only if the trigger
   list is empty and the named configuration is confirmed absent. For a unique
   enabled Review trigger with a different prompt, `UPDATE` repairs the prompt
   without changing the URL. Unknown, disabled, externally managed or
   non-Review triggers require manual review.

   **Do not create or edit a trigger until the connector is Connected and all six tools
   have passed their tests.** Check its execution history and other callers
   before replacing an existing prompt. Keep Rayfin investigations disabled
   during the change. Print just the prompt body from
   [`trigger-prompt.md`](../scripts/sre-agent-config/trigger-prompt.md):

   ```powershell
   python scripts\setup-sre-agent.py --stage trigger-prompt
   ```

   Compare the output with **Trigger details**. For an approved creation or update, paste
   only that output, use the default response agent, select **New chat thread
   for each run** and set **Agent autonomy level** to **Review**. Save and reopen
   the same trigger. Confirm it is **On** and **Review** yourself, independently
   of the agent's ARM mode. Only the portal can enable a disabled trigger in
   this workflow. Confirm `REVIEW` when prompted. After verifying caller access,
   guided setup offers to save the verified URL and Review record, last. For
   manual repair, copy **Trigger URL** directly to the masked `SRE_TRIGGER_URL`
   prompt in step 4. Never paste the URL or attestation into logs.
5. **Notifications.** Teams or Outlook consent is a separate approval. Skip it
   until the destination is approved.

### 4. Rayfin app and secrets

Use [interactive setup](deployment.md#sre-agent-settings) for a new deployment,
or **Settings > Agent setup** in an existing RTI AIOps app for the masked
repair command. Verify its target and run it from the repository root.
Both helpers derive the attestation from the URL after you personally verify
the exact trigger in the portal and type `REVIEW`. Do not enter `true`, the
trigger display name or just the ID. The repair command can replace values;
the installer only fills missing settings. Use the manual commands below
only for settings that still need attention.
The first manual deployment creates the item **`rti-aiops-app`** with
`up -n --workspace-id <id> --item-name rti-aiops-app` and then the same without
`-n`, from `apps/rti-aiops` only; stop if the dry run names `rti-oncall`.
If setup used a [workspace-suffixed name](deployment.md#rayfin-app-names),
use that name instead and confirm that item is active before setting secrets.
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
| `SRE_CALLER_CLIENT_ID`, `SRE_CALLER_CLIENT_SECRET` | Yes | [Trigger caller](#register-the-trigger-caller) application client ID (not its service principal object ID) and secret value |
| `SRE_TRIGGER_URL` | Yes | Review-mode trigger URL. The host must be `*.azuresre.ai` or `*.sre.azure.com`, the path `/api/v1/httptriggers/trigger/<id>`, with no query, user info or port |
| `SRE_TRIGGER_REVIEW_VERIFIED` | Yes | `review-verified:<agent host>:<trigger id>`: the lowercase host and the last path segment of `SRE_TRIGGER_URL`, with no id-only form. Set it only after confirming in the portal that this trigger is in Review mode. Without it, or after the host or trigger id changes, no request is sent. It cannot detect an in-place portal change, so verify and set it again after any change to the trigger |
| `SRE_OPERATORS` | Yes | Comma separated emails or `@domain` suffixes allowed to investigate |
| `SRE_LEDGER_CLIENT_ID`, `SRE_LEDGER_CLIENT_SECRET` | Yes | Ledger writer application |
| `AIOPS_KQL_QUERY_URI` | Yes | Eventhouse query URI (`*.kusto.fabric.microsoft.com`) |
| `AIOPS_KQL_DATABASE` | Yes | Selected KQL database name (`AIops` in this example) |
| `SRE_TRIGGER_NAME` | No | Display name recorded in the ledger, default `aiops-http-trigger`. Guided setup adds a missing override when saving the Review record. Keep the same name in the setup shell and Rayfin. It does not select the URL or replace Review verification. |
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
bounded `SreAgent*` functions (including `SreAgentInvestigationsEffective`) and no
table. `AiopsRequests` and `AiopsLogs` are not selectable: their rows carry raw
attribute bags, span names and demo rows, and nothing should depend on a prompt to
filter them. The configuration lists every table and function the agents must never
see, and the offline plan fails if a selection, tool, example or prompt line
breaks that.

The selection fails closed. The script writes the draft, reads it back and
compares the selected elements with the reviewed list; an extra or missing element
stops the run, and `--publish` publishes only after that check. There is no way to
skip the elements (`--no-elements` was removed). If Fabric normalizes the stored
elements so that the readback differs, the run stops and says so; compare with an
export of the item from the portal instead of loosening the check. Publishing is a
separate decision: add `--publish` after you have tried the draft. If Fabric
rejects the definition, retry with `--schema-style version`. The selected-element
shape follows the published schema but is not verified here.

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
python scripts\setup-sre-agent.py --stage smoke @target --live --interactive
```

Use the [guided integration targets](#guided-integration) and override
`--data-agent` or `--ops-agent` if needed. Live smoke is read-only. It checks
the repository contract, monitoring functions, ledger schema and retention,
grants, source freshness, both Fabric agent items and SRE integration.
At least one usable log source and one usable request source must have rows
in the last 15 minutes. Individual silent sources are warnings, not healthy
signals. Without `--interactive`, operator checks remain pending. After
configuration checks pass, separately approve any real execution tests:

1. In the Eventhouse, run `SreAgentFreshness(15m)` and
   `SreAgentInvestigationsEffective() | take 5`. Expect one row per source: a
   mirrored `AppRequests` row appears next to `OTELTraces`. An absent mirror
   shows `no-data`, and a source with only unrecorded outcomes shows
   `invalid-data`, not `seen`.
2. In the app, open **SRE Agent**. Expect: configured, ledger ready, the agent host,
   and your Data Agent and Operations Agent links as found or missing.
3. On a test monitoring page, select **Investigate with SRE Agent**. Expect the
   state **Accepted**, a thread id and, with a link template, a deep link. Refresh
   the page and confirm the same investigation is still attached, and that a second
   click returns it instead of starting another thread (best effort across
   concurrent clicks; see the ledger section).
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
**Not checked** means the function skipped a check, for example because required
settings are missing. Successful token checks confirm authentication, not that
the caller can invoke the trigger or read a thread.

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
record. Duplicate protection is **best effort**, not a guarantee of one thread. Each
page has a deterministic investigation id. Before calling the trigger the function
appends a `Requested` row with a random nonce, reads the earliest `Requested` rows
back, and backs off with `in_progress` if its nonce is not first. That removes most
races, including a double click, but there is no lock across Rayfin function
replicas, ledger reads can lag an append, and clock differences can reorder the
rows. Two operators acting in the same moment on different replicas can therefore
still start two threads for one page. The effect is bounded by Review mode and the
hourly budget; if you suspect a duplicate, compare the **trigger executions** in
the SRE Agent portal with the ledger.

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
`ContractVersion`, `Nonce`, `UpdatedAt`. `Trigger` retains the display name from
the original attempt across status updates, not the trigger URL or ID.
`RequestedBy` is a salted hash, not an address. The function does not assume that the Fabric token Rayfin issues to it is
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

1. **Stop new investigations.** Remove `SRE_TRIGGER_REVIEW_VERIFIED` from Rayfin.
   The command stays disabled and the page shows the unconfigured state. Do not
   disable or delete a reused trigger with other callers.
   When you create a new trigger or move to another agent host, verify its Review
   mode and set the attestation again; an old value never carries over.
2. **Stop the Operations Agent** in Fabric.
3. **Revoke access.** `python scripts\setup-sre-agent.py --stage rollback --apply --tenant-id <tenant-id> --ledger-client-id <id> --agent-identity-client-id <id>`
   runs the matching `.drop` grants. Review and remove the caller assignments
   and any creator Administrator grant made for this deployment. Remove the
   custom role only if created for this deployment and unused. Revoke the
   caller and ledger credentials.
4. **Remove agents and functions.** Add `--delete-agents` to delete the Data Agent
   and Operations Agent only if this script created them, and `--drop-functions`
   to drop the `SreAgent*` and `OpsAgent*` functions.
5. **Ledger.** The script never drops `SreAgentInvestigations`, which holds the
   audit trail. If you must, run `.drop table SreAgentInvestigations` yourself.
6. Remove the agent, identity and read roles with
   `python scripts\provision-sre-agent.py --subscription-id <id> --stage rollback --apply --confirm-delete sre-aiops`.
   Without `--apply` it prints the steps only; with it, the script deletes only
   resources it tagged `managedBy=rti-aiops-sre-provision`, agent first. Do not
   delete an agent that hosts a trigger you need to keep: deleting the agent removes
   its data-plane items. Remove only portal items created for this deployment.

## Verification gates that remain

The repository is tested offline with fakes. These items could not be verified
without live access and are gates for the first approved deployment.

1. **Trigger authentication.** The trigger documentation says an Azure Resource
   Manager bearer token with `Microsoft.App/agents/threads/write`, while its
   troubleshooting names the SRE Agent application audience, and the API reference
   lists no authentication. The function always sends a token and allows either
   scope through `SRE_TRIGGER_TOKEN_SCOPE`. Confirm which scope your agent accepts.
2. **Review mode.** HTTP triggers default to autonomous, and the trigger's run mode
   is not visible through ARM. Confirm in the portal that this trigger is set to
   Review, then set `SRE_TRIGGER_REVIEW_VERIFIED`; confirm that its first thread
   makes no change. The function checks only that the value names the configured
   host and trigger id. It cannot see the run mode or an in-place portal edit, so
   any change to the trigger, its agent or its host requires verifying it again.
3. **Caller access.** Confirm the approved [caller](#register-the-trigger-caller)
   service principal has both thread data actions on the intended agent.
4. **Thread schema and token.** The thread response schema is not published. The
   parser is defensive and reports `Unrecognized` with the field names rather than
   guessing. The data-plane audience is `https://azuresre.dev`.
5. **Deep link.** There is no documented thread URL pattern, so the link template
   is a secret you set after copying a thread link from the portal.
6. **Eventhouse connector (stop gate).** The Azure Data Explorer connector must show
   **Connected** for the Fabric Eventhouse query URI. The tutorials describe ADX
   clusters, not Eventhouses, so this is unverified. There is no fallback: if the
   test fails after the URI and viewer grant are corrected, stop and leave the
   integration unconfigured. The **Fabric Core MCP** endpoint for workspace context
   is optional and separate.
7. **Raw table access.** Confirm in the playground that the agent has no tool that
   lists tables or reads log text. If the connector still exposes ad hoc queries,
   either accept and record that the agent identity can read raw telemetry, or move
   the agent to a read-only database or a restricted view policy approved by the
   data owner. This repository does not change table policies. The Operations
   Agent's knowledge source is the whole database, so the same decision covers it.
8. **Data Agent definition details**: schema reference style, the selected-element
   shape and publishing.
9. **Operations Agent**: knowledge source binding, playbook generation, message
   destination, start, and the identity it runs as.
10. **Region and scope**: the cross-geo approval in the order of operations above,
    and which resource groups the agent manages (the script grants only `rg-aiops`).
11. **Not browser-tested.** The UI is covered by type checks, a production build
    and logic tests. It needs a live Fabric sign-in, so exercise it once in a
    protected deployment before relying on it.
12. **Kusto semantics.** The functions bind against the real monitoring functions
    with Kusto.Language, but no query was run against a live Eventhouse. Run the
    smoke stage before trusting an answer.
13. **ARM deployment.** `provision-sre-agent.py` is tested with a fake Azure CLI and
    follows the documented `2026-07-01` schema, but `what-if` and `apply` have not run
    against Azure. A rejected property, such as a user-assigned-only identity, shows
    up in `what-if` first. The agent also needs the HTTP trigger feature enabled in
    the portal, which the stable schema does not expose.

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
