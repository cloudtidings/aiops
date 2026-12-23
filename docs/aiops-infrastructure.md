# RTI AIOps production infrastructure

This is an **opt-in deployment**, not an upgrade of a demo state. The
[driver](../scripts/aiops-infra.py) runs one phase per invocation. Its default
is an offline scope preview, **not** an Azure inventory or Terraform diff.
No phase registers providers, changes CLI accounts, buys capacity, deploys
Grafana, Event Hubs, demo jobs or Helm workloads, configures notifications,
or grants Fabric access to agents. See [monitoring](aiops-monitoring.md)
and the [SRE agent guide](sre-agent.md) for separate downstream changes.

## 1. Review locally, then obtain cost and scope approval

From the checkout root with Python 3.10+:

```powershell
python -B scripts\aiops-infra.py
python -B -m unittest discover -s tests -p test_aiops_infra.py -v
python -B -m unittest discover -s tests -p test_collector_profile.py -v
python -B -m unittest discover -s tests -p test_azmon_mirrored_catalog.py -v
```

With Terraform 1.14.3 and the locked AzureRM provider available locally,
use a clean checkout and an offline filesystem mirror for `init` (otherwise it
can contact the registry). The tests use mock providers and plan only.

```powershell
terraform -chdir=infra\terraform fmt -check -recursive
terraform -chdir=infra\terraform init -backend=false -input=false -lockfile=readonly
terraform -chdir=infra\terraform validate
terraform -chdir=infra\terraform test
```

Stop here until cost, data handling, permissions, region and network design
are approved. Obtain **separate deployment approval** for each write below.
Do not run command blocks as a batch. No approval flag represents an approval
record; retain the reviewer, plan digest and change authorization privately.

| Review | Proposed scope and checks |
| --- | --- |
| Target | One enabled Azure public-cloud subscription and tenant, existing `rg-aiops` in `australiaeast`. Recheck inventory, reserved names, locks, policies and the separate AKS-managed `rg-aiops-aks-nodes` group. Do not adopt an existing cluster. |
| Foundation | `prod-id-collector-aiops`, `aiops-workspace` (PerGB2018, 30 days) and workspace-based `prod-appi-aiops`. Budget for ingestion, extra retention, queries, Container Apps diagnostics and duplicate telemetry. No storage or capacity purchase is implicit. |
| Runtime | New `prod-aks-aiops`, Standard tier, three `Standard_D4ds_v5` Azure Linux nodes on zones 1/2/3, 64 GiB ephemeral OS, Azure CNI overlay/Cilium. Check regional and family quota for 12 vCPU **plus** at least one surge node (16 total), rotation headroom, SKU/zone and temporary disk support. Include control plane, load balancer, egress/IP, private networking and DNS. |
| Container Apps | Consumption environment `prod-cae-aiops`, internal HTTPS `prod-ca-aiops`, two continuously warm replicas at 0.5 vCPU/1 GiB each. Check regional quota and size queues, retries and load limits before production traffic. |
| Fabric | Existing active paid [Fabric F or Fabric-enabled Power BI Premium P capacity](https://learn.microsoft.com/en-us/fabric/enterprise/licenses) only. Budget for Eventhouse uptime/ingestion, materialized views, storage, mirror and external Delta acceleration, cross-region traffic, agents and rules. Verify capacity region, tenant settings, data residency and preview availability before any cross-geo copy or access. Stop when unsupported; do not silently change region. |

Require a subscription administrator to confirm the required providers are
already registered, including ManagedIdentity, OperationalInsights, Insights,
App, ContainerService, Compute, Network and Storage. Confirm permissions for
resource creation, identity assignment and cluster-scoped role assignments.
Use an approved Entra group object ID for AKS where possible. The module
assigns AKS RBAC Cluster Admin and Cluster User **at the cluster only**.
Local accounts are disabled; OIDC and workload identity are enabled.

## 2. Prepare private settings and separate remote state

Use a dedicated operator session signed in to the approved tenant and
subscription. The driver uses Azure CLI authentication, checks the active
tenant, subscription, cloud and existing group ID, region and provisioning
state before every live phase, and rejects auto-loaded variable files,
overrides and local state in the Terraform root. Use a private, access-controlled
folder **outside the checkout**, one per deployment, with no other Terraform
workspaces. Keep its settings, backend metadata, plans, outputs and logs
private. Plans and state can contain sensitive provider data and raw YAML.

Initial read-only `verify` needs only `tenant_id`, `subscription_id`,
`resource_group_name`, `location` and `capacity_id` for the empty group.
Use an Azure CLI login with inventory read access and permission to list the
approved capacity. The full `production.local.json` shape for later phases
is below; replace placeholders privately. Omit the three `collector_*`
settings until [runtime preparation](#5-plan-and-approve-both-runtimes).
They are required for **preview with settings**, `plan-runtime` and
`apply-runtime`, not verification, foundation or Fabric setup.

```json
{
  "tenant_id": "<approved tenant UUID>",
  "subscription_id": "<approved subscription UUID>",
  "resource_group_name": "rg-aiops",
  "location": "australiaeast",
  "state_resource_group": "<approved storage group>",
  "state_storage_account": "<existing storage account>",
  "state_container": "<existing private blob container>",
  "capacity_id": "<existing paid Fabric capacity UUID, not ARM ID>",
  "workspace_id": "<existing approved Fabric workspace UUID>",
  "aks_admin_principal_id": "<administrator object UUID>",
  "aks_admin_principal_type": "Group",
  "collector_policy_path": "<absolute private path to collector-policy.local.json>",
  "collector_config_path": "<absolute private path to collector-container-apps.local.yaml>",
  "collector_config_sha256": "<approved Container Apps output SHA-256, 64 lowercase hex digits>"
}
```

- For **new** `AIops Workspace`, first confirm with the tenant administrator
  that an invisible namesake does not exist. Omit `workspace_id` and set
  `"create_workspace": true` only for the approved creation. After creation
  remove that flag and pin the verified UUID. For an existing workspace use
  its exact name and UUID. Capacity reassignment is never automatic.
- To reuse a LAW instead of creating `aiops-workspace`, set
  `existing_workspace_id` to its full ARM ID in the same subscription, group
  and region **before** the first plan. This is a read-only Terraform data
  source, not an import. Verify retention, access policy and destinations.
  Do not switch ownership modes after deployment.
- The driver permits exactly three `Standard_D4ds_v5` nodes. If zonal
  capacity is unavailable, review a supported subset of `zones` or
  explicitly set `zones` to `[]` with availability-risk approval. There is
  no automatic resize, retry in another region or public fallback.
- Default AKS API access is **private**. Arrange a routed management runner
  and private DNS resolution for the AKS network before relying on access.
  Authorized IP ranges are incompatible with private AKS. Only for a separately
  approved restricted public API, set `allow_restricted_public_api` to `true`
  **and** `aks_authorized_ip_ranges` to dedicated static egress IPv4 CIDRs
  (prefer `/32`, never broader than `/24`). This exposes the API to those
  sources; it is not a private cluster. Review as a day-zero choice. No public
  application ingress is installed; outbound load balancer IPs still incur cost.

Use an existing approved storage account in this subscription, with Entra Blob
Data Contributor on the container, recovery/versioning, locking and a reachable
private path. If unavailable, stop and separately plan, review and approve
[state bootstrap](terraform-deployment.md#optionally-bootstrap-new-state-storage)
in its **own** state. Do not use local-state overrides, demo keys, shared keys
or automatic migration. The wrapper uses the private folder's `.terraform`
cache and the fixed key `aiops/prod/infrastructure.tfstate` for both phases.

```powershell
$private = '<absolute private deployment folder>'
$settings = Join-Path $private 'production.local.json'
$driver = 'scripts\aiops-infra.py'
python $driver preview
```

Without settings this is an offline scope summary only. It does not check
collector files, capacity, quotas or permissions. After approval for discovery:

```powershell
python $driver verify --settings $settings
```

`verify` reads the Azure account, group, resource inventory and accessible
Fabric capacities, without Terraform or state access. It expects an empty
group (or just the explicitly selected LAW) **before** foundation creation.
It prints the returned SKU and region. The driver rechecks these during
foundation and Fabric/runtime plans and writes. It rejects inactive, trial
(including `FT1`), unknown or missing SKUs and missing regions. Check the
reported region against residency approvals; do not assume it is Australia
East. No phase creates capacity. After state authorization:

```powershell
python $driver init --settings $settings --approve
```

`init` can initialize a state blob and installs locked providers; it does not
create storage. Check that the backend and default workspace are dedicated.

## 3. Plan and approve the foundation

```powershell
python $driver plan-foundation --settings $settings
```

Terraform planning reads live resources and can lease state; it does not
apply infrastructure. Inspect the full diff, identifiers and proposed costs.
Expect only the identity, LAW (unless reused) and Application Insights.
Keep the emitted SHA-256 with the reviewed plan. **Stop for approval.**

```powershell
python $driver apply-foundation --settings $settings --reviewed-sha256 '<approved foundation digest>' --approve
```

Apply uses only the saved plan, not a fresh implicit plan. The script checks
inputs, backend and digest, and rejects destructive, replacement, import and
out-of-scope resource types. Review in-place changes too. If anything fails,
inspect actual state and partial resources, correct the cause, plan again and
obtain new approval. Never destroy, force-unlock, recreate, or apply a
foundation-only plan to a running installation. Use `plan-runtime` for later
changes to the combined deployment.

## 4. Fabric and ingestion grant are separate gates

Confirm capacity assignment rights, workspace/item creation rights and KQL
schema administration. Review [schema.kql](../fabric/schema.kql) before any
creation: it includes streaming ingestion, seven-day raw retention, one-day
hot cache and demo-oriented materialized views. If unsuitable, stop for a
reviewed schema change. The [existing bootstrap](../scripts/bootstrap-fabric.py)
uses demo descriptions; it does not install the monitoring functions.

```powershell
python $driver plan-fabric --settings $settings
```

Review this read-only discovery for **AIops Workspace > AIops (Eventhouse) >
AIops (KQL database)**. Verify the item names, capacity, proposed creations and
geo. Only if creation is necessary and approved:

```powershell
python $driver fabric --settings $settings --approve
```

Pin the workspace UUID and repeat `plan-fabric`. Existing databases must have
the correct parent; reuse never updates the schema. Independently verify
`OTELLogs`, `OTELTraces`, `OTELMetrics`, policies and views, especially after
partial provisioning. Repair missing definitions only after a separate review.

```powershell
python $driver grant --settings $settings
```

This **prints** a proposed KQL command; it does not execute it. A database
administrator must verify the query endpoint, inspect `.show database
['AIops'] principals`, approve and add only the missing database `ingestors`
grant using the collector **client** ID and tenant, not the object ID. Verify
the principal after propagation. `--grant-verified` is an operator attestation,
not an automated permission test. Do not give the collector workspace access.

## 5. Plan and approve both runtimes

1. Follow [monitoring step 3](aiops-monitoring.md#3-render-validate-and-deploy-the-production-collectors)
   to review the private service/environment policy, render **both** platforms,
   validate with the pinned collector and run the offline smoke tests. Review
   producer access, redaction, self-metrics, managed identity and exporter
   destinations. No credentials belong in YAML. The demo and AKS profiles
   are not Container Apps inputs.
2. After review, add the three `collector_*` settings from step 2. Both files
   must be outside the checkout; use absolute paths (escape backslashes as
   `\\` in JSON). Pin the approved `container-apps` **output** digest, without
   `sha256:`. Do not use the base/policy header, AKS output or plan digest.
3. Run the offline settings preview. It re-renders `container-apps` from
   `collector_policy_path`, compares the complete UTF-8 bytes with
   `collector_config_path` and checks `collector_config_sha256`. Even a
   newline conversion fails. Both runtime phases repeat this before discovery.
   Do not edit YAML or just replace a failed digest: review changes, re-render,
   validate, renew approval and generate a new plan.

```powershell
python $driver preview --settings $settings
```

Only after the separate ingestion grant has been verified:

```powershell
python $driver plan-runtime --settings $settings --grant-verified
```

The driver checks the saved plan on creation and again before apply. It
requires one `prod-ca-aiops` app at `module.collector[0].azurerm_container_app.collector`,
one `collector` container and one known, literal `OTEL_CONFIG` whose UTF-8
bytes hash to the approved configuration digest. Missing, unknown, duplicate
or mismatched values stop the operation, even if the input path is unchanged.
The policy and approval digest are driver inputs, not Terraform variables.

Runtime Terraform output is suppressed because it can include raw YAML.
Inspect the full `runtime.tfplan` privately with the same provider cache in
a protected, non-recorded session. Do not log, paste or publish the output.

```powershell
$env:TF_DATA_DIR = Join-Path $private '.terraform'
terraform -chdir=infra\terraform show "$private\runtime.tfplan"
```

Check for the preserved foundation, **new** AKS cluster, intended RBAC and
federation, Container Insights rule and association, internal collector and
shared diagnostics. Stop if the diff includes unapproved resources, deletes,
unexpected drift or wrong endpoints. Obtain a separate runtime approval for
the **saved plan SHA-256** printed by the driver, not the YAML digest.

```powershell
python $driver apply-runtime --settings $settings --grant-verified --reviewed-sha256 '<approved runtime digest>' --approve
```

Repeat `plan-runtime` to check for drift. Verify private API/DNS connectivity
from the approved runner, node readiness and zones, diagnostic settings, DCR
association, collector health, internal-only HTTPS and identity bindings.

## 6. Onboard workloads and scope the Azure Monitor mirror

1. **Container Apps:** use the internal HTTPS OTLP output only from the same
   environment. It is not an endpoint for AKS. Restrict producers and validate
   sample traces, logs and metrics with approved traffic. Environment diagnostics
   are Container App console/system logs, not `ContainerLogV2`.
2. **AKS:** separately deploy a reviewed in-cluster collector and ClusterIP
   service, not the demo chart. Use namespace `aiops`, service account
   `otel-collector` annotated with `azure.workload.identity/client-id` and the
   collector client ID, and pod label `azure.workload.identity/use: "true"`.
   Use a workload-identity-capable exporter, enforce namespace/RBAC isolation,
   network policies, replicas, probes and disruption budgets. Validate the
   federated token path, query endpoint and arrival of approved OTLP signals.
   The managed monitoring agent and `Microsoft-ContainerLogV2` DCR collect
   eligible stdout/stderr, not arbitrary OTLP. Review namespace and agent
   exclusions, PII and volume before onboarding pods. Verify fresh LAW rows.
3. **Application Insights:** instrument request handling and trace logging
   with the Azure Monitor OpenTelemetry distribution or supported SDK. Obtain
   configuration privately, prefer Entra ingestion with a scoped Monitoring
   Metrics Publisher grant, review local-auth policy and disable key-based
   ingestion where required. Propagate W3C IDs, stable service names and
   environment labels. Exercise real approved traffic. Neither provisioning
   Application Insights nor exporting only to Eventhouse creates `AppRequests`
   or `AppTraces`. Check timestamps, roles, sampling and unintended duplicates.
4. **Mirror Azure Monitor:** separately authorize a connection to the exact
   LAW and an item in `AIops Workspace`. Verify connector support in both
   regions, same tenant, cross-geo policy and additional storage/egress. Confirm
   workspace item-write, connection User/reuse rights, source read/query and
   connector-specific authorization. Review [identity setup](../scripts/setup-azmon-deployment-identity.py)
   separately: its role includes role-assignment write, not just log reads.
   [Connection setup](../scripts/create-azmon-connection.py) can grant Owner.
   Neither is invoked here.
5. Confirm the tenant permits the Mirrored catalog item. Choose **one** path
   below. Only **AppRequests, AppTraces, ContainerLogV2** are approved.
   Only tables with recent streaming data may appear. If any are missing,
   verify source traffic, permissions, scope and sync, then retry discovery.
   Stop if exact selection is unavailable. No sibling tables, all-tables
   fallback or replacement of an existing item are approved.

### Existing service-principal connection

Use the [catalog helper](../scripts/create-azmon-mirrored-catalog.py) with
**`--aiops`**. Without this switch its demo behavior includes all current
and future tables. Use an isolated Azure CLI profile signed in as the
approved service principal. Supply the verified IDs privately, including
the LAW **workspace/customer GUID**, not its ARM ID, and the Fabric
workspace and paid capacity UUIDs from the reviewed Fabric plan. The
connection must already exist. The script does not grant permissions.

```powershell
$mirror = @(
  'scripts\create-azmon-mirrored-catalog.py', '--aiops',
  '--tenant-id', $env:AUTHORIZED_TENANT_ID,
  '--auth-mode', 'ServicePrincipal', '--app-id', $env:AUTHORIZED_APP_ID,
  '--workspace-id', $env:AIOPS_WORKSPACE_ID, '--capacity-id', $env:AIOPS_CAPACITY_ID,
  '--connection-id', $env:AIOPS_CONNECTION_ID, '--source-workspace-id', $env:AIOPS_LAW_CUSTOMER_ID,
  '--name', 'aiops-azmon'
)
python -B @mirror
```

This preview performs read-only discovery. Use the narrowest approved
selectable parent: omit `--scope` for a selectable root or append one
`--scope` per discovered segment in root-first order. Review each
[discovered table namespace](https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/discovery/list-tables)
and the exact three [mountedTables](https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/mirrored-catalog-definition)
entries. Stop on ambiguity, a different binding or a broader catalog.
Only after **separate approval** for the exact preview:

```powershell
python -B @mirror --apply
```

The helper rediscovers the tables and verifies the item and definition
on reuse or after creation. It never edits an existing item. A failed
readback can mean creation already succeeded; inspect the item before
retrying. Re-run preview to verify the binding without another write.

### Same-tenant workspace identity alternative

For a same-tenant deployment, Microsoft recommends a
[workspace identity](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial)
instead of personal credentials. Sign in as the approved user and follow the
[standalone identity and connection steps](deployment.md#identity-for-azure-monitor-mirroring)
with `AZMON_AUTH_MODE=WorkspaceIdentity`. Separately approve provisioning
the identity as workspace Admin and granting the [connection creation role](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor#security-and-permissions)
and **Reader** for table discovery at the LAW scope. Reader alone is not
sufficient to create the connection.

For the restricted preview above, replace the `--auth-mode` line (including
`--app-id`) with `'--auth-mode', 'WorkspaceIdentity',` and use the verified workspace
identity connection ID. Keep `--aiops`, the explicit IDs and the same exact
three-table approval gate. Do **not** use `--all-tables` or the main setup
catalog stage for this restricted deployment.

### Verify the result

Allow about 15 minutes for initial shortcuts. Only **new** data is mirrored;
there is no historical backfill. Compare the actual mirrored set with all
three approved tables, including checking for extras. Verify refresh status
and stop on a mismatch. The automatic endpoint is not the existing `AIops`
database. Follow [monitoring setup](aiops-monitoring.md) for separately
approved external Delta registrations and acceleration in **AIops**. Verify
the actual OneLake paths, schema, freshness and `external_table()` reads as
each authorized consumer before enabling any rule, app or [agent](sre-agent.md).
