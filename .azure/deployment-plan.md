# Azure deployment plan: private Key Vault

> **Status:** Planning

## 1. Project overview

Add an optional private Key Vault stage to the existing observability deployment.
This change is preparation only. No live subscription, tenant or vault is selected.

## 2. Requirements

Development sample, small scale, cost-optimized. Keep subscription and location
as setup inputs (`AZURE_SUBSCRIPTION_ID`, `LOCATION`, default `australiaeast`).
Validate locally only. Do not record secrets or actual resource identifiers here.

## 3. Components

- `setup.sh`: Bash orchestration, interactive choices and Azure CLI.
- `infra/optional/`: standalone resource-group Bicep templates.
- `scripts/create-azmon-connection.py`: existing user-profile secret reader.

## 4. Recipe

Use the existing Azure CLI and Bicep workflow, not a new deployment stack.

## 5. Architecture

Standard RBAC vault with public access disabled in the monitoring group,
private endpoint in an existing subnet and linked Key Vault private DNS.
Seed the named secret only when missing. Grant secret-scoped read access
only for a new Azure Monitor connection using the provisioned vault.

## 6. Provisioning limits

Zero live deployments are in scope. Subscription quotas, DNS visibility, IP
capacity and permissions must be checked against the selected target before
an actual deployment.

## 7. Execution checklist

- [x] Confirm requirements, offline context and deployment approach.
- [ ] Verify Azure contracts and finalize the resource inventory.
- [ ] Confirm plan.
- [ ] Implement the optional deployment and document its inputs.
- [ ] Check private networking, secret handling and least-privilege access.
- [ ] Run offline checks.

## 8. Validation proof

No live deployment or capacity verification authorized.
