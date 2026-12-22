# Azure deployment plan: access, private Key Vault, mirror authentication and AKS monitoring

> **Status:** Approved (AKS monitoring code and offline checks only; no live validation or deployment authorized)

Prepared: 2026-12-21

## 1. Project overview

Modify the existing observability deployment to prepare and grant on-call app
access, add an optional private Key Vault and support a choice of Azure Monitor
mirroring credentials. No live target is selected.

## 2. Requirements

Development sample, small scale, cost-optimized. Keep subscription and location
as setup inputs (`AZURE_SUBSCRIPTION_ID`, `LOCATION`, default `australiaeast`).
Validate locally only. Do not record secrets or actual resource identifiers here.

## 3. Components

- `setup.sh`: Bash orchestration, interactive choices and Azure CLI.
- `scripts/check-deployment-permissions.py`: read-only deployment preflight.
- `scripts/deploy-aiops-monitoring.py` and `fabric/oncall.kql`: Fabric KQL
  schema, checks and role assignments.
- `infra/optional/`: standalone resource-group Bicep templates.
- `infra/optional/aks-demo.bicep`: AKS provisioning through the managed
  cluster API, not changes to individual nodes or scale sets.
- `scripts/setup-azmon-deployment-identity.py`, `scripts/create-azmon-connection.py`
  and `scripts/create-azmon-mirrored-catalog.py`: selected Azure Monitor identity,
  source grants, connection and catalog deployment.

## 4. Recipe

Use the existing Azure CLI and Bicep workflow, not a new deployment stack.

## 5. Architecture

- When apps are selected, replace self-attestation with an explicit Entra
  security group or user object ID. After database bootstrap, prepare and
  validate the four on-call tables, grant Database Viewer and Table Ingestor
  on `OnCallRoster` only, then verify the assignments before app publication.
  Never infer the app audience from the deployment or admin account.
- Offer private vault provisioning in baseline and custom modes, off by
  default. Use the monitoring resource group for a Standard RBAC vault
  with soft delete, purge protection and public network access disabled.
  Join an existing non-delegated subnet in the selected subscription. Use
  the VNet region for the endpoint and the `vault` subresource.
- Create and link `privatelink.vaultcore.azure.net` with registration off,
  or verify an existing linked zone. Do not change the subnet or an
  unrelated vault. Require an approved endpoint before seeding a secret.
- Accept an existing service-principal credential only for a missing secret:
  hidden input after confirmation, or protected standard input for automation.
  Use a secure Bicep parameter and ARM's create-only guard, not command-line
  values or local parameter files. Only a new connection using this vault
  grants the configured reader user Key Vault Secrets User on that secret.
  Reading the secret for the connection requires private connectivity and DNS.
- Document using a separate Azure CLI service-principal profile for setup.
- During `--check-permissions`, `--apply` and confirmed interactive runs,
  install missing Bicep, Container Apps and selected Grafana commands in
  the active CLI profile, then verify them before cloud checks. Use the
  built-in `az resource show` for RUM instead of the Application Insights
  extension. Keep plans and unconfirmed interactive runs free of installs.
- Check Azure actions and Fabric roles in standalone `--check-permissions`,
  before `--apply` writes and after interactive confirmation. Report
  unverified permissions separately and stop on blockers. Do not elevate
  the deployment account or read any secret value in preflight.
- Demo group access: keep the configured subscription and region
  as inputs. Check the active tenant before Entra lookups; use subscription
  arguments only on Azure resource commands. Check provider registration with
  the same `az provider show` command as apply. Create `DEMO_RESOURCE_GROUP`
  if missing, then ensure and verify Azure Contributor for the deployment
  service principal at that group only before deploying workloads. Reuse
  sufficient grants; leave AKS administrator permissions cluster-scoped.
- Keep Event Hubs enabled for full setup. Discover the workspace identity
  or defer a missing identity to the selected Azure Monitor Workspace Identity
  stage. Reject conflicting explicit object IDs. Recheck the selected
  workspace before assigning Data Receiver on the hub.
- Distinguish a forbidden workspace role listing from a duplicate assignment
  or mismatched principal type. Never choose a different administrator.
- When any Azure Monitor stage is selected, offer `ServicePrincipal`
  or `WorkspaceIdentity` (default). For the latter use
  the signed-in user for Fabric management and the target workspace identity
  for the same-tenant source. Check connector support, reuse or provision
  the workspace identity, verify source access and use only matching
  connections. Do not request SP profiles or secrets for this mode.
  Keep the existing separate deployment SP Contributor and admin grants.
- Enable AKS-managed Container Insights by default only when setup provisions
  AKS, with `ENABLE_AKS_CONTAINER_INSIGHTS=false` as the opt-out.
  Use managed identity, the runtime Log Analytics workspace resource ID and a
  cluster-scoped collection rule association for `Microsoft-ContainerLogV2`.
  All setup collection rules must use `LOG_ANALYTICS_WORKSPACE` in
  `LOG_ANALYTICS_RESOURCE_GROUP` when specified. Otherwise share the one
  generated platform workspace; never provision a separate AKS destination.
  Keep direct OpenTelemetry export to Eventhouse. Do not install the classic
  Dependency Agent, change node extensions or modify a bring-your-own cluster.
  Retain the current subscription and region inputs and validate offline.

## 6. Provisioning limits

| Type | Maximum addition per future opt-in deployment | Constraint |
| --- | --- | --- |
| Fabric KQL tables and grants | 4 tables, 2 grants | Existing capacity and database administration |
| Microsoft.KeyVault/vaults and vaults/secrets | 1 each | Globally available vault name, ARM secret write permission |
| Microsoft.Network/privateEndpoints | 1 | One available private IP and subnet join permission |
| Microsoft.Network/privateDnsZones and virtualNetworkLinks | 1 each | No conflicting VNet link; 0 new if reusing a linked zone |
| Microsoft.Network/privateEndpoints/privateDnsZoneGroups | 1 | Permission to join the zone |
| Microsoft.Authorization/roleAssignments | 1 | Only for new connection, secret-scoped |
| Demo resource group and role assignment | 1 each | Only when missing, no subscription-wide grant |
| Fabric workspace identity | 1 | Only for workspace identity mode, when absent and approved |
| Log Analytics role assignment | 1 | Only on the selected workspace, for the chosen identity |
| AKS monitoring add-on, data collection rule and association | 1 each | AKS provisioning only; reuse the runtime workspace; billable log ingestion |

Offline preparation creates zero cloud resources. Current usage and quotas
are not assessed: the operator selected offline validation, not a specific
subscription. Check live limits, available IPs and permissions before applying.

## Research summary

- [Azure RBAC assignments](https://learn.microsoft.com/azure/role-based-access-control/role-assignments-cli)
  use the service principal object ID, not the application ID. The built-in
  [Contributor role](https://learn.microsoft.com/azure/role-based-access-control/built-in-roles/privileged#contributor)
  does not grant role assignment rights.
- [Database roles](https://learn.microsoft.com/kusto/management/manage-database-security-roles?view=microsoft-fabric)
  must precede [table roles](https://learn.microsoft.com/kusto/management/manage-table-security-roles?view=microsoft-fabric).
  Use additive commands and read back the intended principal and role.
- [Key Vault Private Link](https://learn.microsoft.com/azure/key-vault/general/private-link-service)
  requires private DNS resolution from secret readers.
- [ARM secret resources](https://learn.microsoft.com/azure/azure-resource-manager/bicep/key-vault-parameter)
  support secure input without opening public access. The
  [create-only decorator](https://learn.microsoft.com/azure/azure-resource-manager/bicep/resource-declaration#onlyifnotexists)
  preserves existing resources.
- [Azure Monitor authentication](https://learn.microsoft.com/fabric/mirroring/catalog-mirroring/azure-monitor)
  and [workspace identity provisioning](https://learn.microsoft.com/rest/api/fabric/core/workspaces/provision-identity)
  distinguish the source credential from the caller. Check the tenant's supported
  credential types before attempting a new workspace-identity connection.
- [Get Workspace](https://learn.microsoft.com/rest/api/fabric/core/workspaces/get-workspace)
  returns `workspaceIdentity.servicePrincipalId` for Azure RBAC, separately
  from the workspace UUID and identity application ID.
- [List Workspace Role Assignments](https://learn.microsoft.com/rest/api/fabric/core/workspaces/list-workspace-role-assignments)
  requires Member or Admin and returns each principal's ID and type.
- [AKS monitoring](https://learn.microsoft.com/azure/azure-monitor/containers/kubernetes-monitoring-enable)
  supports a containerized agent. [Managed identity authentication](https://learn.microsoft.com/azure/azure-monitor/containers/container-insights-authentication)
  avoids workspace keys and the legacy Monitoring Metrics Publisher grant.
  Put the [collection rule](https://learn.microsoft.com/azure/azure-monitor/data-collection/data-collection-rule-create-edit)
  in the demo group but in the **workspace region**. Resolve that region from
  the runtime workspace ARM ID before AKS what-if, not from the cluster region
  or the Fabric connection's customer GUID.

## 7. Execution checklist

- [x] Confirm requirements, offline context and deployment approach.
- [x] Verify Azure contracts and finalize the resource inventory.
- [x] Confirm plan: both stages, Group by default or an individual User.
- [x] Add and test on-call schema preparation and verified grants.
- [x] Add standalone and automatic read-only permission checks.
- [x] Implement and verify both Azure Monitor authentication paths.
- [x] Implement the optional deployment and document its inputs.
- [x] Check private networking, secret handling and least-privilege access.
- [x] Check tenant-scoped Entra calls and verify demo group access.
- [x] Discover the Event Hubs receiver and distinguish workspace role conflicts.
- [x] Check provider state through the subscription-scoped Azure CLI.
- [x] Run offline checks.
- [x] Confirm the AKS monitoring scope and default.
- [x] Confirm the Container Insights resource and workspace contracts.
- [x] Implement AKS monitoring and scoped permission checks.
- [x] Verify enabled, disabled and reuse paths offline.
- [ ] All validation checks pass (requires an authorized Azure target).
  - [ ] Core validation: CLI, authentication, Bicep build, validation and what-if.
  - [x] Docker build: not applicable; setup uses existing container images.
  - [ ] Azure Policy validation.

## 8. Validation proof

AKS monitoring: 96 focused offline permission, catalog and setup tests passed.
`bicep build` and `bicep snapshot --mode Validate` confirmed the enabled
template targets the selected workspace and region with one cluster-associated
`ContainerLogV2` rule. The disabled template omits the profile, rule and
association. Neither snapshot deploys VM extensions or VM Insights automation.
Git Bash syntax, repository validation and whitespace checks passed. These
checks do not evaluate inherited policies or verify a live cluster.

For the deployment access and receiver changes, 130 offline tests passed
with `python -m unittest discover -s tests -p 'test_*.py' -k 'test_deployment_permissions.' -k 'test_key_vault.' -k 'test_bootstrap.' -k 'test_azmon_'`.
All 40 installer tests passed with `python -m unittest discover -s tests -p test_setup.py`.
Git Bash `bash -n setup.sh` and `bash setup.sh --plan` with the receiver
unset passed, as did `python scripts/validate_repository.py` and `git diff --check`.
The tests use simulated Azure and Fabric responses, not live role assignments.

Offline only: 78 bootstrap, identity and catalog tests, 9 permission-reader
tests and 5 focused fake-CLI orchestration tests passed. The Azure CLI
standard-input parameter parser was verified using a dummy value.
The final mirroring, permission and vault test run passed 73 tests; all
37 setup tests passed separately. Both optional vault templates compiled
with create-only guards and no secret output. Repository links, Bash syntax
and the documented sign-in sequence with a mocked CLI passed.
No live deployment or capacity verification authorized.
