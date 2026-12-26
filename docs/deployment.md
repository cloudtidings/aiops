# Deploy the Solution

This guide creates a cloud-hosted OpenTelemetry collector, a bounded synthetic
telemetry job, a Fabric Eventhouse and an Azure Managed Grafana dashboard. No
application, local container runtime or custom container build is required.

This page uses **Bicep**. For the parallel IaC option, follow the
[Terraform deployment guide](terraform-deployment.md); choose one owner for each
Azure resource.

## Main deployment script

[`setup.sh`](../setup.sh) orchestrates the core deployment and optional integrations.
Run it with Bash (Git Bash on Windows), not `source`. It uses the existing
Azure CLI login and individual Python deployment tools. It does not sign you
in. When deploying both apps and SRE grants, it can fill missing
[ledger credentials](#sre-ledger-credentials) and run the
[guided SRE Agent integration](#sre-agent-settings). A pending SRE integration
exits with code `3` and prints a command to resume without redeploying.

Bash reads the full setup script before the first prompt or deployment step.
Edits to `setup.sh` take effect on the next run. Keep the other deployment
files unchanged during a run because setup loads them as each stage starts.

For a guided deployment, [run setup from a service principal profile](#run-setup-from-a-service-principal-profile)
or sign in to the target tenant with your user account and run:

```bash
bash setup.sh --interactive
```

Setup asks for missing IDs and shows editable defaults for the administrator
type, resource groups, region, workspace, Eventhouse and database. It then
asks about each applicable [integration stage](#integration-stages). Enter
keeps the value in brackets, including any environment override. Answer `n`
to skip a stage. Disabling AKS also skips provisioning, cluster startup,
Container Insights and RUM. To create the demo job without starting it, answer
`n` for `RUN_DEMO`.

With `ENABLE_AZMON_CATALOG=true`, setup mirrors **all current and future tables**
from the selected Log Analytics workspace. For each ready table, setup creates
or reuses an [accelerated OneLake shortcut in the target Eventhouse](#use-the-existing-eventhouse).
Use a source with [recent streaming data](#create-the-mirrored-catalog).
Review the data exposure and capacity cost before confirming. To skip
mirroring, disable all three `ENABLE_AZMON_*` stages. Operations Agent can
use OpenTelemetry before any Azure Monitor tables are available.

For Azure Monitor, press Enter for **2. Fabric Workspace Identity** (default,
same tenant, no secret) or select **1. Service Principal**.
For the connection stage, enter an existing UUID or press Enter to search
Fabric. Enter a connection name to allow creation if missing, or leave the
name blank to **reuse only**. Setup asks only for a secret **name** during
configuration, never a value. Monitoring recipient input is hidden.
Answers apply to this run only.

Review the targets, workspace grants and switches. Only `y` or `yes` at the
final prompt starts a **billable deployment**. Enter or `no` cancels before
any Azure or Fabric calls. After confirmation, the same deployment steps and
permissions as `--apply` apply.

For non-interactive use, set environment variables instead. Missing required
inputs stop `--apply`. This example enables mirroring and Operations Agent
for a **new workspace**:

```bash
export AZURE_TENANT_ID='<tenant UUID>'
export AZURE_SUBSCRIPTION_ID='<subscription UUID>'
export AZURE_DEPLOYMENT_APP_ID='<deployment application client UUID>'
export FABRIC_CAPACITY_ID='<existing active Fabric capacity UUID>'
export FABRIC_ADMIN_PRINCIPAL_ID='<Entra user or security group object UUID>'
export FABRIC_ADMIN_PRINCIPAL_TYPE='User'  # Use Group for a security group.
export RESOURCE_GROUP='rg-observability'
export DEMO_RESOURCE_GROUP='rg-observability-demo-apps'
export LOCATION='australiaeast'
export WORKSPACE_NAME='WKS-Observability'
export EVENTHOUSE_NAME='Observability'
export KUSTO_DATABASE='Observability'
export GRAFANA_ADMIN_PRINCIPAL_ID='<Entra administrator object UUID>'
export LOG_ANALYTICS_RESOURCE_GROUP='<source resource group>'
export LOG_ANALYTICS_WORKSPACE='<source Log Analytics workspace name>'
export AZMON_CONNECTION_NAME='<Fabric connection name>'
export AZMON_CATALOG_NAME='<Fabric mirrored catalog name>'

# Create the synthetic job without starting it. Set RUN_DEMO=true to start it.
export RUN_DEMO=false
export DEPLOY_KEY_VAULT=false
export AZMON_AUTH_MODE=WorkspaceIdentity
export ENABLE_AZMON_IDENTITY=true ENABLE_AZMON_CONNECTION=true ENABLE_AZMON_CATALOG=true
export ENABLE_AKS=false ENABLE_RUM=false ENABLE_EVENT_HUBS=false ENABLE_APPS=false
export ENABLE_MONITORING=false ENABLE_SRE_AGENT=false ENABLE_DATA_AGENT=false
export ENABLE_SRE_GRANTS=false UPDATE_SCHEMA=false
export ENABLE_OPS_AGENT=true  # Deploy stopped, pending review.

az login --tenant "$AZURE_TENANT_ID"
bash setup.sh --plan
bash setup.sh --check-permissions
bash setup.sh --apply
```

The default invocation is an **offline plan**, not an Azure what-if. `--apply`
explicitly authorizes billable deployment. The operator needs database
administrator access for the collector grant and Grafana administration for
data-source/dashboard configuration, as well as the permissions below.
Setup prefers `python3.15`, then `python3`. Set `PYTHON` to override the
executable, for example `export PYTHON=python` in an activated virtual
environment. The scripts support Python 3.10+; CI tests 3.10 and 3.15.3.
The job and AKS Python containers default to `python:3.15.3-slim`. Set
`GRAFANA_ADMIN_PRINCIPAL_TYPE=Group` or `ServicePrincipal` when appropriate.

### Sign in and check permissions

**No service principal (SP) login is needed by default.** With
`WorkspaceIdentity`, a signed-in user runs setup and the Fabric workspace
identity reads Log Analytics. `AZURE_DEPLOYMENT_APP_ID` is still required for
the deployment app's separate Contributor grants on the Fabric workspace and
the Azure demo resource group. It identifies the app but does not authenticate it.

Only the Azure Monitor connection and catalog stages in `ServicePrincipal`
mode require `FABRIC_SP_PROFILE`. It points to the Azure CLI directory signed
in as the deployment app, so setup can verify its tenant and client ID and
call Fabric as that app. If `AZURE_CONFIG_DIR` already selects that SP,
`export FABRIC_SP_PROFILE="$AZURE_CONFIG_DIR"` reuses it without a second login.

To sign in as a specific deployment user, select a separate Azure CLI directory
and use [device code sign-in](https://learn.microsoft.com/cli/azure/authenticate-azure-cli-interactively).
Open the displayed link in a private browser window, choose **Use another
account** if prompted, sign in as the intended user and verify the result:

```bash
export AZURE_CONFIG_DIR="$HOME/.azure-aiops-user"
az login --tenant "$AZURE_TENANT_ID" --use-device-code
az account show --query '{user:user.name,type:user.type,tenant:tenantId}' -o table
```

#### Run setup from a service principal profile

Use this option **instead of** the deployment user login above. In Bash (Git Bash
on Windows), replace the three placeholders and sign in to an isolated Azure
CLI profile. `AZURE_CONFIG_DIR` selects the identity that runs `setup.sh`.
An SP deployment with mirroring must explicitly select `ServicePrincipal`;
setting `FABRIC_SP_PROFILE` alone does not change the authentication mode.
The SP needs the [deployment permissions](#prerequisites) for your selected stages.

```bash
export AZURE_TENANT_ID='<tenant UUID>'
export AZURE_SUBSCRIPTION_ID='<subscription UUID>'
export AZURE_DEPLOYMENT_APP_ID='<application client UUID>'

export AZMON_AUTH_MODE=ServicePrincipal
export KEY_VAULT_READER_PROFILE="${KEY_VAULT_READER_PROFILE:-${AZURE_CONFIG_DIR:-$HOME/.azure}}"
export FABRIC_SP_PROFILE="$HOME/.azure-aiops-sp"
export AZURE_CONFIG_DIR="$FABRIC_SP_PROFILE"

(
  set +x
  if ! IFS= read -rsp 'Client secret value: ' sp_secret || [[ -z "$sp_secret" ]]; then
    printf '\nNo secret entered. Sign-in cancelled.\n' >&2
    exit 1
  fi
  printf '\n' >&2
  printf '%s' "$sp_secret" | az login --service-principal \
    --username "$AZURE_DEPLOYMENT_APP_ID" --tenant "$AZURE_TENANT_ID" \
    --password=@- --output none
) &&
az account set --subscription "$AZURE_SUBSCRIPTION_ID" &&
az account show --query '{type:user.type,clientId:user.name,tenant:tenantId,subscription:id}' -o table
```

At `Client secret value:`, paste the **value** from the app registration,
not the secret ID or your user password, then press Enter. Bash hides the
input. `--password=@-` reads it from standard input, keeping it out of shell
history and process arguments. The subshell discards the variable on exit.

`AADSTS7000216` means Entra received no client credential. Retry the whole
parenthesized block in an interactive terminal. In Git Bash, use **Shift+Insert**
if Ctrl+V does not paste. Verify `servicePrincipal`, the client ID, tenant and
subscription before continuing. Keep the CLI profile private.

For [certificate sign-in](https://learn.microsoft.com/cli/azure/authenticate-azure-cli-service-principal),
replace the parenthesized block with `az login --service-principal --username "$AZURE_DEPLOYMENT_APP_ID" --tenant "$AZURE_TENANT_ID" --certificate "$SP_PEM" --output none`
using a protected PEM containing the private key and certificate.

For **Operations Agent** (enabled by default), select a separate Azure CLI
directory signed in as a user in the same tenant. The user needs permission to
create or update the agent in the target workspace and read the KQL database.
Skip this step if you disable the agent. To choose a specific user without
changing the deployment login, run in the same Bash session:

```bash
export OPS_AGENT_PROFILE="$HOME/.azure-aiops-ops-user"
AZURE_CONFIG_DIR="$OPS_AGENT_PROFILE" az login --tenant "$AZURE_TENANT_ID" \
  --use-device-code --allow-no-subscriptions --output none
AZURE_CONFIG_DIR="$OPS_AGENT_PROFILE" az account show \
  --query '{user:user.name,type:user.type,tenant:tenantId}' -o table
```

Verify `type` is `user` and the user and tenant are correct. Setup checks
the profile and delegated Fabric token before writes. Only the Operations
Agent stage runs under this user; the KQL, grants and Data Agent stages still
use the deployment login. Setup never selects the Key Vault reader implicitly.

From the repository root, run:

```bash
bash setup.sh --interactive
```

Choose the stages you need. Keep **Service Principal** for Azure
Monitor mirroring. The connection stage still needs a signed-in user in
`KEY_VAULT_READER_PROFILE`, and Rayfin apps require a separate user sign-in.

For **non-interactive setup**, first set the variables in the example above,
skip the deployment user login and use the SP profile and mode above. For a
new connection also set the [vault and secret names](#create-the-azure-monitor-connection).
Run `bash setup.sh --plan`
and `bash setup.sh --check-permissions` in that session. After reviewing the
results, run `bash setup.sh --apply` to deploy without a confirmation prompt.

To switch back to the saved user profile, run
`export AZURE_CONFIG_DIR="$KEY_VAULT_READER_PROFILE"` and verify `az account show`.
Keep `AZMON_AUTH_MODE=ServicePrincipal` and `FABRIC_SP_PROFILE` to use the
SP **only for mirroring**, or `unset AZMON_AUTH_MODE` to restore the
Workspace Identity default.

#### Rayfin token storage

With `ENABLE_APPS=true`, use Node.js 24 and a desktop session with an available
OS keychain. Cache the pinned CLI in the same account and shell as setup:

```bash
npx @microsoft/rayfin-cli@2.1.0 --version
```

The first invocation can download the CLI. Setup checks its encrypted storage
with a disposable profile before cloud access. This does not read your Rayfin
token cache or sign you in. Before publishing, sign in separately with
`npx @microsoft/rayfin-cli@2.1.0 login --tenant "$AZURE_TENANT_ID"`.

If the keychain check fails, use a session with Windows DPAPI, macOS Keychain
or Linux Secret Service. Rayfin also needs the native `keytar` binding, even on
Windows. If `keytar.node` is missing, `--version` alone will not repair it.
Use `npm cache npx ls` and `npm cache npx info <key>` to identify the cache
directory for **`@microsoft/rayfin-cli@2.1.0`**. If the matching native prebuild
is cached and its install script is approved, rebuild only that dependency:

```bash
npm --prefix "<Rayfin npx cache directory>" rebuild keytar@7.9.0 --offline
bash setup.sh --check-permissions
```

Do not enable plaintext token storage. Set `ENABLE_APPS=false` to skip app
publishing and ledger credential seeding if secure storage is unavailable.

#### Rayfin app names

Setup first publishes `rti-oncall` and `rti-aiops-app`. If Fabric returns
HTTP 409 saying an **AppBackend with that exact name already exists** during
initial publication, setup retries that app once, appending the first eight
lowercase characters of the workspace ID (for example, `rti-oncall-1234abcd`).
It does not delete the conflicting item or automatically approve an overwrite.
Other errors and a failed retry stop setup.

Setup checks the active item before registering the live callbacks and uses
the same name for the second publish. Reruns reuse the alternate recorded in
the app's local `rayfin/.deployments.json` for that workspace and tenant.
If the registry is ambiguous or the target differs, check the deployment
record and Rayfin sign-in before retrying. Do not edit the registry by hand.

A new item has its own hosting URL and does not inherit Rayfin secrets.
Use the [new hosting URL](mock-apps.md#deploy-to-fabric-with-rayfin) and
configure the required secrets on that item. The [ledger step](#sre-ledger-credentials)
and [agent setup](#sre-agent-settings) keep existing values.

#### Permission checks

`bash setup.sh --plan` is offline and installs nothing. `--check-permissions`,
`--apply` and confirmed `--interactive` runs check local tools before contacting
Azure or Fabric. **These checks can install local dependencies** in the active
Azure CLI profile (`AZURE_CONFIG_DIR`). `--check-permissions` makes no cloud changes.

- Install Azure CLI and Python 3.10+ yourself. Setup runs `az bicep install`
  if `az bicep version` fails.
- Setup uses built-in Container Apps commands when available. It installs the
  `containerapp` extension only if `az containerapp show` or, with `RUN_DEMO=true`,
  `az containerapp job start` is unavailable.
- With `DEPLOY_GRAFANA=true`, setup installs the `amg` extension if
  `az grafana data-source list` is unavailable.
- With `ENABLE_RUM=true`, setup uses the built-in `az resource show` to read
  the Application Insights connection string. No `application-insights`
  extension or preview package is required.
- AKS, including reuse of an existing cluster, needs `kubectl`, Helm and
  [Microsoft Azure kubelogin](https://azure.github.io/kubelogin/) with
  `convert-kubeconfig --login azurecli` support. These probes do not contact
  a cluster or change your kubeconfig.
- Monitoring KQL needs Node.js 24+. Apps also need `npm`, `npx` and
  [Rayfin token storage](#rayfin-token-storage). The checks do not download
  or sign in to Rayfin.

Setup does not upgrade working tools. It rechecks each command after installation
and stops before cloud checks if installation or verification fails. If blocked,
check download access and write permissions for the active CLI profile, then
retry `bash setup.sh --check-permissions` in the same shell.

Once the local checks pass, setup shows each check stage on standard error
as it reads the selected profiles, provider and resource state, effective Azure actions,
Fabric roles, capacity or workspace, database administration and enabled
integration prerequisites. It neither switches the active subscription nor
reads secret values. Ctrl+C cancels preflight with exit code 130 before any
cloud changes. On failure, setup sends the report to standard error.
Each `BLOCKED:` reason appears directly below the `Permission check:` count.
Resolve those errors and rerun `bash setup.sh --check-permissions` with the
same settings before deploying. `UNVERIFIED` items do not stop deployment,
but review tenant policies, conditional grants, private reachability and rights
on not-yet-created resources. Passing is not proof that writes will succeed.

Entra directory lookups use the active Azure CLI tenant. If preflight reports
an active tenant mismatch, select the subscription in the deployment profile
with `az account set --subscription "$AZURE_SUBSCRIPTION_ID"` and retry.

If `az ad sp list` reports `TokenCreatedWithOutdatedPolicies`, Microsoft
Graph rejected the deployment login's token. `az account show` confirms
the selected tenant and subscription, not Graph access. For a **user**
login, use the same Bash session and `AZURE_CONFIG_DIR` as setup. Keep
**both slashes** before `.default`: Azure CLI appends `/.default` to the
AzureCloud Graph resource `https://graph.microsoft.com/`.

```bash
az login --tenant "$AZURE_TENANT_ID" --scope "https://graph.microsoft.com//.default" &&
az account set --subscription "$AZURE_SUBSCRIPTION_ID" &&
az ad sp list --filter "appId eq '$AZURE_DEPLOYMENT_APP_ID'" --query 'length(@)' -o tsv
```

The last command tests the same Graph lookup as setup without printing
principal details. Expect `1` before retrying `bash setup.sh --check-permissions`.
If it returns `0`, verify the application client ID and tenant. If the IDs
were entered only at interactive setup prompts, set them in this shell first.

For a **service principal** deployment, repeat the
[service principal sign-in](#run-setup-from-a-service-principal-profile)
instead of signing in as a user, then repeat the Graph lookup. If the
challenge persists after sign-in, ask your Entra administrator to review
the Azure CLI sign-in for Microsoft Graph and its Conditional Access results.

Preflight reads the subscription's provider list from Azure Resource Manager
(ARM) with a 60-second HTTP timeout per request, instead of starting Azure CLI
for each provider. Missing, duplicate or invalid registration states block
deployment. Apply still rechecks each provider before registering it.
To check one provider in the current Bash session:

```bash
az provider show --namespace Microsoft.ManagedIdentity \
  --subscription "$AZURE_SUBSCRIPTION_ID" --query registrationState -o tsv
```

`Registered` means no registration is needed. If an ARM read fails,
check the reported DNS, timeout, certificate or
response error. The deployment Python interpreter also needs HTTPS access to
`management.azure.com` and must trust the certificate chain presented to it.

After preflight, **every deployment** creates
`WORKSPACE_NAME` on `FABRIC_CAPACITY_ID` if missing, or reuses the matching
workspace. Set `WORKSPACE_ID` only to pin an existing workspace. An ID, name
or capacity mismatch stops setup; it never replaces or moves that workspace.
Setup pins the verified workspace ID for app and monitoring checks, Eventhouse
and database provisioning, RUM schema updates and Fabric agent deployment.

Use the exact plain-text display name. Setup rejects blank names and terminal
control characters, including arrow-key escape sequences. If a previous run
showed `\u001b` in `fabricWorkspace`, verify the existing workspace by ID
before retrying. Correct its display name if necessary, then set `WORKSPACE_ID`
and the matching `WORKSPACE_NAME` to avoid creating another workspace.
Run `bash setup.sh --check-permissions` again. A Fabric `InternalError` alone
does not identify the cause; check the identity status and workspace Admin
access before retrying provisioning.

Both workspace grants are required, even with Azure Monitor disabled:

| Input | Fabric workspace access |
| --- | --- |
| `AZURE_DEPLOYMENT_APP_ID` | **Contributor** for the existing deployment service principal. Setup resolves the application **client ID** to its service principal **object ID** in the selected tenant. It does not create an app or service principal. |
| `FABRIC_ADMIN_PRINCIPAL_ID` | **Admin** for this explicit Entra **object ID**. `FABRIC_ADMIN_PRINCIPAL_TYPE` defaults to `User`; set `Group` for a security group. This does not assign a tenant administrator role or infer an admin from the CLI login. |

Do not use the Fabric workspace identity as the administrator. If preflight
reports a type mismatch, verify the intended administrator's object ID and set
`FABRIC_ADMIN_PRINCIPAL_TYPE=User` or `Group` to match. If Fabric returns
multiple assignments for the same principal, review **Manage access** in the
selected workspace. Neither case means the caller needs a higher role.

Setup adds missing grants, upgrades lower roles and preserves an existing
service principal **Member** or **Admin** role. It verifies both assignments
before checking app or monitoring data. A failed verification stops deployment.
**A later failure does not roll back the workspace or grants.** Correct the
prerequisite and rerun with the same settings. `--plan` needs neither ID and
makes no Azure or Fabric calls.

The script then registers missing providers and verifies **all six**:
`Microsoft.ManagedIdentity`, `Microsoft.Dashboard`, `Microsoft.App`,
`Microsoft.OperationalInsights`, `Microsoft.Insights`, and `Microsoft.Fabric`.
It verifies registration before creating Azure resources. Additional providers
are registered for enabled AKS/Event Hubs stages and, for the private vault,
`Microsoft.KeyVault` and `Microsoft.Network`.

Before deploying Bicep, setup checks `RESOURCE_GROUP` and
`DEMO_RESOURCE_GROUP` in the selected subscription. It creates only missing
groups in `LOCATION` and reuses existing groups without updating them. A failed
or inconclusive lookup stops the deployment. `--plan` makes no Azure calls.

`--check-permissions` reports planned group creation and grants without applying
them. On apply, [demo access setup](../scripts/setup-demo-access.py) checks
the deployment service principal's direct and inherited Azure **Contributor**
or **Owner** access. If neither is present, it grants and verifies **Contributor**
on `DEMO_RESOURCE_GROUP` only. It stops on unverified or conditional access
rather than overriding a restriction. This group grant does not confer role
assignment rights or [Kubernetes access](#aks-provisioning).

The monitoring resource group contains Grafana, the collector managed identity,
Container Apps environment and collector.
The **synthetic job and optional AKS cluster** use `DEMO_RESOURCE_GROUP`; AKS
creates its own managed node resource group beneath that naming convention.
The job references the monitoring group's existing Container Apps environment,
retaining internal collector access and shared platform diagnostics. Resource
groups separate resource ownership, not network access. Both groups must differ
and use the same subscription and workload region. Fabric items remain in the
dedicated Fabric workspace.

#### Log Analytics for platform diagnostics

Set `LOG_ANALYTICS_WORKSPACE` and `LOG_ANALYTICS_RESOURCE_GROUP` to use one
workspace in the selected subscription for Container Apps diagnostics, AKS
Container Insights, optional RUM Application Insights and Azure Monitor mirroring.
Both the platform and AKS collection rules use the workspace's ARM resource ID,
not the `LOG_ANALYTICS_WORKSPACE_ID` customer GUID. The workspace selection
applies even with mirroring disabled.

- **Existing workspace:** setup reuses it without redeploying it or changing
  its settings. For the default diagnostic setting, the deployment login needs
  [destination permissions](https://learn.microsoft.com/azure/azure-monitor/logs/manage-access#azure-rbac)
  (`workspaces/read` and `workspaces/sharedKeys/action`), not `workspaces/write`.
- **Not found (HTTP 404):** setup creates the named workspace in that group
  in `LOCATION` with 30-day retention. This requires deployment and
  `Microsoft.OperationalInsights/workspaces/write` permissions there. A group
  other than `RESOURCE_GROUP` or `DEMO_RESOURCE_GROUP` must already exist.
  A pinned customer GUID or an enabled connection pinned to an existing ID
  blocks creation. Denied or inconclusive lookups stop setup before writes.
- **No workspace name:** with all `ENABLE_AZMON_*` stages disabled, setup uses
  the generated platform workspace in `RESOURCE_GROUP`.

`--plan` is offline. Use `--check-permissions` to see whether setup will reuse
or create the workspace. Switching destinations does not delete an old workspace.

**Optional platform data collection rule (DCR).** Leave `PLATFORM_DCR_NAME`
unset to use the `platform-logs` diagnostic setting. To use
[Platform Logs Export (preview)](https://learn.microsoft.com/azure/azure-monitor/data-collection/platform-logs-collect)
instead, set the name before running setup:

```bash
export PLATFORM_DCR_NAME='aiops-platform-logs'
bash setup.sh --check-permissions
```

Setup looks up the rule in the **workspace's resource group**, not the
collector's group. Only a 404 triggers creation there, in the workspace's
region. With a generated workspace, both resources use `RESOURCE_GROUP`.
Setup reuses an existing `PlatformTelemetry` rule without editing it. The rule
must route `ContainerAppConsoleLogs` and `ContainerAppSystemLogs` to the
selected workspace. Incompatible rules and failed reads stop setup.

The deployment login needs rule read access and
`Microsoft.Insights/dataCollectionRuleAssociations/write` on the Container Apps
environment. Only creation needs deployment permissions and
`Microsoft.Insights/dataCollectionRules/write` in the workspace group.
RUM's diagnostic export and OpenTelemetry ingestion into Fabric are separate.

**Switching routes:** incremental deployments don't remove an old diagnostic
setting or DCR association. Disable the overlapping diagnostic logs before
switching to a DCR, or remove the old association before switching back, to
avoid duplicate ingestion.

Fabric [creates a default KQL database](https://learn.microsoft.com/en-us/fabric/real-time-intelligence/create-eventhouse#create-an-eventhouse)
with the Eventhouse name. Setup uses `Observability` for both. Leave
`KUSTO_DATABASE` unset to follow a custom `EVENTHOUSE_NAME`, including a name
entered interactively. Only specify a different database name if you want to
create or reuse a separate database.

Setup accepts letters, digits, underscores, periods and hyphens in
`EVENTHOUSE_NAME` and `KUSTO_DATABASE`. For AKS, the database name must start
with a letter or digit and fit within 260 characters. When both `ENABLE_APPS`
and `ENABLE_SRE_GRANTS` are enabled, the SRE ledger requires the same starting
character and a maximum of 128 characters. The offline plan checks these limits.

**Existing deployments:** check the Eventhouse and database in `--plan`
before applying. To keep the existing target, set both variables to the
original names. Changing the names can create a new Eventhouse; it does not
rename, migrate or delete existing resources, data or grants.

After workspace access and resource group setup, deployment proceeds through
the Azure foundation, Eventhouse and database bootstrap, verified Database
Ingestor grant, optional on-call access setup, collector runtime, separate job,
and dashboards.
[`grant-collector-ingestion.py`](../scripts/grant-collector-ingestion.py)
checks the collector's exact application and tenant IDs before granting access.
It reuses a verified grant on retry. If the grant is missing, it adds it and
checks again. An inconclusive check stops setup before the collector can start.

Fabric may report `Database <item-ID> Ingestor` instead of using the database
display name. Setup recognizes the selected database's internal ID from
`current_database()` when checking Ingestor, Viewer and Admin roles. If an
earlier run stopped at collector verification, rerun setup with the same
settings. No broader role is needed.

With `ENABLE_APPS=true`, on-call setup checks the Fabric target after the
collector grant. `Cannot reach the Fabric API` indicates a connection failure,
not a rejected grant. The client retries interrupted Fabric reads up to twice,
but does not replay writes after a lost response. If the failure persists,
check the reported DNS, HTTPS proxy or TLS issue for `api.fabric.microsoft.com`
in the same shell and Python environment. Review existing resources and grants
before rerunning setup with the same settings. Do not disable certificate checks.

The script reads resource IDs and endpoints from deployment outputs instead of
hard-coding them. Results and optional AKS state are in the ignored `output/`
directory; `OUTPUT_DIR` can override it except when deploying the apps.
Protect and retain that directory. The setup script no longer needs Terraform
or a Terraform backend, including for AKS provisioning.

#### Event Hubs receiver

For full setup, leave `FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID` **unset**.
Setup discovers the Fabric workspace identity's Entra service principal
**object ID** ([`workspaceIdentity.servicePrincipalId`](https://learn.microsoft.com/rest/api/fabric/core/workspaces/get-workspace)).
This is not the workspace UUID, the identity's application/client ID, the
deployment app ID or the administrator ID.

If the identity is missing, preflight reports a plan to provision it only with
`AZMON_AUTH_MODE=WorkspaceIdentity` and `ENABLE_AZMON_IDENTITY=true` (the
defaults). Otherwise, Event Hubs needs an existing workspace identity.
Setup checks the selected workspace again immediately before assigning
**Azure Event Hubs Data Receiver** on the hub.

Set `FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID` only to require a specific existing
identity. A mismatch blocks setup. Verify `WORKSPACE_NAME`, `WORKSPACE_ID`
(if set) and `FABRIC_CAPACITY_ID` before correcting the value or returning to
automatic discovery in the same Bash session:

```bash
unset FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID
bash setup.sh --check-permissions
```

### Optional private Key Vault

For Service Principal mirroring, set `DEPLOY_KEY_VAULT=true` or opt in during
interactive setup. This is off by default and incompatible
with Workspace Identity mirroring.
The [vault helper](../scripts/setup-key-vault.py) runs after resource group
creation. It uses [Bicep](../infra/optional/key-vault.bicep) with
[`@onlyIfNotExists()`](https://learn.microsoft.com/azure/azure-resource-manager/bicep/resource-declaration#onlyifnotexists)
(Bicep 0.38.3+) to avoid replacing resources.

| Variable | Selection |
| --- | --- |
| `AZURE_KEY_VAULT_NAME`, `AZURE_KEY_VAULT_SECRET_NAME` | Globally unique vault name and the name of the secret for the existing deployment SP. |
| `KEY_VAULT_VNET_RESOURCE_GROUP`, `KEY_VAULT_VNET_NAME`, `KEY_VAULT_SUBNET_NAME` | Existing VNet and non-delegated subnet in this subscription with a private IP available. The endpoint uses the VNet region. Setup does not change the subnet. |
| `KEY_VAULT_DNS_RESOURCE_GROUP` | Optional group containing an existing `privatelink.vaultcore.azure.net` zone linked to this VNet with registration off. Leave empty to create or reuse the zone and link in `RESOURCE_GROUP`. |

The Standard RBAC vault has public access disabled, soft delete and purge
protection enabled. Setup refuses unrelated vaults, incompatible endpoint
bindings and unapproved connections. The deployer needs vault and secret
resource writes, private endpoint creation and approval, subnet join and
appropriate DNS zone, link and VNet join permissions. The connection reader
must have private routing and DNS resolution to the vault.

Only if the secret is missing, supply an **existing** SP credential at the
hidden prompt after confirmation, or pipe one line from a protected secret
source to `bash setup.sh --apply` in automation. Do not put it in a file,
command argument or deployment variable. The [secret template](../infra/optional/key-vault-secret.bicep)
receives a secure parameter through standard input and never outputs or
replaces the value. No Entra credential is generated or rotated. Only a
**new** SP connection with this vault grants the reader user **Key Vault
Secrets User** on the named secret, requiring role assignment write there.
Allow time for private DNS and RBAC propagation before retrying a failed read.

### Integration stages

In all modes, unset stage switches except `DEPLOY_KEY_VAULT` and
`START_AKS_IF_STOPPED` default to `true`,
**including AKS provisioning, demo job execution and schema updates**.
Configure the required inputs or explicitly
disable unwanted stages before `--apply`. Disable RUM if you disable AKS.

For a new workspace, start with the [example settings](#main-deployment-script). Mirroring needs
an existing Log Analytics source; creating the Fabric workspace does not
generate source telemetry. The following stages run **after** workspace
access is verified:

- **Apps:** set `ONCALL_PRINCIPAL_ID` to an approved Entra object ID and
  `ONCALL_PRINCIPAL_TYPE` to `Group` (default) or `User`. After database
  bootstrap, setup prepares and verifies the four [on-call tables](../fabric/oncall.kql),
  then grants and verifies **Database Viewer** and **Table Ingestor** on
  `OnCallRoster` only. It does not infer the audience from the deployer or
  grant database-wide ingestion. Review [user access](mock-apps.md#rti-aiops-real-user-roster).
- **RTI AIOps, monitoring, Data Agent, Operations Agent or SRE grants:**
  setup installs [shared KQL functions](aiops-monitoring.md#4-install-kql-pin-the-inventory-then-opt-in-the-app)
  that combine OpenTelemetry with each available `AppRequests`, `AppTraces`
  and `ContainerLogV2` external table. After database bootstrap and any
  [catalog sync](#use-the-existing-eventhouse), setup checks the three `OTEL*`
  tables and probes each registered mirror. Missing mirrors report `no-data`;
  an unreadable table or incompatible schema stops setup. These checks use
  the deploying identity, not the identities of other readers.

| Variable | Behavior and additional requirements |
| --- | --- |
| `DEPLOY_GRAFANA` | Defaults to `true`; installs the `amg` CLI extension if needed, provisions Grafana, configures the managed-identity data source, and imports the three dashboards. Set `false` to omit it. |
| `DEPLOY_FABRIC_DASHBOARDS` | Defaults to `true`; publishes the baseline native dashboards. |
| `RUN_DEMO` | Starts one manual job in the demo group. It does not wait for telemetry acceptance. |
| `UPDATE_SCHEMA` | Defaults to `true`; applies the reviewed baseline schema to an existing database. Set `false` to reuse the existing schema unchanged. |
| `ENABLE_AKS` | Grants [cluster access](#aks-provisioning) to the setup login and deployment app, then installs the chart. Requires Helm, kubectl and kubelogin. |
| `PROVISION_AKS` | Defaults to `true`: provisions the [Bicep cluster](../infra/optional/aks-demo.bicep) with `AKS_ADMIN_PRINCIPAL_ID`. Set `false` to reuse `AKS_CLUSTER` in the demo group. Specify its name for preflight too. Reuse requires Azure RBAC for Kubernetes in the selected tenant, a reviewed `AKS_HELM_VALUES` file and existing collector federation. |
| `START_AKS_IF_STOPPED` | Defaults to `false`. With `ENABLE_AKS=true`, opt in to [start the selected cluster](#aks-provisioning) on apply if it is stopped. **Compute charges resume.** Applies to both provisioning and reuse. |
| `ENABLE_AKS_CONTAINER_INSIGHTS` | Defaults to `true` only when setup provisions AKS. Set `false` to skip [billable container log collection](#aks-provisioning). Setup leaves monitoring on reused clusters unchanged. |
| `ENABLE_RUM` | Requires AKS; deploys Application Insights, diagnostic export, the RUM Event Hubs bridge, schema, and dashboard. See [RUM privacy and costs](rum.md). |
| `ENABLE_EVENT_HUBS` | Deploys only the optional broker foundation. The [receiver identity](#event-hubs-receiver) is discovered automatically. This does **not** implement Eventstream/Kafka ingestion or projections. |
| `ENABLE_APPS` | Requires the on-call prerequisites above, [Rayfin setup and user sign-in](#rayfin-token-storage) and permission to create or update the Entra SPA registration. Installs shared KQL, deploys both apps, configures live access, then redeploys. RTI AIOps uses `combined` even when catalog sync or Activator deployment is disabled. See [the app guide](mock-apps.md). |
| `AZMON_AUTH_MODE` | `WorkspaceIdentity` (default) or `ServicePrincipal`. Controls every enabled Azure Monitor stage, not the two independent Fabric bootstrap grants. |
| `ENABLE_AZMON_IDENTITY` | Grants and verifies the connection-creation role and **Reader** for table discovery on the selected Log Analytics workspace for the deployment SP or the Fabric workspace identity. Provisions the latter if missing. Does not create credentials. |
| `ENABLE_AZMON_CONNECTION` | Automatically find and reuse a matching connection. Set `AZMON_CONNECTION_ID` to pin one or `AZMON_CONNECTION_NAME` to allow creation if missing. Both modes [ensure connection Owner](#create-the-azure-monitor-connection) for the deployment app and Fabric admin. SP mode also grants the Key Vault reader Owner and needs vault and secret names for creation. |
| `ENABLE_AZMON_CATALOG` | Mirrors **all current and future tables** at the root scope, creates missing accelerated shortcuts and verifies reads in the [existing Eventhouse](#use-the-existing-eventhouse). Set `AZMON_CATALOG_NAME` and, for SP mode only, `FABRIC_SP_PROFILE`. Without the connection stage, also supply `AZMON_CONNECTION_ID` and `LOG_ANALYTICS_WORKSPACE_ID` (customer GUID). |
| `ENABLE_MONITORING` | Installs monitoring KQL and reconciles **stopped** rules. Requires Node.js 24+ and approved `AIOPS_EMAIL` and `AIOPS_TEAMS` recipients. Delivery canary and enabling notifications remain separate approvals. |
| `ENABLE_SRE_AGENT` | Provisions and verifies the Azure SRE Agent in the monitoring group. Interactive setup retrieves the plan digest and region for [your approval](#sre-agent-approval-and-identity). The SRE portal gates remain separate. |
| `ENABLE_DATA_AGENT`, `ENABLE_OPS_AGENT` | Install prerequisite monitoring/SRE KQL and deploy the requested Fabric agents. Require Node.js 24+ and the OpenTelemetry schema, not a populated mirror. Operations Agent defaults to `true` and stays [stopped pending portal review](sre-agent.md#6-operations-agent). |
| `OPS_AGENT_PROFILE` | Azure CLI directory for the Operations Agent user, not a username. Leave blank to use the current user. Required when the deployment login is a service principal and `ENABLE_OPS_AGENT=true`. |
| `ENABLE_SRE_GRANTS` | Installs prerequisite KQL and verifies ledger writer and agent reader grants, adding missing ones. Supply the [ledger app's client ID](sre-agent.md#register-the-sre-ledger-writer) in `SRE_LEDGER_CLIENT_ID`. Setup discovers `SRE_AGENT_IDENTITY_CLIENT_ID` when provisioning the agent. With `ENABLE_APPS=true`, it also [sets up the ledger credentials](#sre-ledger-credentials) and [checks the integration](#sre-agent-settings). |

All Azure Monitor stages require `AZURE_DEPLOYMENT_APP_ID`,
`LOG_ANALYTICS_RESOURCE_GROUP` and `LOG_ANALYTICS_WORKSPACE`. The connection
stage checks any supplied `LOG_ANALYTICS_WORKSPACE_ID` against the source and
passes both verified IDs to the catalog in the same run. They are saved in
`$OUTPUT_DIR/azmon-connection.local.json`. A later run discovers the connection
again unless you pin its `connectionId` with `AZMON_CONNECTION_ID`.

#### Data Agent pending

If Fabric accepts the Data Agent create (`202`) but the operation status GET
returns `404 NotFound`, setup checks the workspace again instead of repeating
the create. A matching agent must pass the usual ownership and
[draft verification checks](sre-agent.md#5-data-agent). If the lookup succeeds
but finds no matching agent, the standalone stage exits with code `3` without
publishing. Setup reports **Data Agent pending** and continues with the enabled
Operations Agent, demo job and final catalog sync. This does not confirm that
the Data Agent was created. Permission errors, failed operations, naming
conflicts and invalid definitions still stop setup.

Check the target workspace for `aiops-dataagent` before retrying. From the
repository root in Bash with the same deployment login, run the printed
`--stage data-agent --apply` command. It preserves the selected workspace ID,
Eventhouse and database and checks for an existing agent before creating one.
There is no need to rerun the full deployment.

#### SRE Agent approval and identity

With `ENABLE_SRE_AGENT=true`, `bash setup.sh --interactive` shows the offline
plan for the selected subscription, monitoring group, region and agent name.
Review the roles, [data residency, model and cost](sre-agent.md#order-of-operations-and-the-region-gate).
Approving this plan supplies its digest and region for this run only. The final
deployment confirmation is separate. Declining either stops before cloud calls.

For `--apply`, set `AZURE_SUBSCRIPTION_ID` and run `bash setup.sh --plan`
with the same deployment settings. After review, export the displayed
`SRE_REVIEWED_SHA256` and `SRE_APPROVED_REGION`. Missing or mismatched values
stop setup before cloud calls. Regenerate and review the plan after changes.
`--check-permissions` does not require approval.

With `ENABLE_SRE_AGENT=true` and a user signed in to Azure CLI, preflight
reports [portal access](sre-agent.md#sre-agent-portal-access) for that user
on the selected agent. It checks viewing threads and sending messages
separately. If the agent doesn't exist yet, setup defers the check until
verification after provisioning. Missing, conditional or unreadable access
is `UNVERIFIED`, not a deployment blocker. Preflight never assigns roles.

For an existing agent, preflight and verification also look for the exact
HTTP trigger name `aiops-http-trigger` (override with `SRE_TRIGGER_NAME`).
They check the URL against the agent, enabled state, Review mode and RTI prompt
without printing the URL or creating, editing or invoking the trigger.
`RTI prompt differs` means the trigger exists. [Test the Eventhouse connector
and all six Kusto tools](sre-agent.md#3-azure-sre-agent-portal-configuration-portal-gate)
before approving a prompt update in guided setup. A person must still verify
Review mode. ARM provisioning alone does not verify RTI AIOps integration.

For a **new agent only**, the approved deployment verifies the signed-in
human creator against Azure and ensures **SRE Agent Administrator** on that
agent only. This grant is included in the plan digest but happens after ARM
deployment. Updates, adoption and service-principal deployments skip it.
It does not authorize the [RTI AIOps trigger caller](sre-agent.md#register-the-trigger-caller).

After provisioning, setup verifies the agent's attached managed identity and
prints its **client ID** as `SRE_AGENT_IDENTITY_CLIENT_ID`. Leave it unset
for automatic discovery. With `ENABLE_SRE_GRANTS=true`, setup uses this ID for
database Viewer and stops before grants if a supplied ID differs. If provisioning
is disabled, supply the existing agent identity's client ID yourself.

#### SRE ledger credentials

With **both** `ENABLE_APPS=true` and `ENABLE_SRE_GRANTS=true`, setup runs
[the ledger helper](../scripts/setup-sre-ledger.py) after deploying RTI AIOps
and applying the database grants. It checks that the active item matches the
[selected name](#rayfin-app-names), workspace and tenant. Use the client ID of
a dedicated single-tenant app, not the deployment app. Do not supply a secret value.

Setup lists secret names and fills missing `SRE_TENANT_ID` from `AZURE_TENANT_ID`,
`SRE_LEDGER_CLIENT_ID` from the installer input, and `AIOPS_KQL_QUERY_URI` and
`AIOPS_KQL_DATABASE` from the verified Eventhouse in the same Fabric workspace.
Only if `SRE_LEDGER_CLIENT_SECRET` is absent does it append
a **365-day** Entra secret named `SRE_LEDGER_RAYFIN` and send its value directly
to Rayfin over standard input. It never resets existing Entra passwords.

The Rayfin login needs permission to list and set secrets. The Azure CLI
identity needs [permission to manage credentials on the ledger registration](https://learn.microsoft.com/graph/api/application-addpassword#permissions)
when creating a password, and tenant policy must allow its lifetime. These
writes are not tested by `--check-permissions`.

Reruns keep existing values. Rayfin exposes names, not values, so setup cannot
check existing credentials or rotate them at expiry. Rotate before the reported
date. If upload fails, setup attempts to revoke only the new password. Check
Entra and Rayfin for partial changes before retrying.

#### SRE Agent settings

With `ENABLE_APPS=true` and `ENABLE_SRE_GRANTS=true`, `bash setup.sh --interactive`
runs [guided integration](sre-agent.md#guided-integration) at the end of the
selected deployment stages. Use an Azure CLI **user** login in the target
tenant and subscription, the same active Rayfin item and an interactive
terminal. The installer checks the selected agent, Eventhouse schema, recent
logs and requests, and actual database grants before offering these steps:

1. **Operators and caller.** At the masked `SRE_OPERATORS` prompt, enter
   approved Fabric sign-in emails separated by commas. An `@domain` entry
   admits the entire domain. Specify the dedicated `SRE_CALLER_CLIENT_ID` or
   inspect the unique `<agent-name>-trigger-caller` match. `CREATE` registers
   a missing single-tenant app and service principal. `USE` selects the
   verified app. `SAVE` adds only missing settings. If both caller settings
   are absent, setup appends a 365-day `SRE_CALLER_RAYFIN` credential, uploads
   it via stdin and attempts to revoke only that new key if upload fails.
2. **Connector and tools.** [Create or verify the connector in the portal](sre-agent.md#3-azure-sre-agent-portal-configuration-portal-gate).
   Confirm the exact database, managed identity, hidden visibility and
   **Connected** test. `INSTALL` fills empty custom instructions and installs
   missing bounded Kusto tools. Test all six and confirm their attachments.
3. **Trigger and access.** Approve a first Review trigger or a prompt-only
   repair of the named trigger. Confirm **On** and **Review** in the portal.
   `GRANT` separately authorizes [thread read/write](sre-agent.md#register-the-trigger-caller)
   on this agent only, not the resource group. Setup reads changes back
   before offering to save the verified `SRE_TRIGGER_URL` and the derived
   `SRE_TRIGGER_REVIEW_VERIFIED` record, last. You do not enter a separate
   verification value. Setup never invokes the trigger.
4. **Runtime.** When prompted, sign in as an approved operator in the selected
   RTI AIOps app. Open **Settings > Agent setup > Check again** and enter
   the new five-minute **Installer check** code in the terminal. Secret
   names alone cannot verify values, caller credentials or ledger access.

The Graph and Rayfin permissions described for the ledger also apply to the
caller. Setup never rotates existing settings. To repair invalid values or
an incomplete caller pair, use the masked command in **Settings > Agent setup**.

For unattended `--apply`, supplying `SRE_OPERATORS` in the setup environment
opts in to filling that list. Also supply `SRE_CALLER_CLIENT_ID` to seed the
caller pair from that exact existing registration. Unattended setup never
selects an app by name, creates registrations or sets the trigger or Review
record. Do not supply a caller password, trigger URL or attestation to the installer.
The final integration check is read-only and remains **pending** without
operator confirmations. A service-principal deployment also needs a user to
finish the guided steps.

**Resume:** exit `3` means SRE integration is incomplete, not that the
deployment rolled back. Pressing Enter at either `SAVE` prompt leaves that
step pending and keeps earlier approved changes. Run the printed `--stage integrate --apply` command
from the repository root. Replace `--apply` with `--live --interactive` to
verify without writes. If only SRE infrastructure stages were selected,
their successful exit does **not** mean the app is integrated. Setup omits
the completion message for partial SRE setup, pending SRE or Data Agent
checks, or a pending catalog sync.

#### AKS provisioning

Azure rejects updates to a stopped cluster with `OperationNotAllowed`. By default,
preflight blocks before any cloud changes and prints the `az aks start` command
for the selected subscription, demo group and cluster. If a start is approved,
run that command manually or opt in for this run with the same setup settings:

```bash
START_AKS_IF_STOPPED=true bash setup.sh --check-permissions
START_AKS_IF_STOPPED=true bash setup.sh --apply
```

In interactive setup, answer `y` to `START_AKS_IF_STOPPED` and confirm the
deployment. Neither `--plan` nor `--check-permissions` starts a cluster.
For a stopped cluster, preflight checks the setup login's
`Microsoft.ContainerService/managedClusters/start/action` on that cluster.
Apply rechecks the target, starts it once if still stopped, then waits for
`Running` and `Succeeded` before AKS what-if or access grants. A timeout
does not cancel the start. Check the cluster before retrying. **Compute
charges resume on startup**, even if a later stage fails. Respect scheduled
shutdowns and [AKS guidance on restarting after a stop](https://learn.microsoft.com/azure/aks/start-stop-cluster#start-an-aks-cluster).

For AKS provisioning, `AKS_ENVIRONMENT` defaults to `demo`, `AKS_PROJECT` to
`observability`, and `AKS_ADMIN_PRINCIPAL_TYPE` to `User`.
`AKS_AUTHORIZED_IP_RANGES` accepts a JSON array of approved CIDRs.
Bicep runs an Azure what-if and refuses unsuccessful results or proposed resource
deletions before deployment. The `AKS_DEPLOYMENT` name defaults to
`observability-aks`. The Bicep system pool starts with one `Standard_D2ds_v5`
Azure Linux node and autoscales between **one and two** nodes to accommodate
pending pods such as the RUM simulator. Allow quota and compute costs for the
second node. `PROVISION_AKS=false` does not resize or enable autoscaling on a
reused cluster. The demo uses a Free control plane, ephemeral 64 GiB OS disks,
Cilium over Azure CNI overlay, Entra RBAC with local accounts disabled,
OIDC/workload identity and patch/node-image upgrades.

The cluster and its administrator grants are deployed in the demo resource group.
An explicitly scoped
[federation module](../infra/modules/aks-collector-federation.bicep) adds the
`otel-demo:otel-collector` service-account trust to the existing identity in the
monitoring group. The deploying identity needs permission in **both** groups.
The template creates neither the monitoring foundation nor its identity.
Do not deploy Bicep over a Terraform-managed cluster without a separate ownership
transfer; use `PROVISION_AKS=false` to reuse one. The
[Terraform wrapper](../infra/optional/aks-demo/main.tf) remains available for
separate manual deployments, but is not called by the setup script.

For **both new and reused clusters**, setup resolves the Azure CLI login and
`AZURE_DEPLOYMENT_APP_ID` to Entra object IDs. It grants and verifies **Azure
Kubernetes Service RBAC Cluster Admin** and **Azure Kubernetes Service Cluster
User Role** on the selected cluster only. Admin allows setup to create the
restricted namespace and manage the Helm release. This is cluster-wide access:
review both identities before applying. Matching identities share one set of
grants. Bicep still manages the configured administrator when provisioning.

Preflight checks `Microsoft.Authorization/roleAssignments/write` on an existing
cluster when grants are needed or Bicep manages the administrator. For a new
cluster, the caller must inherit this permission from the demo group or its
parent. Setup cannot grant itself that authority. On reuse, existing direct
grants need no new assignment. Azure role verification does not test the
Kubernetes API. Before applying the namespace or installing the chart, setup
runs `kubectl auth can-i create namespaces --all-namespaces --request-timeout=60s`.
Namespaces are cluster-scoped. A `no` response allows time for RBAC propagation;
three consecutive API timeouts stop setup. A discovery timeout followed by
`Kubernetes allows namespace creation` means the check recovered.

For persistent timeouts, check API server DNS and HTTPS (443) from the setup
machine, VPN or proxy routing, and any authorized IP ranges. For a `kubelogin`
error, verify that `az account show --query tenantId -o tsv` matches
`AZURE_TENANT_ID` in the same shell and Azure CLI profile used by setup.

Setup downloads fresh credentials into a temporary
directory under `OUTPUT_DIR` (default `output/`). It uses that kubeconfig for
`kubelogin`, `kubectl` and Helm, including the optional RUM upgrade, then removes
it on success or failure. If a previous run stopped at an overwrite prompt,
rerun setup with the same options. You do not need to delete or overwrite your
`KUBECONFIG` or an older `output/aks-demo.config`.

Setup enables [Container Insights](https://learn.microsoft.com/azure/azure-monitor/containers/kubernetes-monitoring-enable)
on the managed cluster, **not VM Insights**. It does not install the Dependency
Agent or modify scale set extensions. A separate AKS rule sends only
`Microsoft-ContainerLogV2` to the [selected Log Analytics workspace](#log-analytics-for-platform-diagnostics)
or the same generated platform workspace. OpenTelemetry still goes directly to
Eventhouse, even with `ENABLE_AKS_CONTAINER_INSIGHTS=false`.

Setup creates the rule in `DEMO_RESOURCE_GROUP` in the **workspace region**
and associates it with the cluster, not the nodes. The deployment identity
needs workspace read access, rule read/write and association write in the
demo group. Skipping this step does not uninstall existing monitoring.

If a node scale set update fails, compare the failed AKS deployment operation
with the **Activity Log** and deployment history in the node resource group.
An `OperationNotAllowed` error for `CustomScript` means automation tried to set
the unsupported `enableAutomaticUpgrade` flag. A `DependencyAgentLinux` failure
with exit code 51 on Azure Linux is separate: check for VM Insights onboarding.
Azure Linux is not listed in the [Dependency Agent support matrix](https://learn.microsoft.com/en-us/azure/virtual-machines/extensions/agent-dependency-linux#operating-system).
Before recreating the cluster, have the automation owners exclude AKS-managed
scale sets from these changes. Deleting a cluster does not change inherited
policy assignments or external automation.
For recovery, follow [AKS support guidance](https://learn.microsoft.com/en-us/azure/aks/support-policies#user-customization-of-agent-nodes)
rather than editing or deleting extensions directly.

To run the other stages while investigating, set `ENABLE_AKS=false`,
`PROVISION_AKS=false` and `ENABLE_RUM=false` together. This skips AKS and RUM;
it does not repair or delete the cluster.

Rerunning does not migrate or delete an older job/cluster in the monitoring
group. Review and retire those resources separately. A failure stops subsequent
stages but does not roll back successful deployments. The script reports
provisioning completion, **not** end-to-end telemetry acceptance; follow the
verification steps and integration-specific portal gates below.

Deployment has three stages: provision Azure identities and visualization,
bootstrap Fabric and grant ingestion access, then start the collector. This order
lets the collector authenticate with a managed identity from its first start.

The checked-in parameters create only a user-assigned managed identity, which has
no standalone charge. This guide explicitly enables billable Grafana and collector
resources. A new Fabric capacity is optional if an appropriate active capacity or
trial is already available. Review [cost and operations](security-and-operations.md) before
deploying. The sample has local validation; live Azure/Fabric deployment and
end-to-end acceptance have not been executed for this repository.

## Prerequisites

- A current Azure CLI and Python 3.10 or later on the deployment workstation.
  The main script [installs missing Bicep and CLI extensions](#permission-checks).
  Python uses only its standard library.
- An Azure subscription and a region supporting the selected Fabric and Managed
  Grafana services. The examples use `westeurope`; confirm availability and data
  residency for your tenant.
- Permission to check both resource groups and deploy resources in them. If
  either group is missing, the main script also requires
  `Microsoft.Resources/subscriptions/resourceGroups/write` at subscription scope.
  The demo group Contributor grant (if missing), Grafana, AKS and Event Hubs role assignments require
  `Microsoft.Authorization/roleAssignments/write` at their respective scopes;
  Contributor alone is insufficient. For a new group, the caller must inherit
  the necessary permissions, or an administrator can pre-create the group
  and grant access there. The Azure Monitor identity stage also
  needs permission to create a missing custom role definition at the source group
  and assign missing roles at the Log Analytics workspace. A subscription administrator may need
  to register the required providers: `Microsoft.ManagedIdentity`,
  `Microsoft.Dashboard`, `Microsoft.App`, `Microsoft.OperationalInsights`,
  `Microsoft.Insights`, and `Microsoft.Fabric` when creating a capacity.
- Fabric permission to create workspaces and assign the chosen capacity. The
  bootstrap identity needs Contributor or Admin permission on that capacity. The
  newly created dedicated workspace gives its creator administrative access.
- For the main script, permission to read the deployment service principal in
  Entra and **Member** or **Admin** on an existing workspace to
  [list workspace roles](https://learn.microsoft.com/rest/api/fabric/core/workspaces/list-workspace-role-assignments).
  Workspace **Admin** is required to provision a missing workspace identity,
  [add an Admin](https://learn.microsoft.com/en-us/rest/api/fabric/core/workspaces/add-workspace-role-assignment)
  or [upgrade a role](https://learn.microsoft.com/en-us/rest/api/fabric/core/workspaces/update-workspace-role-assignment).
  The main Azure CLI login must have these rights even when it is the
  [deployment service principal](#sign-in-and-check-permissions).
- If bootstrapping through a service principal instead of an interactive user,
  the relevant Fabric tenant settings must allow that identity to use Fabric APIs
  and create workspaces. See [workspace API prerequisites](https://learn.microsoft.com/en-us/rest/api/fabric/core/workspaces/create-workspace).

Run the commands from the repository root. Use a dedicated demo resource group
and Fabric workspace so the final cleanup does not affect other workloads.
For the manual steps below, run `az bicep install` before compiling if Bicep is missing.

## 1. Select the tenant and subscription

```bash
export AZURE_TENANT_ID='<tenant UUID>'
export AZURE_SUBSCRIPTION_ID='<subscription UUID>'
export RESOURCE_GROUP='rg-aiops'
export LOCATION='australiaeast'
export FOUNDATION_DEPLOYMENT='fabric-rti-foundation'
export RUNTIME_DEPLOYMENT='fabric-rti-runtime'
export FABRIC_WORKSPACE_NAME='aiops workspace'

az login --tenant "$AZURE_TENANT_ID"
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
az account show --query '{subscription:id,tenant:tenantId}' -o table
az bicep version

az group create --name "$RESOURCE_GROUP" --location "$LOCATION"
```

Use an identity authorized for both the selected Azure subscription and Fabric
tenant. Azure resource access alone does not grant Fabric data access.

## 2. Deploy the identity and Grafana foundation

Create a private parameter file. Files ending in `.local.bicepparam` are ignored
by Git.

```bash
cp infra/main.bicepparam infra/main.local.bicepparam
az ad signed-in-user show --query id -o tsv
```

Use the returned **user object ID** as `grafanaAdminPrincipalId`. Edit the private
file to contain the following values:

```bicep
using './main.bicep'

param deployFabricCapacity = false
param deployManagedGrafana = true
param deployCollector = false
param kustoDatabase = readEnvironmentVariable('KUSTO_DATABASE', '')
param grafanaAdminPrincipalId = '<Microsoft Entra user object ID>'
param grafanaAdminPrincipalType = 'User'
```

To grant a group or service principal Grafana administration, use its object ID
and the corresponding `Group` or `ServicePrincipal` type instead.

If a new capacity is needed, set `deployFabricCapacity = true` in the same file
and add an accepted capacity administrator identity:

```bicep
param fabricCapacitySku = 'F2'
param fabricCapacityAdministrators = ['capacity-admin@example.com']
```

F2 is a small starting size for this demonstration, not a sizing recommendation
for an application workload. A new Azure capacity is billed while active.

Compile, review the proposed resources, and deploy:

```bash
az bicep build --file infra/main.bicep
az deployment group what-if \
  --resource-group "$RESOURCE_GROUP" \
  --parameters infra/main.local.bicepparam

az deployment group create \
  --name "$FOUNDATION_DEPLOYMENT" \
  --resource-group "$RESOURCE_GROUP" \
  --parameters infra/main.local.bicepparam
```

Read the identifiers needed by the next stage:

```bash
export COLLECTOR_CLIENT_ID="$(az deployment group show \
  --name "$FOUNDATION_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --query properties.outputs.collectorIdentityClientId.value -o tsv)"
export COLLECTOR_TENANT_ID="$(az deployment group show \
  --name "$FOUNDATION_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --query properties.outputs.tenantId.value -o tsv)"
export GRAFANA_PRINCIPAL_ID="$(az deployment group show \
  --name "$FOUNDATION_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --query properties.outputs.grafanaPrincipalId.value -o tsv)"
export GRAFANA_ENDPOINT="$(az deployment group show \
  --name "$FOUNDATION_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --query properties.outputs.grafanaEndpoint.value -o tsv)"
```

`COLLECTOR_CLIENT_ID` is the identity's **application/client ID**, used by the
exporter and KQL `aadapp` grants. `GRAFANA_PRINCIPAL_ID` is Grafana's **service
principal object ID**, used by the Fabric workspace role API. They serve different
purposes. The collector needs no client secret.

## 3. Bootstrap the Fabric workspace and database

List capacities visible to the signed-in identity:

```bash
python3 scripts/bootstrap-fabric.py --list-capacities
```

Select the active capacity intended for this demonstration. Its Fabric `id` is a
UUID. The Azure `fabricCapacityArmId` output is a different identifier and cannot
be passed as `--capacity-id`. If a newly created capacity is not yet listed, allow
time for provisioning and verify that the signed-in user has capacity permission.

```bash
export FABRIC_CAPACITY_ID='<Fabric capacity UUID>'
mkdir -p output

python3 scripts/bootstrap-fabric.py \
  --capacity-id "$FABRIC_CAPACITY_ID" \
  --workspace-name fabric-rti-observability \
  --eventhouse-name Observability \
  --grafana-principal-id "$GRAFANA_PRINCIPAL_ID" \
  > output/fabric.local.json
```

The script uses the Eventhouse's default KQL database unless you provide a
different `--database-name`. For a new Eventhouse, it retries discovery for
up to 30 seconds and stops rather than creating a replacement if the default
database is not visible. It applies [`fabric/schema.kql`](../fabric/schema.kql)
when creating the Eventhouse or a separate database. That
definition creates the three raw tables, retention and streaming-ingestion
policies, materialized views and serving functions.

With `--grafana-principal-id`, bootstrap grants **Viewer** on the dedicated
Fabric workspace only if the Grafana managed identity has no role. It keeps
an existing Viewer grant. For **Contributor**, **Member** or **Admin**, it
warns and continues without changing the role. Review these grants under
**Manage access** in Fabric: dashboards only need Viewer. Unknown roles or
ambiguous assignments still stop bootstrap. Do not use a shared workspace.

Rerunning reuses matching resources. The script refuses to move an existing
workspace to another capacity. To apply
a revised schema to an existing demo database, review the schema and pass
`--update-schema`. To target a specific existing dedicated workspace, use
`--workspace-id <UUID>`.

For a standalone bootstrap, pass `--deployment-app-id` and
`--admin-principal-id` together to manage the two [workspace grants](#main-deployment-script).
Add `--admin-principal-type Group` for a security group. With `--workspace-only`,
both IDs are mandatory and the command prints just the verified workspace UUID
without creating an Eventhouse or applying a schema. The main script runs this
step first. Omitting both grants on a standalone database or RUM bootstrap
leaves those assignments unchanged.

The bootstrap resolves Azure CLI from `PATH`, including `az.cmd` on Windows.
If it reports that Azure CLI is missing or cannot start, verify the installation
and restart the terminal. If the CLI starts but cannot obtain a token, run these
checks in the same terminal to see the underlying authentication error without
printing access tokens:

```bash
az account get-access-token --resource https://api.fabric.microsoft.com --query expiresOn -o tsv
az account get-access-token --resource https://kusto.kusto.windows.net --query expiresOn -o tsv
```

Sign in again with `az login --tenant "$AZURE_TENANT_ID"` if required.
The bootstrap uses the Fabric token for resource management and the Kusto token
for schema commands. A successful subscription selection alone does not verify
either token request.

Read the query endpoint and database name from the bootstrap result:

```bash
export KUSTO_CLUSTER_URI="$(python3 -c \
  'import json; print(json.load(open("output/fabric.local.json"))["queryServiceUri"])')"
export KUSTO_DATABASE="$(python3 -c \
  'import json; print(json.load(open("output/fabric.local.json"))["databaseName"])')"
```

Use `queryServiceUri` for the collector and Grafana. The exporter SDK discovers
ingestion endpoints; do not substitute `ingestionServiceUri`.

### Identity for Azure Monitor mirroring

Setup and the standalone helpers default to `WorkspaceIdentity`. Override it
with `AZMON_AUTH_MODE` or the helpers' `--auth-mode`. Neither option uses the
collector's managed identity.

- **`WorkspaceIdentity`** (default): sign in as a **user** in the tenant shared by
  Fabric and Log Analytics. Setup uses the target Fabric workspace's identity
  as the credential. A workspace **Admin** can provision it if missing.
  Interactive setup asks separately about provisioning and the source grant.
  No SP profile, secret or vault is needed. The deployment app and designated
  admin are connection Owners, not the credential used to read Log Analytics.
- **`ServicePrincipal`**: the main script reuses the single-tenant
  `AZURE_DEPLOYMENT_APP_ID`. Fabric must allow the SP to call Fabric APIs
  and, for a new connection, create connections. Use the two
  [Azure CLI profiles](#sign-in-and-check-permissions) above.

The identity stage verifies two Azure roles for the **connection identity**,
even when reusing a connection. It assigns missing roles only on the selected
Log Analytics workspace:

- The custom [connection-creation role](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor#security-and-permissions)
  grants workspace read, query read and role-assignment write. Its definition
  is available in the source resource group. **Role-assignment write is
  privileged:** it can grant other access at that scope.
- The built-in **Reader** role lets the connection identity
  [enumerate tables](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-troubleshoot#a-table-is-missing-from-the-mirrored-item).
  This includes `Microsoft.OperationalInsights/workspaces/tables/read`.
  Reader alone does not authorize connection creation.

If you disable this stage, prepare the identity and source access first.
Reusing a Fabric connection does not verify its identity's Azure read access.
Azure Monitor table-level restrictions do not automatically carry over to
Fabric. Review the [mirroring tutorial](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial)
and use only a workspace you are authorized to expose.

For a standalone **preview**, choose the appropriate mode and pass the
existing Fabric workspace ID:

```bash
export AZMON_AUTH_MODE=WorkspaceIdentity  # or ServicePrincipal
export LOG_ANALYTICS_RESOURCE_GROUP='<source resource group>'
export LOG_ANALYTICS_WORKSPACE='<source workspace name>'
export FABRIC_WORKSPACE_ID="$(python3 -c \
  'import json; print(json.load(open("output/fabric.local.json"))["workspaceId"])')"

auth_args=(--auth-mode "$AZMON_AUTH_MODE")
if [[ "$AZMON_AUTH_MODE" == ServicePrincipal ]]; then
  auth_args+=(--app-id "$AZURE_DEPLOYMENT_APP_ID")
fi
python3 scripts/setup-azmon-deployment-identity.py \
  --subscription "$AZURE_SUBSCRIPTION_ID" \
  --resource-group "$LOG_ANALYTICS_RESOURCE_GROUP" \
  --log-analytics-workspace "$LOG_ANALYTICS_WORKSPACE" \
  --fabric-workspace-id "$FABRIC_WORKSPACE_ID" "${auth_args[@]}"

# After reviewing the scope and permissions above, rerun with --apply.
```

If an earlier setup granted only the custom role, the standalone helper with
`--apply` adds Reader without changing the custom role or recreating the
connection. Allow Azure RBAC changes to propagate, then retry the
[catalog-only sync](#use-the-existing-eventhouse).

In standalone `ServicePrincipal` mode only, omit `--app-id` to request a new
registration. This requires Entra app and SP creation rights. If a later step
fails, use the printed client ID with `--app-id` on retry. The helper never
guesses an app by name, upgrades a lower Fabric role or creates a credential.
The main script handles role upgrades before this stage.

#### Create the Azure Monitor connection

The permission check searches all connections visible to the selected identity
for the Log Analytics workspace and credential type. Setup pins a unique
verified match for the rest of the run. The [connection helper](../scripts/create-azmon-connection.py)
rechecks it by ID and never creates a replacement if that check fails.
Repeated listings of the same connection ID count as one candidate. Multiple
distinct matches, a conflicting name or unverified access stop setup before
creation. A name alone never authorizes reuse or sharing.

If the permission check finds no match, or the Log Analytics workspace is
new, the helper searches again before creating anything. Both `setup.sh` and
the standalone helper require a nonblank `AZMON_CONNECTION_NAME` to allow
creation. Leave it unset to reuse only. A connection can be invisible
until the caller has a role on it. If you know it exists, grant the caller
access and set `AZMON_CONNECTION_ID` to its reviewed ID before retrying.
Before creating a connection, the helper checks
[supported connection types](https://learn.microsoft.com/en-us/rest/api/fabric/core/connections/list-supported-connection-types)
and stops if the selected credential or parameters are unavailable or ambiguous.
It never switches credentials automatically.

With `ENABLE_AZMON_CONNECTION=true`, `setup.sh` ensures **Owner** on the
new or reused Fabric connection for both of these principals in either mode:

- The deployment service principal. Setup resolves `AZURE_DEPLOYMENT_APP_ID`
  (client ID) to its Entra **object ID** in the deployment tenant.
- `FABRIC_ADMIN_PRINCIPAL_ID`, the configured user or security group object ID
  (`FABRIC_ADMIN_PRINCIPAL_TYPE=User` or `Group`).

These are connection permissions, separate from Fabric workspace and Azure
roles. An Owner can manage credentials, share and delete the connection.
`--check-permissions` reads existing assignments without changing them.
**User** access is enough to reuse a connection if all required Owners are
already in place. To add missing Owners or upgrade **User** or
**UserWithReshare**, the signed-in user (Workspace Identity mode) or
`FABRIC_SP_PROFILE` (SP mode) must be a connection **Owner**. If blocked,
ask an existing Owner to grant that access. Setup checks the saved roles for
the expected principal IDs and types. If a grant is not yet visible, it
rechecks up to three times at five-second intervals without repeating writes.
Unconfirmed ownership stops setup. For `PendingOwner`, the affected principal
must update the connection credentials. If setup stopped after creation,
retry with the connection ID printed in the error. Setup retains verified
Owners, adds missing Owners and upgrades lower roles.
Catalog-only runs with `ENABLE_AZMON_CONNECTION=false` do not change ownership.

If Fabric lists `User` as the deployment app's **principal type**, omits the
type or varies the capitalization, setup reads the individual assignment.
The warning means both reads confirmed the same assignment ID, active **Owner**
role and exact service principal object ID resolved by Microsoft Graph. `User`
is not the connection role here. Leave `AZURE_DEPLOYMENT_APP_ID` set to the
application's client ID. No change to this grant is needed.

Conflicting identity details or duplicate assignments stop setup. This
exception never authorizes a role upgrade and does not apply to the Fabric
admin or Key Vault reader.

**Service Principal only:** explicitly set `KEY_VAULT_READER_PROFILE` even
on reuse. The helper ensures connection **Owner** for that user, so it never
selects a default reader. If the reader is the configured admin, one
assignment covers both. Only creation requires `AZURE_KEY_VAULT_NAME`,
`AZURE_KEY_VAULT_SECRET_NAME` and secret read access for the reader. The SP
in `FABRIC_SP_PROFILE` creates the connection.

**Workspace Identity only:** use the main user login and set
`FABRIC_WORKSPACE_ID` to the workspace with the provisioned identity.
No Key Vault or SP login is used.

The standalone command below can **write immediately**. Set the source, tenant
and subscription explicitly and review the intended connection first.
`setup.sh` passes `--grant-setup-owners` automatically. For standalone use,
include it to grant the two configured Owners or omit it to leave only the
SP-mode reader grant enabled.

```bash
export AZMON_CONNECTION_NAME='<connection name>'
python3 scripts/create-azmon-connection.py --auth-mode "$AZMON_AUTH_MODE" --grant-setup-owners
```

For SP creation the API request contains the secret; do not enable HTTP request logging or share
request bodies. Azure Monitor is not currently listed among the
[connectors documented for Key Vault references](https://learn.microsoft.com/en-us/fabric/data-factory/azure-key-vault-reference-configure#supported-connectors-and-authentication-types),
so the example does not assume that a Fabric Key Vault reference is supported.
Connection creation alone does not create a mirrored item or enable an agent.

#### Create the mirrored catalog

Fabric [lists only tables that recently received streaming data](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial#select-tables-to-expose).
With `ENABLE_AZMON_CATALOG=true`, `setup.sh` scans the **entire source** twice:

1. Before app publishing and agent setup, it retries a pending first sync,
   empty discovery or incomplete mirroring once after 30 seconds. A catalog
   or table can report `Stopped` before its first sync. Setup waits only if
   there is no error, prior sync or successful update. It creates missing shortcuts
   only when the catalog and table are both `Running` and the OneLake path
   exists. The other stages can use OpenTelemetry and any registered tables.
2. After the selected stages finish, it scans again, even if the first scan
   was complete or monitoring is disabled. `Initial Azure Monitor sync incomplete`
   does not mean the final scan ran. A failure in a later stage such as AKS
   prevents that scan. When it runs, setup registers newly available tables
   and reports how many it verified. If the first sync is still pending,
   discovery is empty or tables are still materializing, **the catalog stage
   warns without failing** and prints sync instructions. For a partial
   sync it also lists the pending table names.

The monitoring preflight checks `AppRequests`, `AppTraces` and `ContainerLogV2`
as optional inputs, not as a catalog inventory. An input absent from source
discovery does not make a completed sync incomplete. Disabling catalog sync
still allows combined queries. Permission failures, failed or unknown mirror
states, a stop after a previous sync, failed shortcut creation, conflicting
sources and query errors still stop setup.

**Earlier setup stopped right after catalog creation:** The exact message
`Catalog mirroring is not running. Check its status and connection.` predates
the first-sync retry. Check the checkout used by the deployment, then check
[catalog and table status](mock-apps.md#troubleshoot-the-azure-monitor-mirror).
If both are `Running`, keep the existing connection and catalog. Rerun the
updated `setup.sh` with the same settings to finish an interrupted deployment,
or use the [catalog-only sync](#use-the-existing-eventhouse) if only Eventhouse
registration remains.

Confirm `LOG_ANALYTICS_WORKSPACE` and `LOG_ANALYTICS_RESOURCE_GROUP` and send
fresh logs to that source. The demo sends OpenTelemetry directly to Eventhouse,
not to Log Analytics. From the repository root, use the printed
[catalog-only sync command](#use-the-existing-eventhouse) with the same sign-in.
Omit `--apply` to preview, then include it to sync. Run the printed monitoring
preflight, if shown. The next query includes the newly registered sources;
you do not need to republish the app, recreate agents or restart the demo.

The [mirrored catalog script](../scripts/create-azmon-mirrored-catalog.py) uses
the deployment SP in `FABRIC_SP_PROFILE` for `ServicePrincipal`, or the current
user for `WorkspaceIdentity`, and a matching existing connection. Enable the
**Mirrored catalog item** tenant setting. Review the data exposure and capacity
cost before enabling this stage.

The main script passes `--aiops --all-tables --workspace-name "$WORKSPACE_NAME"`
and explicit IDs. It validates the workspace name, ID, `FABRIC_CAPACITY_ID`,
connection and Log Analytics customer ID. The selectable root (`scope: []`,
no `mountedTables`) includes **all current and future tables**. An existing
restricted catalog is rejected, not silently expanded. `--all-tables` cannot
be combined with `--scope`. The separate `--aiops` profile without
`--all-tables` selects only `AppRequests`, `AppTraces` and `ContainerLogV2`
and defaults to `AIops Workspace` unless `--workspace-name` is supplied.

For another Log Analytics workspace, supply its name, resource group, and
subscription. The signed-in caller must be able to read that
workspace and have a role on its existing Azure Monitor connection:

```bash
python3 scripts/create-azmon-mirrored-catalog.py \
  --auth-mode "$AZMON_AUTH_MODE" \
  --log-analytics-workspace "$LOG_ANALYTICS_WORKSPACE" \
  --resource-group "$LOG_ANALYTICS_RESOURCE_GROUP" \
  --subscription "$AZURE_SUBSCRIPTION_ID"
```

The script resolves the workspace ID and finds its visible matching
connection; it does not create one. If none is visible, the connection may not
exist or the identity may lack access. If more than one matches, pass the desired
`--connection-id`. In workspace-name mode, the `AZMON_CONNECTION_ID` and
`LOG_ANALYTICS_WORKSPACE_ID` environment variables are not used; explicit
`--connection-id` and `--source-workspace-id` values are validated against the
resolved workspace. The default catalog name is `azmon-<workspace-name>-mirrored-catalog`;
override it with `--name` or `AZMON_CATALOG_NAME`. `--resource-group` and
`--subscription` can instead come from `LOG_ANALYTICS_RESOURCE_GROUP` and
`AZURE_SUBSCRIPTION_ID`. Review the preview before rerunning with `--apply`.

It prints progress while checking Azure and Fabric, and a success message with the
catalog name and ID after creation or reuse is verified; a preview explicitly
reports that nothing was created. If standard output is hidden in the terminal,
add `--output-to-stderr` to send progress and results to standard error instead.
This does not fix the terminal's standard-output configuration. Errors remain on
standard error. The script reports errors instead of overwriting a different item.
Only new data is mirrored; historical data is not backfilled. The script does
not create or enable an Operations Agent or grant connection access.

#### Use the existing Eventhouse

The mirror's automatic endpoint is **not** the database that receives OTLP
telemetry. A running catalog and visible OneLake folders do not register tables
beside the managed `OTEL*` tables. On each sync, setup creates a missing
[accelerated OneLake shortcut in the existing Eventhouse](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial#add-the-mirrored-data-to-an-existing-eventhouse)
for each ready table with a free name. It uses the exact table name and
verified `Tables/<schema>/<name>` path from the mirrored Azure Monitor item.
Acceleration uses storage and compute. Review the [cache period and cost](https://learn.microsoft.com/en-us/fabric/real-time-intelligence/query-acceleration#set-caching-period).
Query each shortcut with `external_table('<name>')`.

**If creation fails:** The Azure Monitor tutorial documents this shortcut,
but the [KQL shortcut creation API](https://learn.microsoft.com/en-us/rest/api/fabric/kqldatabase/table-shortcuts/create-shortcut#onelake)
does not explicitly list MirroredCatalog as a OneLake source. Setup checks
each creation before proceeding. If Fabric rejects the source or the shortcut
cannot be verified, setup reports the table and stops. It does not fall back
to a storage link or a plain external table. Earlier successful shortcuts
remain in place. Check the reported error, access and source support, then
preview and rerun the catalog-only sync below.

**Recover from an earlier HTTP 400 on `policy query_acceleration`:** The
earlier run may have created a plain table such as `AKSAudit` before the
policy failed. Keep the catalog and connection. Kusto rejects acceleration
on a plain external table using impersonation. If its Delta source matches
the mirror exactly, setup **warns, skips that name and continues** with the
other tables. It does not count the skipped table as verified. Setup never
drops or replaces a table. Have the database administrator review dependencies
before freeing the name, then rerun catalog sync to create the shortcut.
An unknown or different source, or another type of database object using the
name, still blocks changes.

The catalog caller (user or SP) needs connection **User** or higher, workspace
item creation and read access, OneLake read access to the mirror and
[Database Admin for query acceleration](https://learn.microsoft.com/en-us/kusto/management/alter-query-acceleration-policy-command?view=microsoft-fabric).
The helper checks the database role before applying changes. It does not
grant it. The caller must also be able to [list KQL table shortcuts](https://learn.microsoft.com/en-us/rest/api/fabric/kqldatabase/table-shortcuts/list-shortcuts)
and have KQL database and OneLake write permissions to create shortcuts.
The deployment user installing monitoring KQL needs schema rights and read
access. Verify database and OneLake read access as each app viewer, rule owner and agent.
Do not give readers administrative rights.

In RTI AIOps, [Settings > Troubleshooting](mock-apps.md#troubleshoot-the-azure-monitor-mirror)
can check catalog and table statuses, refresh metadata and copy the equivalent
Azure CLI commands. If the catalog is running but the app reports zero registered
tables, run the catalog-only sync below instead of refreshing metadata again.

**`ItemNotFound` on status or refresh:** After verifying a new or existing
catalog, the catalog helper prints its [Get Mirroring Status](https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/monitoring/get-mirroring-status)
URL. This read-only `GET` checks the mirror; it does not start a sync.
Both status and [Refresh Catalog Metadata](https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/refresh/refresh-catalog-metadata)
require the catalog item's `id`. To find it again, [list mirrored catalogs](https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/items/list-mirrored-catalogs)
in the target workspace and match the catalog name and `properties.connectionId`
to the configured name and `connectionId` in `azmon-connection.local.json`.
Use the matching item's top-level `id`, not the connection ID.

If setup says **no catalog was created**, there is no new status URL.
Verify recent streaming data and the [connection identity's Reader access](#identity-for-azure-monitor-mirroring)
to Log Analytics, then run the catalog-only steps below. A metadata refresh
does not create the item or register tables in this Eventhouse.

To preview or reconcile **only this stage** after bootstrap, set the IDs from
`fabric.local.json` and `azmon-connection.local.json` in the calling shell
(`workspaceId`, `connectionId`, `sourceWorkspaceId` respectively). Use the
same deployment settings, authentication mode and CLI login as setup:

```bash
catalog_args=(
  --aiops --all-tables --workspace-name "$WORKSPACE_NAME"
  --workspace-id "$FABRIC_WORKSPACE_ID" --capacity-id "$FABRIC_CAPACITY_ID"
  --auth-mode "${AZMON_AUTH_MODE:-WorkspaceIdentity}" --tenant-id "$AZURE_TENANT_ID"
  --connection-id "$AZMON_CONNECTION_ID" --source-workspace-id "$LOG_ANALYTICS_WORKSPACE_ID"
  --name "$AZMON_CATALOG_NAME" --eventhouse-target "${OUTPUT_DIR:-output}/fabric.local.json"
)
if [[ "${AZMON_AUTH_MODE:-}" == ServicePrincipal ]]; then
  catalog_args+=(--app-id "$AZURE_DEPLOYMENT_APP_ID")
fi
python3 scripts/create-azmon-mirrored-catalog.py "${catalog_args[@]}"
# After resolving any blockers and reviewing the target, scope and acceleration costs:
python3 scripts/create-azmon-mirrored-catalog.py "${catalog_args[@]}" --apply
```

Unlike `setup.sh --plan`, this preview reads live metadata. If the catalog
does not yet exist, only its scope can be previewed. Omit `--eventhouse-target`
and its argument to create just the catalog first. Once it has materialized,
preview again with `--eventhouse-target` to see the proposed shortcuts.

The standalone command is stricter than `setup.sh`: preview checks once,
and `--apply` retries empty discovery once after 30 seconds before creating a
catalog. For an existing or newly created catalog, `--apply` waits up to
15 minutes for first sync, discovery, running table statuses and OneLake
directories to agree before checking the Eventhouse. Empty or incomplete results
at the deadline are errors.

`--eventhouse-target` points at the bootstrap output. The helper verifies the
writable database, parent Eventhouse, query endpoint and existing registrations.
It reuses matching shortcuts and already accelerated direct bindings only
when the exact source is verifiable. With `--apply`, it enables acceleration
on verified shortcuts that need it and creates missing shortcuts one at a
time with acceleration enabled. It waits for Fabric to finish each creation,
reads back the name, workspace, catalog, path and acceleration setting, then
checks the Delta tables and policies in Kusto and probes at most one row per
table. `no-data` means a successful empty read, not proof of ingestion.
**When new tables appear after setup**, repeat this stage to add their
shortcuts without redeploying the app.
See [verification and business data](aiops-monitoring.md#combine-telemetry-with-business-data).

Remove the role assignments created by setup, custom role definition if unused, Fabric workspace
role, and app registration separately when no longer needed. Deleting the resource
group alone does not remove the Fabric role or Entra application.

## 4. Grant the collector permission to ingest

Open the new Eventhouse in Fabric and select the `Observability` database query
editor. As a database administrator, replace the placeholders below with the
`COLLECTOR_CLIENT_ID` and `COLLECTOR_TENANT_ID` values from step 2, then run this
management command:

```kusto
.add database Observability ingestors ('aadapp=<COLLECTOR_CLIENT_ID>;<COLLECTOR_TENANT_ID>')
```

The same teaching template is available in
[`fabric/permissions.kql`](../fabric/permissions.kql). Replace its placeholders
before running it; the bootstrap does not execute this permissions file.

Verify the application identity appears with the ingestor role:

```kusto
.show database Observability principals
```

An ingestor can write telemetry without query or schema-administration access.
Schema deployment remains an administrator action. If choosing a different
database name, use it consistently in the grant and subsequent parameters. See
[Kusto security roles](https://learn.microsoft.com/en-us/kusto/management/security-roles?view=microsoft-fabric)
and [application principal syntax](https://learn.microsoft.com/en-us/kusto/management/reference-security-principals?view=microsoft-fabric).

## 5. Deploy the cloud collector and synthetic job

Edit **the same private parameter file**. Keep the capacity, Grafana and
`kustoDatabase` entries. Bicep reads `KUSTO_DATABASE` from the environment when
it compiles the parameter file, so run the deployment in the shell where you
exported the bootstrap result. Change `deployCollector` to `true` and add the
query URI:

```bicep
param deployCollector = true
param kustoClusterUri = 'https://<your-query-service-host>.kusto.fabric.microsoft.com'
```

When deploying Bicep directly, set `logAnalyticsWorkspaceName` and
`logAnalyticsResourceGroup` to select a specific workspace. Set
`reuseLogAnalyticsWorkspace = true` for an existing workspace to skip the
workspace deployment. Without these parameters, Bicep uses the generated
platform workspace in the deployment group. For the [optional platform DCR](#log-analytics-for-platform-diagnostics),
set only `platformDcrName`. Bicep reuses the rule without modifying it or creates
it in the workspace's resource group and region if missing. Set
`reusePlatformDcr = true` only to skip the create-only deployment after you've
verified that the rule exists.

Each parameter may appear only once in the file. Keep the `deployFabricCapacity`
and `deployManagedGrafana` flags at their previously selected values.

```bash
az deployment group what-if \
  --resource-group "$RESOURCE_GROUP" \
  --parameters infra/main.local.bicepparam

az deployment group create \
  --name "$RUNTIME_DEPLOYMENT" \
  --resource-group "$RESOURCE_GROUP" \
  --parameters infra/main.local.bicepparam

export COLLECTOR_APP_NAME="$(az deployment group show \
  --name "$RUNTIME_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --query properties.outputs.collectorAppName.value -o tsv)"
export DEMO_JOB_NAME="$(az deployment group show \
  --name "$RUNTIME_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --query properties.outputs.demoJobName.value -o tsv)"

az containerapp show --name "$COLLECTOR_APP_NAME" \
  --resource-group "$RESOURCE_GROUP" \
  --query '{provisioning:properties.provisioningState,revision:properties.latestRevisionName}'
az containerapp logs show --name "$COLLECTOR_APP_NAME" \
  --resource-group "$RESOURCE_GROUP" --type console --tail 50
```

If the Container Apps command group is unavailable in your CLI, install or update
its extension with `az extension add --name containerapp --upgrade`.

The collector runs with one replica and internal app ingress. The synthetic job
shares its Container Apps environment and calls its internal FQDN over HTTPS on
port 443. The platform forwards traffic to receiver port 4318. A laptop cannot
call that internal endpoint directly. See [Container Apps ingress](https://learn.microsoft.com/en-us/azure/container-apps/ingress-overview).

Platform console and system diagnostics are routed to a 30-day Log Analytics
workspace. They help diagnose the collector and job; the three OTLP signals are
stored in Fabric.

## 6. Run one bounded demonstration

The job has a manual trigger. Creating it does not start an execution.

```bash
az containerapp job start \
  --name "$DEMO_JOB_NAME" --resource-group "$RESOURCE_GROUP"

az containerapp job execution list \
  --name "$DEMO_JOB_NAME" --resource-group "$RESOURCE_GROUP" -o table
```

A run emits 60 synthetic requests at one-second intervals and exits. Each request
contains four spans across the logical `gateway`, `checkout`, `payment` and
`postgres` services, one correlated gateway log and two gateway metric points.
One job emits all four synthetic service resources. Every fifth request fails
deliberately. The job has no automatic retry, a five-minute timeout and no
recurring schedule. Inspect the execution's status and container output in the
Azure portal. The expected final message acknowledges **240 spans, 60 logs and
120 metric points** accepted by the collector, followed by a **Run ID**. Save that
Run ID to isolate this execution in detail queries.

Collector acknowledgement and a successful job are separate from Fabric
ingestion. Wait for rows to appear in the database before presenting a populated
dashboard. See [Container Apps job execution commands](https://learn.microsoft.com/en-us/azure/container-apps/jobs).

## 7. Verify data, aggregation and correlation

In the Fabric query editor, run the queries in
[`fabric/queries.kql`](../fabric/queries.kql) individually. For a fresh database
after one successful execution, the signal-count query should find 240 trace
rows, 60 log rows and 120 metric rows in the last hour. Repeated executions add
rows. Run the execution-isolation query from `fabric/queries.kql`, replacing its
placeholder with the Run ID from the job output. It should find 60 spans for each
of the four services, 60 root requests at `gateway`, and 12 root errors. The three
other services each contribute one child span per request.

For an exact per-run log count, use the same detail attribute:

```kusto
let run_id = "REPLACE_WITH_RUN_ID";
OTELLogs
| where Timestamp > ago(1h) and tostring(LogsAttributes["demo.run_id"]) == run_id
| summarize Logs=count(), Errors=countif(SeverityNumber >= 17)
```

Expected: `Logs = 60`, `Errors = 12`. Metrics deliberately omit Run ID from their
dimensions; inspect them within the run's time window and avoid overlapping test
executions when comparing their exact counts.

Check the root request rollup:

```kusto
RequestsOverview(1h)
| summarize Requests=sum(RequestCount), Errors=sum(ErrorCount)
```

Expected after one run: `Requests = 60`, `Errors = 12`. Child spans do not count as
additional requests. The aggregate views also omit Run ID, so this rollup includes
every run in the selected window. Check view health separately:

```kusto
.show materialized-views
```

Confirm `Logs1m`, `Requests1m` and `Metrics1m` exist and are healthy. Querying a
view by name includes its current unmaterialized delta; an empty background
materialization immediately after ingestion does not itself prove missing data.
Run the correlation query from `fabric/queries.kql` and inspect a `TraceID` with
its root and child spans.

If counts remain incomplete, inspect collector console logs for identity,
ingestion, throttling or rejected-item errors. Recheck the **client ID** in the
ingestor grant, database name, query URI and Fabric capacity state. Allow for
batching, managed streaming fallback and backend ingestion delay. The configured
in-memory queue and bounded retry period do not guarantee durable delivery across
collector replacement; repeated attempts can duplicate telemetry. Investigate the
first run before starting another one.

## 8. Configure Grafana and import the dashboards

Prepare a private copy of the data source definition. This replaces the exact
`__KUSTO_CLUSTER_URI__` token and uses the bootstrapped database name:

```bash
python3 - <<'PY'
import json
import os
from pathlib import Path

source = json.loads(Path('grafana/datasource.json').read_text())
assert source['jsonData']['clusterUrl'] == '__KUSTO_CLUSTER_URI__'
source['jsonData']['clusterUrl'] = os.environ['KUSTO_CLUSTER_URI']
source['jsonData']['defaultDatabase'] = os.environ['KUSTO_DATABASE']
Path('grafana/datasource.local.json').write_text(json.dumps(source, indent=2) + '\n')
PY
```

Open `GRAFANA_ENDPOINT` in a browser and sign in as the user or group assigned
Grafana Admin. Managed Grafana Standard includes the Azure Data Explorer plugin.

1. Open **Connections > Data sources > Add new data source** and choose **Azure
   Data Explorer**.
2. Name it **Fabric Eventhouse**. Enter `KUSTO_CLUSTER_URI` as the cluster URL and
   `KUSTO_DATABASE` as the default database. Select **Managed Identity**
   authentication with the Grafana instance's system-assigned identity.
3. Select **Save & test**. The prepared `datasource.local.json` records these
   values for automation or review; the UI does not import a data source JSON
   file as a dashboard.
4. Open **Dashboards > New > Import** and import
   [`grafana/metrics.json`](../grafana/metrics.json),
   [`grafana/logs.json`](../grafana/logs.json), and
   [`grafana/traces.json`](../grafana/traces.json) one at a time. For each, map
   the **Fabric Eventhouse** data source input (`DS_FABRIC`) to the data source
   just created. The shared `fabric-rti` tag adds links between the three dashboards.
   These links keep the time range.
5. Choose a time window containing the run, then select **KQL database**,
   **Environment**, and **Service**:
   - **Fabric RTI Metrics** shows golden signals plus per-service requests, error
     rate, mean and p95 latency. It also has requests by outcome, gateway
     p50/p95, latency spikes, and a service health table.
   - **Fabric RTI Logs** shows volume by severity and service and a log stream
     filtered by **Severity**, **Search**, and **Trace ID**. It also has error
     lines by service, latest errors, and a breakdown.
   - **Fabric RTI Traces** has **Find a trace** (**Show** most recent, errors, or
     slowest) and a service map. It also has a trace waterfall with each span's
     logs, traces per minute, and p95 self time by operation.

   A blank **Trace ID** selects the newest complete multi-span trace. Click a
   TraceID in any table to open that trace in the waterfall or its logs.

The dashboards contain Grafana import-time `__inputs`. Use the import screen so
that the input is resolved; posting the unmodified files directly to the dashboard
API does not perform that selection. See [Managed Grafana data sources](https://learn.microsoft.com/en-us/azure/managed-grafana/how-to-data-source-plugins-managed-identity).

## 9. Publish the Fabric Real-Time Dashboards (optional)

The same views are also available natively in Fabric as three subject-specific
Real-Time Dashboards: **Fabric RTI Metrics**, **Fabric RTI Logs**, and
**Fabric RTI Traces**. Their placeholder-data-source definitions live in
[`fabric/dashboards/`](../fabric/dashboards/). The deploy script creates any
missing items, resolves the navigation links between them, binds each to the
bootstrapped KQL database, and replaces the definitions of existing items with
the same names:

```bash
export FABRIC_WORKSPACE_ID="$(python3 -c \
  'import json; print(json.load(open("output/fabric.local.json"))["workspaceId"])')"
python3 scripts/deploy-fabric-dashboard.py \
  --workspace-id "$FABRIC_WORKSPACE_ID" --database-name "$KUSTO_DATABASE"
```

The script uses the Azure CLI sign-in and prints all three dashboard URLs. It
requires permission to create and update items in the workspace. It never
deletes items or changes permissions. Replacing a definition discards portal
edits, so download any changes you want to keep first (**Manage > Download
file**).

| Page | Contents | Interactions |
| --- | --- | --- |
| Metrics | Requests per minute, error rate, mean latency, reporting pods and freshness cards; per-service time charts; outcomes; gateway latency; latency spikes; service health. | Select a service in **Service health** to cross-filter the dashboard. Use the navigation links to switch subjects. |
| Logs | Volume, error and freshness cards; volume by severity and service; log stream with error rows highlighted; error lines by service; latest errors; breakdown. | **Severity** and **Search** parameters. Search accepts text or an exact TraceID; paste that ID into **Trace ID** on Traces to investigate the waterfall. |
| Traces | Trace, failure and duration cards; **Calls by dependency** and a dependency table; **Find a trace**; trace waterfall; spans of the trace with their log counts, and its logs; traces per minute; p95 self time. | **Trace list** orders the picker. Select a TraceID in **Find a trace** to draw it, or paste an ID from Logs into **Trace ID**. |

**Time range**, **Environment**, and **Service** apply to every page, and the
dashboards refresh every 30 seconds except Traces, which refreshes every minute.
The Trace picker defaults to the newest complete trace. A free-text **Trace ID**
overrides the picker and narrows **Find a trace**; clear it to return to the
picker. Navigation links move between separate dashboard items because
drillthrough is limited to pages within one dashboard.

Every Fabric visual is native. **Trace waterfall** is a stacked bar chart that
starts each span's bar at its offset using an invisible lead-in series, with
failed spans in red; **Calls by dependency** is a stacked bar chart of
successful and failed calls per minute for each caller-to-callee hop. Both are
built entirely in KQL, and **Service dependencies** and **Spans in this trace**
show the same data as native tables. Plotly and other custom visuals are not
used: they require every data source of the dashboard to use a cloud connection
that runs as the dashboard editor. That connection is created interactively in
the portal and cannot be set through the dashboard definition or REST API, so
a scripted deployment cannot enable them (the tile reports "Plotly requires a
data source with an associated data connection"). The Grafana **Traces**
dashboard keeps the node-graph service map and trace panel.

By default, the dashboard queries with each viewer's own identity. Viewers
therefore need read access to the KQL database as well as the dashboard. See
[Real-Time Dashboard permissions](https://learn.microsoft.com/en-us/fabric/real-time-intelligence/dashboard-permissions).

## Cleanup

The collector keeps one replica running after the synthetic job completes.
Grafana and an active Fabric capacity also continue to incur their applicable
charges. Retention policies are not cost-stop switches.

For a dedicated disposable demonstration, first inspect the Fabric workspace and
Azure resource group to confirm that they contain only this demonstration.
Remove the demo workspace and its items through the Fabric portal, or remove only
the demo items and grants if deliberately using a retained workspace. Preserve
anything needed for a customer or another workload.

Delete only dedicated Azure resource groups through the Azure portal. Deleting
a group removes **all** resources in it, including any shared Log Analytics
workspace. A workspace or capacity in another group remains and may incur
charges. Azure resource-group deletion does not delete the Fabric workspace;
Fabric and Azure cleanup are separate operations.

Setting Bicep creation flags back to `false` in an incremental deployment does
not delete existing resources or stop their charges. If retaining a paid capacity
for later, follow the Fabric administrator's suspend/resume procedure and check
the impact on its other workspaces. Verify cleanup in both Azure and Fabric and
review billing separately.
