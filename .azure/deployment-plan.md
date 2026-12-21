# Azure deployment plan: on-call access and private Key Vault

> **Status:** Executing

Prepared: 2026-12-21

## 1. Project overview

Modify the existing observability deployment to prepare and grant on-call app
access and add an optional private Key Vault. No live target is selected.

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
- `scripts/create-azmon-connection.py`: existing user-profile secret reader.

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
- Check Azure actions and Fabric roles in standalone `--check-permissions`,
  before `--apply` writes and after interactive confirmation. Report
  unverified permissions separately and stop on blockers. Do not elevate
  the deployment account or read any secret value in preflight.

## 6. Provisioning limits

| Type | Maximum addition per future opt-in deployment | Constraint |
| --- | --- | --- |
| Fabric KQL tables and grants | 4 tables, 2 grants | Existing capacity and database administration |
| Microsoft.KeyVault/vaults and vaults/secrets | 1 each | Globally available vault name, ARM secret write permission |
| Microsoft.Network/privateEndpoints | 1 | One available private IP and subnet join permission |
| Microsoft.Network/privateDnsZones and virtualNetworkLinks | 1 each | No conflicting VNet link; 0 new if reusing a linked zone |
| Microsoft.Network/privateEndpoints/privateDnsZoneGroups | 1 | Permission to join the zone |
| Microsoft.Authorization/roleAssignments | 1 | Only for new connection, secret-scoped |

Offline preparation creates zero cloud resources. Current usage and quotas
are not assessed: the operator selected offline validation, not a specific
subscription. Check live limits, available IPs and permissions before applying.

## Research summary

- [Database roles](https://learn.microsoft.com/kusto/management/manage-database-security-roles?view=microsoft-fabric)
  must precede [table roles](https://learn.microsoft.com/kusto/management/manage-table-security-roles?view=microsoft-fabric).
  Use additive commands and read back the intended principal and role.
- [Key Vault Private Link](https://learn.microsoft.com/azure/key-vault/general/private-link-service)
  requires private DNS resolution from secret readers.
- [ARM secret resources](https://learn.microsoft.com/azure/azure-resource-manager/bicep/key-vault-parameter)
  support secure input without opening public access. The
  [create-only decorator](https://learn.microsoft.com/azure/azure-resource-manager/bicep/resource-declaration#onlyifnotexists)
  preserves existing resources.

## 7. Execution checklist

- [x] Confirm requirements, offline context and deployment approach.
- [x] Verify Azure contracts and finalize the resource inventory.
- [x] Confirm plan: both stages, Group by default or an individual User.
- [x] Add and test on-call schema preparation and verified grants.
- [ ] Add standalone and automatic read-only permission checks.
- [ ] Implement the optional deployment and document its inputs.
- [ ] Check private networking, secret handling and least-privilege access.
- [ ] Run offline checks.

## 8. Validation proof

No live deployment or capacity verification authorized.
