# Deploy the Azure demonstration

This guide creates a cloud-hosted OpenTelemetry collector, a bounded synthetic
telemetry job, a Fabric Eventhouse and an Azure Managed Grafana dashboard. No
application, local container runtime or custom container build is required.

This page uses **Bicep**. For the parallel IaC option, follow the
[Terraform deployment guide](terraform-deployment.md); choose one owner for each
Azure resource.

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

- A current Azure CLI, Bicep CLI available through `az bicep`, and Python 3.10 or
  later on the deployment workstation. Python uses only its standard library.
- An Azure subscription and a region supporting the selected Fabric and Managed
  Grafana services. The examples use `westeurope`; confirm availability and data
  residency for your tenant.
- Permission to create resources in the demo resource group and to create its
  Grafana role assignment, for example Contributor plus Role Based Access Control
  Administrator at the appropriate scope. A subscription administrator may need
  to register the required providers: `Microsoft.ManagedIdentity`,
  `Microsoft.Dashboard`, `Microsoft.App`, `Microsoft.OperationalInsights`,
  `Microsoft.Insights`, and `Microsoft.Fabric` when creating a capacity.
- Fabric permission to create workspaces and assign the chosen capacity. The
  bootstrap identity needs Contributor or Admin permission on that capacity. The
  newly created dedicated workspace gives its creator administrative access.
- If bootstrapping through a service principal instead of an interactive user,
  the relevant Fabric tenant settings must allow that identity to use Fabric APIs
  and create workspaces. See [workspace API prerequisites](https://learn.microsoft.com/en-us/rest/api/fabric/core/workspaces/create-workspace).

Run the commands from the repository root. Use a dedicated demo resource group
and Fabric workspace so the final cleanup does not affect other workloads.
If the Bicep CLI is missing, install it with `az bicep install` before compiling.

## 1. Select the tenant and subscription

```bash
export AZURE_TENANT_ID='<tenant UUID>'
export AZURE_SUBSCRIPTION_ID='<subscription UUID>'
export RESOURCE_GROUP='rg-fabric-rti-demo'
export LOCATION='westeurope'
export FOUNDATION_DEPLOYMENT='fabric-rti-foundation'
export RUNTIME_DEPLOYMENT='fabric-rti-runtime'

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
  --eventhouse-name observability \
  --database-name Observability \
  --grafana-principal-id "$GRAFANA_PRINCIPAL_ID" \
  > output/fabric.local.json
```

The script creates or reuses the named resources and applies
[`fabric/schema.kql`](../fabric/schema.kql) when creating the database. That
definition creates the three raw tables, retention and streaming-ingestion
policies, materialized views and serving functions. Grafana receives **Viewer on
the dedicated workspace**. Do not use a shared workspace for this default grant.

Rerunning reuses matching resources. The script refuses to move an existing
workspace to another capacity or change a broader existing Grafana role. To apply
a revised schema to an existing demo database, review the schema and pass
`--update-schema`. To target a specific existing dedicated workspace, use
`--workspace-id <UUID>`.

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

### identity for Azure Monitor mirroring

To deploy mirrored Azure Monitor items, use a separate service principal; this is
not the collector's managed identity. The following setup requires permission to
create Entra app registrations and service principals, create custom Azure roles
at the source resource-group scope, assign roles on the Log Analytics workspace,
and grant Contributor in the Fabric workspace. Fabric tenant settings must allow
the service principal to use Fabric APIs. Review the
[Microsoft mirroring tutorial](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial)
and use only a Log Analytics workspace you are authorized to expose.

The script grants Fabric **Contributor** and a custom Azure role with only
workspace read, query read, and role-assignment write actions. The role definition
is available within the source resource group, but the role assignment is scoped
to the single specified Log Analytics workspace. **Role-assignment write is
privileged:** it can grant other access at that scope. Azure Monitor table-level
restrictions do not automatically carry over to Fabric; review access to the
Fabric workspace and mirrored data before proceeding.

```bash
export LOG_ANALYTICS_RESOURCE_GROUP='<source resource group>'
export LOG_ANALYTICS_WORKSPACE='<source workspace name>'
export FABRIC_WORKSPACE_ID="$(python3 -c \
  'import json; print(json.load(open("output/fabric.local.json"))["workspaceId"])')"

# add --app-id <client UUID> to reuse an existing single-tenant app.
python3 scripts/setup-azmon-deployment-identity.py \
  --subscription "$AZURE_SUBSCRIPTION_ID" \
  --resource-group "$LOG_ANALYTICS_RESOURCE_GROUP" \
  --log-analytics-workspace "$LOG_ANALYTICS_WORKSPACE" \
  --fabric-workspace-id "$FABRIC_WORKSPACE_ID"

# After reviewing the scope and permissions above, rerun with --apply.
```

For a new identity, the script prints its client ID immediately; if a later step
fails, rerun with `--app-id <client UUID> --apply`. It refuses to reuse an app
based only on its name or alter an existing mismatched custom role. It creates no
secret or certificate. Existing lower Fabric workspace roles are not upgraded
automatically. Provision and protect authentication separately; Azure
Monitor service-principal connections require a client secret, preferably stored
in Azure Key Vault. No mirrored catalog or Operations Agent is created by this
script; creating an Operations Agent requires a user identity.

To sign in as the deployment service principal using a secret already stored in
Key Vault, run the following in Bash. The initial user must be able to read that
secret. The isolated Azure CLI profile avoids replacing an existing shared login;
keep its directory private and remove it when it is no longer needed.

```bash
export AZURE_DEPLOYMENT_APP_ID='<deployment service principal client UUID>'
export AZURE_KEY_VAULT_NAME='<key vault name>'
export AZURE_KEY_VAULT_SECRET_NAME='<secret name>'
export AZURE_CONFIG_DIR="$(mktemp -d)"

if az login --tenant "$AZURE_TENANT_ID" --output none &&
   az account set --subscription "$AZURE_SUBSCRIPTION_ID" &&
   SP_SECRET="$(az keyvault secret show \
     --vault-name "$AZURE_KEY_VAULT_NAME" \
     --name "$AZURE_KEY_VAULT_SECRET_NAME" --query value -o tsv)" &&
   [ -n "$SP_SECRET" ]; then
  if az login --service-principal \
    --username "$AZURE_DEPLOYMENT_APP_ID" --password "$SP_SECRET" \
    --tenant "$AZURE_TENANT_ID" --allow-no-subscriptions --output none; then
    az account show --query '{identity:user.name,tenant:tenantId}' -o table
    printf 'Azure CLI profile: %s\n' "$AZURE_CONFIG_DIR"
  else
    echo 'Service principal sign-in failed.' >&2
  fi
else
  echo 'User sign-in or Key Vault secret retrieval failed.' >&2
fi
unset SP_SECRET
```

The secret may briefly be visible in process arguments to other users on the
machine; run this only in a trusted environment. `--allow-no-subscriptions`
permits sign-in without subscription-level access; it does not grant access.

#### Create the Azure Monitor connection

The identity setup and login above do not create a connection. Before continuing,
check for a matching connection visible to the service principal; a connection
may exist but be invisible until the principal is granted a connection role.
Avoid creating a duplicate. The Fabric tenant must also allow service principals
to create connections. See the [connection API prerequisites](https://learn.microsoft.com/en-us/rest/api/fabric/core/connections/create-connection).

The following example creates a connection using the
[Create Connection API](https://learn.microsoft.com/en-us/rest/api/fabric/core/connections/create-connection).
It uses a separate Azure CLI profile for a user who can read the Key Vault secret,
and the service-principal profile from the preceding login for the Fabric request.
The secret and access token are held in memory, not printed or passed as command
arguments. Run only on a trusted machine. The Azure Monitor connection type and
its parameters should be checked against the tenant's
[supported connection types](https://learn.microsoft.com/en-us/rest/api/fabric/core/connections/list-supported-connection-types);
the example has not been validated against every tenant.

The defaults below target the `frti-platform-tdasunpi6nlva` deployment. Change
them for another environment. `FABRIC_SP_PROFILE` defaults to the current
`AZURE_CONFIG_DIR`; set it explicitly if the service-principal profile is
elsewhere. `KEY_VAULT_READER_PROFILE` defaults to the current user's Azure CLI
profile and must be signed in as an identity that can read the secret. Existing
environment variables override these defaults. The script grants that signed-in
user the connection **User** role, which permits using the connection. Set
`AZMON_CONNECTION_ID` to an existing matching connection ID to reuse it and grant
access without creating another connection.

```bash
python3 - <<'PY'
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid

defaults = {
    "AZURE_TENANT_ID": "0e3a70ba-c59d-43d2-b4d0-91f9cb142532",
    "AZURE_SUBSCRIPTION_ID": "c291f59f-68e3-4b6c-9081-84af376d50d1",
    "LOG_ANALYTICS_RESOURCE_GROUP": "rg-aiops-demo",
    "LOG_ANALYTICS_WORKSPACE": "frti-platform-tdasunpi6nlva",
    "AZURE_DEPLOYMENT_APP_ID": "4e319d9a-1e92-47a6-9660-feacd92f87a9",
    "AZURE_KEY_VAULT_NAME": "kv-aiops-vault",
    "AZURE_KEY_VAULT_SECRET_NAME": "rti-aiops-deployment-client-secret",
    "FABRIC_SP_PROFILE": os.environ.get("AZURE_CONFIG_DIR", ""),
    "KEY_VAULT_READER_PROFILE": os.path.expanduser("~/.azure"),
    "AZMON_CONNECTION_NAME": "azmon-frti-platform",
}
for name, value in defaults.items():
    os.environ.setdefault(name, value)
if not os.environ["FABRIC_SP_PROFILE"]:
    raise SystemExit("Set FABRIC_SP_PROFILE to the signed-in service-principal Azure CLI profile.")

az_command = shutil.which("az")
if not az_command:
    raise SystemExit("Azure CLI was not found on PATH.")

def az(profile, *args):
    env = {**os.environ, "AZURE_CONFIG_DIR": profile}
    result = subprocess.run(
        [az_command, *args], env=env, text=True, capture_output=True
    )
    if result.returncode:
        raise SystemExit(f"Azure CLI {args[0]} failed (exit {result.returncode}): {result.stderr.strip()}")
    return result.stdout.strip()

sp_profile = os.environ["FABRIC_SP_PROFILE"]
identity = json.loads(az(sp_profile, "account", "show", "-o", "json"))
if (identity["user"]["type"] != "servicePrincipal"
        or identity["user"]["name"].lower() != os.environ["AZURE_DEPLOYMENT_APP_ID"].lower()
        or identity["tenantId"].lower() != os.environ["AZURE_TENANT_ID"].lower()):
    raise SystemExit("The Fabric profile is not signed in as the expected service principal.")

workspace_id = az(
    sp_profile, "monitor", "log-analytics", "workspace", "show",
    "--subscription", os.environ["AZURE_SUBSCRIPTION_ID"],
    "--resource-group", os.environ["LOG_ANALYTICS_RESOURCE_GROUP"],
    "--workspace-name", os.environ["LOG_ANALYTICS_WORKSPACE"],
    "--query", "customerId", "-o", "tsv",
)
if not workspace_id:
    raise SystemExit("The Log Analytics workspace ID was not returned.")

reader_profile = os.environ["KEY_VAULT_READER_PROFILE"]
reader = json.loads(az(reader_profile, "account", "show", "-o", "json"))
if reader["user"]["type"] != "user":
    raise SystemExit("The Key Vault reader profile must be signed in as the user to grant access.")
try:
    reader_id = str(uuid.UUID(az(reader_profile, "ad", "signed-in-user", "show", "--query", "id", "-o", "tsv")))
except ValueError:
    raise SystemExit("The signed-in user's object ID is not a valid UUID.")

token = az(
    sp_profile, "account", "get-access-token", "--resource",
    "https://api.fabric.microsoft.com", "--query", "accessToken", "-o", "tsv",
)

def fabric(method, path, body=None):
    request = urllib.request.Request(
        "https://api.fabric.microsoft.com/v1/" + path,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json",
            "x-ms-fabric-skill": "azmon-mirroredcatalogs-operations-cli",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            details = json.load(error)
        except (ValueError, UnicodeDecodeError):
            details = {}
        if not isinstance(details, dict):
            details = {}
        raise SystemExit(
            f"Fabric request failed: HTTP {error.code}, "
            f"code {details.get('errorCode', 'unknown')}, request ID {details.get('requestId', 'unknown')}."
        )

existing_id = os.environ.get("AZMON_CONNECTION_ID", "")
if existing_id:
    try:
        connection_id = str(uuid.UUID(existing_id))
    except ValueError:
        raise SystemExit("AZMON_CONNECTION_ID must be a valid UUID.")
    connection = fabric("GET", "connections/" + connection_id)
    if (connection["connectionDetails"]["type"] != "AzureMonitorMirroredCatalog"
            or connection["connectionDetails"]["path"].split(";", 1)[0].lower() != workspace_id.lower()
            or connection["credentialDetails"]["credentialType"] != "ServicePrincipal"
            or connection.get("myRole") not in ("Owner", "UserWithReshare")):
        raise SystemExit("The existing connection does not match the source, credential, or required sharing role.")
    print(f"Using existing connection: {connection['displayName']} ({connection_id})", flush=True)
else:
    secret = az(
        reader_profile, "keyvault", "secret", "show",
        "--vault-name", os.environ["AZURE_KEY_VAULT_NAME"],
        "--name", os.environ["AZURE_KEY_VAULT_SECRET_NAME"], "--query", "value", "-o", "tsv",
    )
    if not secret:
        raise SystemExit("The Key Vault secret was empty.")
    body = {
        "connectivityType": "ShareableCloud",
        "displayName": os.environ["AZMON_CONNECTION_NAME"],
        "connectionDetails": {
            "type": "AzureMonitorMirroredCatalog",
            "creationMethod": "AzureMonitorMirroredCatalog.Contents",
            "parameters": [{"name": "workspaceId", "dataType": "Text", "value": workspace_id}],
        },
        "privacyLevel": "Organizational",
        "credentialDetails": {
            "singleSignOnType": "None", "connectionEncryption": "NotEncrypted",
            "skipTestConnection": False,
            "credentials": {
                "credentialType": "ServicePrincipal", "tenantId": os.environ["AZURE_TENANT_ID"],
                "servicePrincipalClientId": os.environ["AZURE_DEPLOYMENT_APP_ID"],
                "servicePrincipalSecret": secret,
            },
        },
    }
    connection = fabric("POST", "connections", body)
    connection_id = str(uuid.UUID(connection["id"]))
    print(f"Connection created: {connection['displayName']} ({connection_id})", flush=True)

try:
    path = f"connections/{connection_id}/roleAssignments"
    continuation = None
    seen = set()
    existing_role = None
    while True:
        page = fabric("GET", path + ("?" + urllib.parse.urlencode({"continuationToken": continuation}) if continuation else ""))
        for assignment in page["value"]:
            principal = assignment["principal"]
            if principal.get("type") == "User" and principal.get("id", "").lower() == reader_id.lower():
                existing_role = assignment["role"]
                break
        if existing_role:
            break
        continuation = page.get("continuationToken")
        if not continuation:
            break
        if continuation in seen:
            raise SystemExit("Connection role listing repeated a continuation token.")
        seen.add(continuation)
    if existing_role in ("User", "UserWithReshare", "Owner"):
        print(f"Existing connection role retained for {reader['user']['name']}: {existing_role}.")
    elif existing_role:
        raise SystemExit(f"The user has connection role {existing_role}; review it before retrying.")
    else:
        grant = fabric("POST", path, {"principal": {"id": reader_id, "type": "User"}, "role": "User"})
        if (grant.get("principal", {}).get("id", "").lower() != reader_id.lower()
                or grant.get("principal", {}).get("type") != "User" or grant.get("role") != "User"):
            raise SystemExit("Fabric did not confirm the requested connection role.")
        print(f"Connection User access granted to {reader['user']['name']}.")
except (SystemExit, urllib.error.URLError, OSError, ValueError, KeyError) as error:
    raise SystemExit(
        f"Connection {connection_id} exists, but access was not confirmed: {error}\n"
        f"After resolving the error, set AZMON_CONNECTION_ID={connection_id} before retrying."
    )
PY
```

The API request contains the secret; do not enable HTTP request logging or share
request bodies. Azure Monitor is not currently listed among the
[connectors documented for Key Vault references](https://learn.microsoft.com/en-us/fabric/data-factory/azure-key-vault-reference-configure#supported-connectors-and-authentication-types),
so the example does not assume that a Fabric Key Vault reference is supported.
Connection creation alone does not create a mirrored item or enable an agent.

Remove the role assignment, custom role definition if unused, Fabric workspace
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

Edit **the same private parameter file**. Preserve the capacity and Grafana values
from stage 1. Change its existing `deployCollector` entry to `true`, then add the
query URI returned by the bootstrap:

```bicep
param deployCollector = true
param kustoClusterUri = 'https://<your-query-service-host>.kusto.fabric.microsoft.com'
param kustoDatabase = 'Observability'
```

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

Then delete the dedicated Azure resource group through the Azure portal. This
removes the collector, job, environment, diagnostic workspace, Grafana, identity
and any capacity created in that group. An existing capacity outside the group is
not removed. Azure resource-group deletion does not delete the Fabric workspace;
Fabric and Azure cleanup are separate operations.

Setting Bicep creation flags back to `false` in an incremental deployment does
not delete existing resources or stop their charges. If retaining a paid capacity
for later, follow the Fabric administrator's suspend/resume procedure and check
the impact on its other workspaces. Verify cleanup in both Azure and Fabric and
review billing separately.
