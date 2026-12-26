#!/usr/bin/env bash
# Run with Bash, not "source": failures must stop the deployment.
set -Eeuo pipefail
umask 077
# Keep operator addresses out of tracing and unrelated child processes, including app builds.
set +x
export -n AIOPS_MIRROR_REFRESH_OPERATORS AIOPS_MIRROR_SHORTCUT_OPERATORS SRE_OPERATORS
export -n SRE_CALLER_CLIENT_SECRET SRE_TRIGGER_URL SRE_TRIGGER_REVIEW_VERIFIED
# Git Bash must not reinterpret ARM IDs as local filesystem paths.
export MSYS2_ARG_CONV_EXCL="${MSYS2_ARG_CONV_EXCL:+$MSYS2_ARG_CONV_EXCL;}collectorIdentityId=;environmentId=;logAnalyticsWorkspaceId=;/subscriptions/"
# With errtrace, a failed subshell also triggers ERR in its parent.
trap '(( BASH_SUBSHELL )) || printf "Setup failed at line %s. Review the error and deployed resources before retrying.\n" "$LINENO" >&2' ERR

# Parse the entire deployment before running it. Exit inside the group so Bash
# never reads a replacement script or an appended tail after a mid-run edit.
{
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

export AZURE_TENANT_ID="${AZURE_TENANT_ID:-}"
export AZURE_SUBSCRIPTION_ID="${AZURE_SUBSCRIPTION_ID:-}"
export AZURE_DEPLOYMENT_APP_ID="${AZURE_DEPLOYMENT_APP_ID:-}"
export RESOURCE_GROUP="${RESOURCE_GROUP:-rg-observability}"
export DEMO_RESOURCE_GROUP="${DEMO_RESOURCE_GROUP:-rg-observability-demo-apps}"
export LOCATION="${LOCATION:-australiaeast}"
export FABRIC_CAPACITY_ID="${FABRIC_CAPACITY_ID:-}"
export FABRIC_ADMIN_PRINCIPAL_ID="${FABRIC_ADMIN_PRINCIPAL_ID:-}"
export FABRIC_ADMIN_PRINCIPAL_TYPE="${FABRIC_ADMIN_PRINCIPAL_TYPE:-User}"
export ONCALL_PRINCIPAL_TYPE="${ONCALL_PRINCIPAL_TYPE:-Group}"
export WORKSPACE_NAME="${WORKSPACE_NAME:-WKS-Observability}"
export EVENTHOUSE_NAME="${EVENTHOUSE_NAME:-Observability}"
FOUNDATION_DEPLOYMENT="${FOUNDATION_DEPLOYMENT:-observability}"
RUNTIME_DEPLOYMENT="${RUNTIME_DEPLOYMENT:-observability}"
DEMO_DEPLOYMENT="${DEMO_DEPLOYMENT:-observability-demo}"
AKS_DEPLOYMENT="${AKS_DEPLOYMENT:-observability-aks}"
OUTPUT_DIR="${OUTPUT_DIR:-$ROOT/output}"

DEPLOY_GRAFANA="${DEPLOY_GRAFANA:-true}"
DEPLOY_FABRIC_DASHBOARDS="${DEPLOY_FABRIC_DASHBOARDS:-true}"
DEPLOY_KEY_VAULT="${DEPLOY_KEY_VAULT:-false}"
RUN_DEMO="${RUN_DEMO:-true}"
UPDATE_SCHEMA="${UPDATE_SCHEMA:-true}"
export AZMON_AUTH_MODE="${AZMON_AUTH_MODE:-WorkspaceIdentity}"
export PLATFORM_DCR_NAME="${PLATFORM_DCR_NAME:-}"
ENABLE_AZMON_IDENTITY="${ENABLE_AZMON_IDENTITY:-true}"
ENABLE_AZMON_CONNECTION="${ENABLE_AZMON_CONNECTION:-true}"
ENABLE_AZMON_CATALOG="${ENABLE_AZMON_CATALOG:-true}"
ENABLE_AKS="${ENABLE_AKS:-true}"
PROVISION_AKS="${PROVISION_AKS:-true}"
START_AKS_IF_STOPPED="${START_AKS_IF_STOPPED:-false}"
ENABLE_AKS_CONTAINER_INSIGHTS="${ENABLE_AKS_CONTAINER_INSIGHTS:-true}"
ENABLE_RUM="${ENABLE_RUM:-true}"
ENABLE_EVENT_HUBS="${ENABLE_EVENT_HUBS:-true}"
ENABLE_APPS="${ENABLE_APPS:-true}"
ENABLE_MONITORING="${ENABLE_MONITORING:-true}"
ENABLE_SRE_AGENT="${ENABLE_SRE_AGENT:-true}"
ENABLE_DATA_AGENT="${ENABLE_DATA_AGENT:-true}"
ENABLE_OPS_AGENT="${ENABLE_OPS_AGENT:-true}"
ENABLE_SRE_GRANTS="${ENABLE_SRE_GRANTS:-true}"
export SRE_AGENT_NAME="${SRE_AGENT_NAME:-sre-aiops}"
MONITORING_APP_NAME="${MONITORING_APP_NAME:-app-observability}"
GRAFANA_ADMIN_PRINCIPAL_TYPE="${GRAFANA_ADMIN_PRINCIPAL_TYPE:-User}"
AKS_ADMIN_PRINCIPAL_TYPE="${AKS_ADMIN_PRINCIPAL_TYPE:-User}"

fail() { printf '%s\n' "$*" >&2; exit 1; }
usage="Usage: bash setup.sh [--plan|--check-permissions|--apply|--interactive]"
mode="${1:---plan}"
(( $# <= 1 )) || fail "$usage"
case "$mode" in
  --plan|--check-permissions|--apply|--interactive) ;;
  *) fail "$usage" ;;
esac

uuid_pattern='^[[:xdigit:]]{8}(-[[:xdigit:]]{4}){3}-[[:xdigit:]]{12}$'
valid_workspace_name() {
  [[ "$1" =~ [^[:space:]] && ! "$1" =~ [[:cntrl:]] ]] && return 0
  printf 'Invalid WORKSPACE_NAME. Enter a nonblank, plain-text Fabric workspace name without control characters.\n' >&2
  return 1
}
valid_kusto_name() {
  [[ "$2" =~ ^[A-Za-z0-9_.-]+$ ]] && return 0
  printf 'Invalid %s. Use only letters, digits, underscores, periods and hyphens.\n' "$1" >&2
  return 1
}
valid_workspace_name "$WORKSPACE_NAME" || exit 1
valid_kusto_name EVENTHOUSE_NAME "$EVENTHOUSE_NAME" || exit 1
if [[ -n "${KUSTO_DATABASE:-}" ]]; then valid_kusto_name KUSTO_DATABASE "$KUSTO_DATABASE" || exit 1; fi

ask() {
  local IFS=$' \t\r'
  if [[ "$1" == --literal ]]; then IFS=$'\r'; shift; fi
  printf '%s: ' "$1" >&2
  shift
  read -r "$@" REPLY || fail "Input ended. Deployment cancelled; no changes made."
}
require() {
  local key=$1 hint=${2:-}
  if [[ "$mode" == --interactive ]]; then
    while [[ -z "${!key:-}" || ( "$key" == *_ID && ! "${!key:-}" =~ $uuid_pattern ) ]]; do
      if [[ -n "${!key:-}" ]]; then printf '%s must be a UUID.\n' "$key" >&2; fi
      case "$key" in
        AIOPS_EMAIL|AIOPS_TEAMS)
          ask "$key (approved comma-separated addresses, hidden)" -s
          printf '\n' >&2 ;;
        *) ask "$key${hint:+ ($hint)}" ;;
      esac
      if [[ -z "$REPLY" ]]; then printf '%s is required.\n' "$key" >&2; fi
      export "$key=$REPLY"
    done
  fi
  [[ -n "${!key:-}" ]] || fail "Set $key before deployment."
  [[ "$key" != *_ID || "${!key}" =~ $uuid_pattern ]] || fail "$key must be a UUID."
}
principal_type() {
  local key=$1 hint=$2 value
  while true; do
    value="${!key}"
    if [[ "$mode" == --interactive ]]; then
      ask "$key ($hint) [$value]"
      value="${REPLY:-$value}"
    fi
    if [[ "$value" == User || "$value" == Group ||
          ( "$value" == ServicePrincipal && ( "$key" == GRAFANA_ADMIN_PRINCIPAL_TYPE || "$key" == AKS_ADMIN_PRINCIPAL_TYPE ) ) ]]; then
      printf -v "$key" '%s' "$value"
      return
    fi
    [[ "$mode" == --interactive ]] || fail "$key must be $hint."
    printf 'Enter %s.\n' "$hint" >&2
  done
}
prompt_default() {
  local key=$1 hint=${2:-} prompt
  prompt="$key${hint:+ ($hint)} [${!key}]"
  while true; do
    if [[ "$key" == WORKSPACE_NAME ]]; then
      ask --literal "$prompt" -e
      valid_workspace_name "${REPLY:-${!key}}" || continue
    else
      ask "$prompt"
    fi
    REPLY="${REPLY:-${!key}}"
    case "$key" in
      AZMON_AUTH_MODE)
        case "${REPLY,,}" in
          1|serviceprincipal|'service principal') REPLY=ServicePrincipal ;;
          2|workspaceidentity|'workspace identity'|'fabric workspace identity') REPLY=WorkspaceIdentity ;;
          *) printf 'Enter 1 for Service Principal or 2 for Fabric Workspace Identity.\n' >&2; continue ;;
        esac ;;
      EVENTHOUSE_NAME|KUSTO_DATABASE)
        valid_kusto_name "$key" "$REPLY" || continue ;;
      DEMO_RESOURCE_GROUP)
        if [[ "${REPLY,,}" == "${RESOURCE_GROUP,,}" ]]; then
          printf 'Monitoring and demo resource groups must be different.\n' >&2
          continue
        fi ;;
    esac
    printf -v "$key" '%s' "$REPLY"
    return
  done
}
prompt_switch() {
  local key=$1 label=${2:-$1} choices=y/N
  if [[ "${!key}" == true ]]; then choices=Y/n; fi
  while true; do
    ask "$label [$choices]"
    case "${REPLY,,}" in
      '') return ;;
      y|yes|true) printf -v "$key" '%s' true; return ;;
      n|no|false) printf -v "$key" '%s' false; return ;;
      *) printf 'Enter yes or no.\n' >&2 ;;
    esac
  done
}

tool() { command -v "$1" >/dev/null || fail "BLOCKED: Required command not found on PATH: $1"; }
setup_value() {
  local key field
  while IFS='=' read -r key field; do
    if [[ "$key" == "$1" ]]; then printf '%s\n' "${field%$'\r'}"; fi
  done
}
value() {
  "$PYTHON" -c 'import json,sys
v=json.load(open(sys.argv[1], encoding="utf-8"))[sys.argv[2]]
if not isinstance(v,str) or not v.strip(): sys.exit("Missing output: "+sys.argv[2])
print(v)' "$1" "$2"
}
output() {
  local result
  result="$(az deployment group show --resource-group "${3:-$RESOURCE_GROUP}" --name "$1" \
    --query "properties.outputs.$2.value" -o tsv)" || fail "Failed to read $2 from deployment $1."
  result="${result%$'\r'}"
  [[ -n "$result" && "$result" != null ]] || fail "Deployment $1 returned no $2."
  printf '%s\n' "$result"
}

flags=(DEPLOY_GRAFANA DEPLOY_FABRIC_DASHBOARDS RUN_DEMO UPDATE_SCHEMA
  ENABLE_AZMON_IDENTITY ENABLE_AZMON_CONNECTION ENABLE_AZMON_CATALOG ENABLE_AKS PROVISION_AKS START_AKS_IF_STOPPED
  ENABLE_AKS_CONTAINER_INSIGHTS ENABLE_RUM ENABLE_EVENT_HUBS ENABLE_APPS ENABLE_MONITORING ENABLE_SRE_AGENT
  ENABLE_DATA_AGENT ENABLE_OPS_AGENT ENABLE_SRE_GRANTS)
for flag in "${flags[@]}" DEPLOY_KEY_VAULT; do
  [[ "${!flag}" == true || "${!flag}" == false ]] || fail "$flag must be true or false."
done

choose_components() {
  local flag
  printf '\nComponents:\n' >&2
  for flag in "${flags[@]}"; do
    if [[ "$ENABLE_AKS" == false && ( "$flag" == PROVISION_AKS || "$flag" == START_AKS_IF_STOPPED || "$flag" == ENABLE_RUM ) ]]; then
      printf -v "$flag" '%s' false
      continue
    elif [[ "$flag" == START_AKS_IF_STOPPED ]]; then
      prompt_switch "$flag" "$flag (start a stopped cluster and resume compute charges)"
      continue
    elif [[ "$flag" == ENABLE_AKS_CONTAINER_INSIGHTS && "$PROVISION_AKS" == false ]]; then
      continue
    fi
    prompt_switch "$flag"
  done
}

if [[ "$mode" != --plan ]]; then
  if [[ "$mode" == --interactive ]]; then
    printf 'Interactive setup. Enter accepts [defaults]. No changes until you confirm. Do not enter secrets during configuration.\n' >&2
  fi
  require AZURE_TENANT_ID 'tenant UUID'
  require AZURE_SUBSCRIPTION_ID 'subscription UUID'
  require FABRIC_CAPACITY_ID 'existing Fabric capacity UUID, not an ARM resource ID'
  require AZURE_DEPLOYMENT_APP_ID 'application client UUID for workspace and demo resource group Contributor'
  require FABRIC_ADMIN_PRINCIPAL_ID 'Entra user or group object UUID for workspace Admin'
  if [[ -n "${WORKSPACE_ID:-}" ]]; then require WORKSPACE_ID; fi
  principal_type FABRIC_ADMIN_PRINCIPAL_TYPE 'User or Group'
  if [[ "$mode" == --interactive ]]; then
    for name in RESOURCE_GROUP DEMO_RESOURCE_GROUP LOCATION WORKSPACE_NAME EVENTHOUSE_NAME; do
      prompt_default "$name"
    done
  fi
  [[ "${RESOURCE_GROUP,,}" != "${DEMO_RESOURCE_GROUP,,}" ]] || fail "Monitoring and demo resource groups must be different."
fi
export KUSTO_DATABASE="${KUSTO_DATABASE:-$EVENTHOUSE_NAME}"
if [[ "$mode" == --interactive ]]; then
  prompt_default KUSTO_DATABASE
  choose_components
  if [[ "$ENABLE_APPS" == true ]]; then
    printf 'Optional RTI AIOps access. Enter individual Fabric sign-in emails, comma-separated. Blank keeps the current setting. Existing lists are never overwritten.\n' >&2
    for name in AIOPS_MIRROR_REFRESH_OPERATORS AIOPS_MIRROR_SHORTCUT_OPERATORS; do
      if [[ -z "${!name:-}" ]]; then
        label='refresh metadata: emails or authenticated for all signed-in app users'
        if [[ "$name" == AIOPS_MIRROR_SHORTCUT_OPERATORS ]]; then label='create billable accelerated shortcuts after confirmation'; fi
        ask "$name ($label, hidden)" -s
        printf '\n' >&2
        printf -v "$name" '%s' "$REPLY"
        unset REPLY
      fi
    done
  fi
fi
if [[ "$ENABLE_APPS" == true && ( "$ENABLE_SRE_GRANTS" == true || -n "${AIOPS_MIRROR_SHORTCUT_OPERATORS:-}" ) ]]; then
  [[ "$KUSTO_DATABASE" =~ ^[A-Za-z0-9] && ${#KUSTO_DATABASE} -le 128 ]] \
    || fail "KUSTO_DATABASE must start with a letter or digit and be at most 128 characters for RTI AIOps."
elif [[ "$ENABLE_AKS" == true ]]; then
  [[ "$KUSTO_DATABASE" =~ ^[A-Za-z0-9] && ${#KUSTO_DATABASE} -le 260 ]] \
    || fail "KUSTO_DATABASE must start with a letter or digit and be at most 260 characters for AKS."
fi
if [[ "$ENABLE_APPS" == true ]]; then
  rayfin_cli='@microsoft/rayfin-cli@2.1.0'
  export RAYFIN_ENCRYPTION_FALLBACK_ENABLED=false
fi
if [[ "$ENABLE_AKS" == false || "$PROVISION_AKS" == false ]]; then
  ENABLE_AKS_CONTAINER_INSIGHTS=false
else
  AKS_CLUSTER="${AKS_ENVIRONMENT:-demo}-aks-${AKS_PROJECT:-observability}"
fi
export AKS_CLUSTER AKS_ADMIN_PRINCIPAL_TYPE
azmon_enabled=false
if [[ "$ENABLE_AZMON_IDENTITY" == true || "$ENABLE_AZMON_CONNECTION" == true || "$ENABLE_AZMON_CATALOG" == true ]]; then
  azmon_enabled=true
  if [[ "$mode" == --interactive ]]; then
    prompt_default AZMON_AUTH_MODE 'Azure Monitor mirroring: 1 = Service Principal, 2 = Fabric Workspace Identity (same tenant, no secret)'
  fi
  [[ "$AZMON_AUTH_MODE" == ServicePrincipal || "$AZMON_AUTH_MODE" == WorkspaceIdentity ]] \
    || fail 'AZMON_AUTH_MODE must be ServicePrincipal or WorkspaceIdentity.'
fi
if [[ "$azmon_enabled" == true && "$AZMON_AUTH_MODE" == WorkspaceIdentity ]]; then
  [[ "$DEPLOY_KEY_VAULT" == false ]] || fail 'WorkspaceIdentity does not use SP secrets. Set DEPLOY_KEY_VAULT=false.'
elif [[ "$mode" == --interactive ]]; then
  prompt_switch DEPLOY_KEY_VAULT 'DEPLOY_KEY_VAULT (private endpoint and create-only SP secret)'
fi
flags+=(DEPLOY_KEY_VAULT)
export "${flags[@]}"

install_monitoring_kql=false
if [[ "$ENABLE_APPS" == true || "$ENABLE_MONITORING" == true || "$ENABLE_DATA_AGENT" == true || "$ENABLE_OPS_AGENT" == true || "$ENABLE_SRE_GRANTS" == true ]]; then
  install_monitoring_kql=true
fi

if [[ -z "${PYTHON:-}" ]]; then
  PYTHON=python3
  if command -v python3.15 >/dev/null; then PYTHON=python3.15; fi
fi

if [[ "$ENABLE_SRE_AGENT" == true && "$mode" != --check-permissions && -n "$AZURE_SUBSCRIPTION_ID" ]]; then
  tool "$PYTHON"
  sre_args=(--subscription-id "$AZURE_SUBSCRIPTION_ID" --tenant-id "$AZURE_TENANT_ID" \
    --resource-group "$RESOURCE_GROUP" --location "$LOCATION" --sre-agent "$SRE_AGENT_NAME")
  sre_plan="$("$PYTHON" scripts/provision-sre-agent.py "${sre_args[@]}" --stage plan --setup-values </dev/null)" \
    || fail "Cannot prepare the SRE Agent plan. No changes made."
  sre_digest="$(setup_value SRE_REVIEWED_SHA256 <<< "$sre_plan")"
  sre_region="$(setup_value SRE_APPROVED_REGION <<< "$sre_plan")"
  [[ "$sre_digest" =~ ^[0-9a-f]{64}$ && "$sre_region" == "${LOCATION,,}" ]] \
    || fail "The SRE Agent plan did not return a valid digest and matching region. No changes made."
  if [[ "$mode" == --apply ]]; then
    [[ "${SRE_REVIEWED_SHA256:-}" == "$sre_digest" ]] \
      || fail "Missing or mismatched SRE_REVIEWED_SHA256. Review bash setup.sh --plan before applying."
    [[ -n "${SRE_APPROVED_REGION:-}" && "${SRE_APPROVED_REGION,,}" == "$sre_region" ]] \
      || fail "Missing or mismatched SRE_APPROVED_REGION. Review bash setup.sh --plan before applying."
  fi
fi

show_plan() {
  local flag log_group="$RESOURCE_GROUP"
  printf 'Target: %s / %s / %s\n' "$AZURE_SUBSCRIPTION_ID" "$RESOURCE_GROUP" "$LOCATION"
  printf 'Demo job and AKS resource group: %s\n' "$DEMO_RESOURCE_GROUP"
  printf 'Demo access: grant Azure Contributor to %s on that group only if missing.\n' "${AZURE_DEPLOYMENT_APP_ID:-<AZURE_DEPLOYMENT_APP_ID>}"
  printf 'Fabric: create or reuse %s; verify Contributor for AZURE_DEPLOYMENT_APP_ID and Admin for FABRIC_ADMIN_PRINCIPAL_ID (%s) before integration checks.\n' "$WORKSPACE_NAME" "$FABRIC_ADMIN_PRINCIPAL_TYPE"
  printf 'Fabric capacity: %s; Eventhouse / database: %s / %s\n' "${FABRIC_CAPACITY_ID:-<FABRIC_CAPACITY_ID>}" "$EVENTHOUSE_NAME" "$KUSTO_DATABASE"
  printf 'Preflight installs missing Bicep and required Azure CLI extensions in the active CLI profile.\n'
  printf 'Core steps: local dependencies -> read-only permission check -> workspace access -> register providers -> create missing resource groups -> verify demo access -> Azure foundation -> Eventhouse and database -> verified ingestor grant -> collector -> separate demo job\n'
  for flag in "${flags[@]}"; do
    printf '%s=%s\n' "$flag" "${!flag}"
  done
  printf 'PROVISION_AKS is used only with ENABLE_AKS=true.\n'
  if [[ "$ENABLE_AKS" == true ]]; then
    printf 'AKS access: grant missing Azure Kubernetes Service RBAC Cluster Admin and Cluster User roles to the Azure CLI login and AZURE_DEPLOYMENT_APP_ID on %s / %s only.\n' \
      "$DEMO_RESOURCE_GROUP" "${AKS_CLUSTER:-<AKS_CLUSTER>}"
    if [[ "$START_AKS_IF_STOPPED" == true ]]; then
      printf 'AKS: start the selected cluster if stopped on apply. This resumes compute charges.\n'
    else
      printf 'AKS: a stopped cluster blocks preflight. Setup will not start it.\n'
    fi
    if [[ "$PROVISION_AKS" == true ]]; then
      printf 'AKS: retain the configured administrator grants and autoscale from 1 to 2 billable nodes.\n'
    else
      printf 'AKS: reuse the cluster without changing its node pools or collector federation.\n'
    fi
  fi
  if [[ "$ENABLE_EVENT_HUBS" == true ]]; then
    printf 'Event Hubs (broker only): verify the Fabric workspace identity for Data Receiver on the hub (%s).\n' \
      "${FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID:-automatic discovery}"
  fi
  if [[ "$ENABLE_APPS" == true ]]; then
    printf 'Apps: check cached %s and encrypted token storage before cloud access, without signing in.\n' "$rayfin_cli"
    printf 'Apps: prepare on-call tables; grant %s %s Database Viewer on %s and Table Ingestor on OnCallRoster only.\n' \
      "$ONCALL_PRINCIPAL_TYPE" "${ONCALL_PRINCIPAL_ID:-<ONCALL_PRINCIPAL_ID>}" "$KUSTO_DATABASE"
    printf 'Rayfin: publish rti-oncall and rti-aiops-app. On a duplicate AppBackend name, try the workspace-suffixed name once and retain it on reruns.\n'
    if [[ -n "${AIOPS_MIRROR_REFRESH_OPERATORS:-}" ]]; then
      if [[ "$AIOPS_MIRROR_REFRESH_OPERATORS" == authenticated ]]; then
        printf 'RTI AIOps: allow all authenticated app users to refresh metadata if the refresh setting is missing.\n'
      else
        printf 'RTI AIOps: seed AIOPS_MIRROR_REFRESH_OPERATORS only if missing. Allows in-app metadata refresh.\n'
      fi
    fi
    if [[ -n "${AIOPS_MIRROR_SHORTCUT_OPERATORS:-}" ]]; then
      printf 'RTI AIOps: seed AIOPS_MIRROR_SHORTCUT_OPERATORS and Eventhouse settings only if missing. Allows separately confirmed, billable shortcut creation. No permission grants.\n'
    fi
    printf 'Mirror lists are optional and independent. Omitted lists stay unchanged; missing lists disable the corresponding action.\n'
    if [[ "$ENABLE_SRE_GRANTS" == true ]]; then
      printf 'SRE ledger: fill missing SRE_TENANT_ID, SRE_LEDGER_CLIENT_ID, AIOPS_KQL_QUERY_URI and AIOPS_KQL_DATABASE in the deployed RTI AIOps app. If SRE_LEDGER_CLIENT_SECRET is missing, add a 365-day credential to Entra app %s and store it in Rayfin. Keep existing values.\n' \
        "${SRE_LEDGER_CLIENT_ID:-<SRE_LEDGER_CLIENT_ID>}"
      printf 'SRE Agent: interactive setup offers a dedicated caller, a missing 365-day credential and SRE_OPERATORS. Unattended setup requires SRE_OPERATORS to opt in and SRE_CALLER_CLIENT_ID to seed the caller.\n'
      printf 'Guided integration: test the hidden Eventhouse connector in the portal, approve missing instructions and six Kusto tools, test and attach them, then approve a first Review trigger or prompt repair.\n'
      printf 'Separate approvals: agent-scoped thread read/write for the dedicated caller, SRE_TRIGGER_URL and SRE_TRIGGER_REVIEW_VERIFIED. No trigger execution. Verify the signed-in app in Settings > Agent setup. Unverified integration exits 3.\n'
    fi
  fi
  if [[ "$azmon_enabled" == true || -n "${LOG_ANALYTICS_WORKSPACE:-}" ]]; then
    log_group="${LOG_ANALYTICS_RESOURCE_GROUP:-<resource group>}"
    printf 'Log Analytics: reuse %s / %s for platform diagnostics and optional RUM, or create the named workspace if missing.\n' \
      "$log_group" "${LOG_ANALYTICS_WORKSPACE:-<workspace>}"
  else
    printf 'Log Analytics: use the generated platform workspace in %s for diagnostics and optional RUM.\n' "$RESOURCE_GROUP"
  fi
  if [[ -n "$PLATFORM_DCR_NAME" ]]; then
    printf 'Platform DCR (preview): reuse %s / %s or create it in the workspace region. Disable overlapping diagnostic logs before switching.\n' \
      "$log_group" "$PLATFORM_DCR_NAME"
  else
    printf 'Platform logs: use the Container Apps diagnostic setting (no platform DCR).\n'
  fi
  if [[ "$ENABLE_AKS_CONTAINER_INSIGHTS" == true ]]; then
    printf 'AKS Container Insights: send eligible container stdout/stderr to ContainerLogV2 in the same Log Analytics workspace (billable). OpenTelemetry still goes directly to Eventhouse.\n'
  fi
  if [[ "$azmon_enabled" == true ]]; then
    printf 'Azure Monitor: AZMON_AUTH_MODE=%s.\n' "$AZMON_AUTH_MODE"
    if [[ "$AZMON_AUTH_MODE" == WorkspaceIdentity ]]; then
      printf 'Signed-in user manages Fabric; use the same-tenant workspace identity without a client secret.\n'
      if [[ "$ENABLE_AZMON_IDENTITY" == true ]]; then printf 'Provision the workspace identity if missing.\n'; fi
    elif [[ "$ENABLE_AZMON_CONNECTION" == true ]]; then
      printf 'Service Principal: verify or grant connection Owner for the Key Vault reader user.\n'
    fi
    if [[ "$ENABLE_AZMON_IDENTITY" == true ]]; then
      printf 'Grant the selected identity Reader for table discovery and the connection role (read, query/read and privileged roleAssignments/write) only on this Log Analytics workspace.\n'
    fi
    if [[ "$ENABLE_AZMON_CONNECTION" == true ]]; then
      printf 'Azure Monitor connection: %s. Existing connections must match the selected source and credential.\n' \
        "${AZMON_CONNECTION_ID:-reuse a unique visible match${AZMON_CONNECTION_NAME:+ or create $AZMON_CONNECTION_NAME}}"
      printf 'Verify or grant connection Owner for AZURE_DEPLOYMENT_APP_ID and FABRIC_ADMIN_PRINCIPAL_ID (%s).\n' \
        "$FABRIC_ADMIN_PRINCIPAL_TYPE"
    fi
  fi
  if [[ "$DEPLOY_KEY_VAULT" == true ]]; then
    printf 'Private Key Vault: %s / %s; create secret %s only if absent. Endpoint: %s / %s / %s. Private DNS: %s.\n' \
      "$RESOURCE_GROUP" "${AZURE_KEY_VAULT_NAME:-<vault>}" "${AZURE_KEY_VAULT_SECRET_NAME:-<secret name>}" \
      "${KEY_VAULT_VNET_RESOURCE_GROUP:-<network group>}" "${KEY_VAULT_VNET_NAME:-<VNet>}" \
      "${KEY_VAULT_SUBNET_NAME:-<subnet>}" "${KEY_VAULT_DNS_RESOURCE_GROUP:-create or reuse in $RESOURCE_GROUP}"
    if [[ "$ENABLE_AZMON_CONNECTION" == true && -z "${AZMON_CONNECTION_ID:-}" ]]; then
      printf 'Only a new SP connection grants the reader Key Vault Secrets User on this secret.\n'
    fi
  fi
  if [[ "$ENABLE_AZMON_CATALOG" == true ]]; then
    printf 'Source requirement: Fabric lists only Log Analytics tables with recent streaming data. The OTLP demo writes directly to Eventhouse.\n'
    printf 'Mirror all current and future tables. Create missing accelerated OneLake shortcuts in %s / %s / %s for ready tables.\n' "$WORKSPACE_NAME" "$EVENTHOUSE_NAME" "$KUSTO_DATABASE"
    printf 'Reuse matching shortcuts and verify acceleration and reads. Acceleration uses storage and compute. Warn and skip matching unaccelerated plain tables; never replace existing objects.\n'
    printf 'Retry a pending first sync or incomplete discovery after 30 seconds. Rescan all tables at the end and print sync instructions for any still pending.\n'
  fi
  if [[ "$install_monitoring_kql" == true ]]; then
    printf 'Shared monitoring KQL combines OpenTelemetry with any registered AppRequests, AppTraces and ContainerLogV2 tables, even when catalog sync is disabled.\n'
  fi
  if [[ "$ENABLE_DATA_AGENT" == true ]]; then
    printf 'Data Agent: verify the draft. If an accepted create loses its operation and no agent is visible, report it as pending and continue independent stages.\n'
  fi
  if [[ "$ENABLE_OPS_AGENT" == true ]]; then
    printf 'Operations Agent: deploy stopped using %s. Requires Node.js 24+ and a signed-in Fabric user.\n' \
      "${OPS_AGENT_PROFILE:-the current Azure CLI login}"
  fi
  if [[ "$ENABLE_APPS" == true ]]; then
    printf 'Install monitoring KQL before publishing RTI AIOps with combined Azure Monitor and OTel inputs.\n'
  fi
  if [[ "$ENABLE_SRE_AGENT" == true ]]; then
    if [[ -n "$AZURE_SUBSCRIPTION_ID" ]]; then
      printf '\nSRE Agent plan (review before approving):\n%s\n' "$sre_plan"
    else
      printf 'SRE Agent: set AZURE_SUBSCRIPTION_ID and rerun --plan to get the digest and region for review.\n'
    fi
    if [[ "$ENABLE_SRE_GRANTS" == true ]]; then
      printf 'SRE grants: use the verified agent identity client ID after provisioning for database Viewer.\n'
    fi
  fi
}
if [[ "$mode" == --plan ]]; then
  show_plan
  printf 'Offline plan only. Existing Fabric capacity required. Run with --apply to create billable resources.\n'
  exit 0
fi

# Reserve protected input for secret seeding, not intermediate deployment tools.
if [[ "$mode" == --apply && "$DEPLOY_KEY_VAULT" == true ]]; then exec {vault_input}<&0 </dev/null; fi

check_dependency() {
  local label=$1 remedy=$2
  shift 2
  if command -v "$1" >/dev/null && "$@" >/dev/null; then
    printf 'PASS: %s.\n' "$label"
  else
    printf 'BLOCKED: %s is missing or unusable. %s\n' "$label" "$remedy" >&2
    dependencies_ok=false
  fi
}
ensure_az_command() {
  local package=$1 label
  local -a probe install
  shift
  if [[ "$package" == bicep ]]; then
    label='Bicep CLI'
    probe=(az bicep version)
    install=(az bicep install)
  else
    label="az $*"
    probe=(az "$@" --help)
    install=(az extension add --name "$package" --yes)
  fi
  if ! "${probe[@]}" >/dev/null 2>&1; then
    printf '%s unavailable. Installing locally: %s\n' "$label" "${install[*]}"
    "${install[@]}" || fail "BLOCKED: '${install[*]}' failed. Check download access and Azure CLI profile permissions. No cloud resources changed."
    "${probe[@]}" >/dev/null || fail "BLOCKED: '${probe[*]}' still fails after '${install[*]}'. Check the Azure CLI version and profile. No cloud resources changed."
  fi
  printf 'PASS: %s.\n' "$label"
}
azure_kubelogin() {
  local help
  command -v kubelogin >/dev/null && help="$(kubelogin convert-kubeconfig --help)" &&
    [[ "$help" == *--login*azurecli* ]]
}
check_dependencies() {
  local dependencies_ok=true
  tool az
  tool "$PYTHON"
  "$PYTHON" -c 'import sys
if sys.version_info < (3,10): sys.exit(1)
print("Deployment Python:", sys.version.split()[0])' || fail "BLOCKED: Set PYTHON to a working Python 3.10+ interpreter."
  ensure_az_command bicep
  ensure_az_command containerapp containerapp show
  if [[ "$RUN_DEMO" == true ]]; then ensure_az_command containerapp containerapp job start; fi
  if [[ "$DEPLOY_GRAFANA" == true ]]; then ensure_az_command amg grafana data-source list; fi
  if [[ "$ENABLE_RUM" == true || "$ENABLE_AKS_CONTAINER_INSIGHTS" == true ]]; then
    check_dependency 'az resource show' 'Install a current Azure CLI for the selected monitoring lookups.' az resource show --help
  fi
  if [[ "$ENABLE_AKS" == true ]]; then
    tool mktemp
    check_dependency kubectl 'Install kubectl and add it to PATH.' kubectl version --client
    check_dependency 'Microsoft Azure kubelogin' 'Install Azure kubelogin with convert-kubeconfig --login azurecli support.' azure_kubelogin
    check_dependency helm 'Install Helm and add it to PATH.' helm version --short
  fi
  if [[ "$install_monitoring_kql" == true ]]; then
    check_dependency 'Node.js 24+' 'Install Node.js 24 or later.' node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 24 ? 0 : 1)'
  fi
  if [[ "$ENABLE_APPS" == true ]]; then
    check_dependency npm 'Install npm with Node.js.' npm --version
    check_dependency 'npx, Rayfin CLI and encrypted token storage' \
      "Use Node.js 24 and cache the CLI with 'npx $rayfin_cli --version'. Check keytar and the OS keychain (docs/deployment.md#rayfin-token-storage), or set ENABLE_APPS=false." \
      npx --offline --no-install --package="$rayfin_cli" -- node scripts/check-rayfin-storage.mjs
  fi
  [[ "$dependencies_ok" == true ]] || fail "Dependency check failed. Resolve blockers before deploying. No cloud resources changed."
}

if [[ "$DEPLOY_GRAFANA" == true ]]; then
  if [[ "$mode" != --check-permissions || -n "${GRAFANA_ADMIN_PRINCIPAL_ID:-}" ]]; then
    require GRAFANA_ADMIN_PRINCIPAL_ID 'Grafana administrator object UUID'
  fi
  principal_type GRAFANA_ADMIN_PRINCIPAL_TYPE 'User, Group or ServicePrincipal'
fi
if [[ "$ENABLE_AKS" == true ]]; then
  if [[ "$PROVISION_AKS" == true ]]; then
    if [[ "$mode" != --check-permissions || -n "${AKS_ADMIN_PRINCIPAL_ID:-}" ]]; then
      require AKS_ADMIN_PRINCIPAL_ID 'AKS administrator object UUID'
    fi
    principal_type AKS_ADMIN_PRINCIPAL_TYPE 'User, Group or ServicePrincipal'
  else
    require AKS_CLUSTER
    if [[ "$mode" != --check-permissions ]]; then
      require AKS_HELM_VALUES
      [[ -f "$AKS_HELM_VALUES" ]] || fail "AKS_HELM_VALUES must be an existing reviewed Helm values file."
    fi
  fi
fi
[[ "$ENABLE_RUM" == false || "$ENABLE_AKS" == true ]] || fail "ENABLE_RUM requires ENABLE_AKS and its workload identity."
if [[ "$ENABLE_EVENT_HUBS" == true && -n "${FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID:-}" ]]; then
  [[ "$FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID" =~ $uuid_pattern ]] \
    || fail "FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID must be an object UUID. Unset it for automatic discovery."
fi
if [[ "$azmon_enabled" == true || -n "${LOG_ANALYTICS_WORKSPACE:-}" ]]; then
  for name in LOG_ANALYTICS_RESOURCE_GROUP LOG_ANALYTICS_WORKSPACE; do require "$name"; done
fi
if [[ "$AZMON_AUTH_MODE" == ServicePrincipal && ( "$ENABLE_AZMON_CONNECTION" == true || "$ENABLE_AZMON_CATALOG" == true ) ]]; then
  require FABRIC_SP_PROFILE 'Azure CLI directory signed in as the deployment service principal'
fi
if [[ "$ENABLE_AZMON_CONNECTION" == true ]]; then
  if [[ "$AZMON_AUTH_MODE" == ServicePrincipal ]]; then
    require KEY_VAULT_READER_PROFILE 'Azure CLI directory signed in as the user to grant connection Owner'
  fi
  if [[ "$mode" == --interactive && -z "${AZMON_CONNECTION_ID:-}" ]]; then
    ask "AZMON_CONNECTION_ID (existing UUID, or Enter to search for a $AZMON_AUTH_MODE connection)"
    export AZMON_CONNECTION_ID="$REPLY"
    if [[ -z "$AZMON_CONNECTION_ID" && -z "${AZMON_CONNECTION_NAME:-}" ]]; then
      ask "AZMON_CONNECTION_NAME (name to create if missing, or Enter to reuse only)"
      export AZMON_CONNECTION_NAME="$REPLY"
    fi
  fi
  if [[ -n "${AZMON_CONNECTION_ID:-}" ]]; then require AZMON_CONNECTION_ID; fi
fi
if [[ "$DEPLOY_KEY_VAULT" == true ]]; then
  require AZURE_KEY_VAULT_NAME
  require AZURE_KEY_VAULT_SECRET_NAME 'secret name only, never the value'
  require KEY_VAULT_VNET_RESOURCE_GROUP 'resource group of the existing VNet'
  require KEY_VAULT_VNET_NAME 'existing virtual network'
  require KEY_VAULT_SUBNET_NAME 'existing non-delegated private endpoint subnet'
  if [[ "$mode" == --interactive && -z "${KEY_VAULT_DNS_RESOURCE_GROUP:-}" ]]; then
    ask "KEY_VAULT_DNS_RESOURCE_GROUP (existing linked privatelink.vaultcore.azure.net zone, or Enter to create/link in $RESOURCE_GROUP)"
    export KEY_VAULT_DNS_RESOURCE_GROUP="$REPLY"
  fi
fi
if [[ "$ENABLE_AZMON_CATALOG" == true ]]; then
  if [[ "$mode" != --check-permissions ]]; then require AZMON_CATALOG_NAME; fi
  if [[ "$ENABLE_AZMON_CONNECTION" == false ]]; then
    require AZMON_CONNECTION_ID
    require LOG_ANALYTICS_WORKSPACE_ID
  fi
fi
if [[ "$ENABLE_APPS" == true && "$mode" != --check-permissions ]]; then
  principal_type ONCALL_PRINCIPAL_TYPE 'Group or User'
  require ONCALL_PRINCIPAL_ID 'Entra security group or user object UUID for database read and OnCallRoster ingestion'
  [[ "$OUTPUT_DIR" == "$ROOT/output" ]] || fail "ENABLE_APPS requires the default OUTPUT_DIR (configure-mock-live.py reads output/fabric.local.json)."
fi
if [[ "$ENABLE_OPS_AGENT" == true && "$mode" == --interactive && -z "${OPS_AGENT_PROFILE:-}" ]]; then
  ask 'OPS_AGENT_PROFILE (Azure CLI user directory for Operations Agent only; required for a service principal deployment, Enter for the current user)'
  export OPS_AGENT_PROFILE="$REPLY"
fi
if [[ "$ENABLE_SRE_GRANTS" == true && "$mode" != --check-permissions ]]; then
  require SRE_LEDGER_CLIENT_ID 'Application (client) ID of the dedicated Entra ledger writer app'
  if [[ "$ENABLE_SRE_AGENT" == false ]]; then
    require SRE_AGENT_IDENTITY_CLIENT_ID 'Client ID of the existing SRE Agent managed identity'
  fi
  for identity_setting in AZURE_DEPLOYMENT_APP_ID SRE_CALLER_CLIENT_ID SRE_AGENT_IDENTITY_CLIENT_ID; do
    identity_id="${!identity_setting:-}"
    [[ -z "$identity_id" || "$identity_id" =~ $uuid_pattern ]] || fail "$identity_setting must be a UUID."
    [[ "${SRE_LEDGER_CLIENT_ID,,}" != "${identity_id,,}" ]] \
      || fail "SRE_LEDGER_CLIENT_ID must be a dedicated ledger app, not $identity_setting."
  done
  if [[ -n "${SRE_CALLER_CLIENT_ID:-}" && ( "${SRE_CALLER_CLIENT_ID,,}" == "${AZURE_DEPLOYMENT_APP_ID,,}" ||
        ( -n "${SRE_AGENT_IDENTITY_CLIENT_ID:-}" && "${SRE_CALLER_CLIENT_ID,,}" == "${SRE_AGENT_IDENTITY_CLIENT_ID,,}" ) ) ]]; then
    fail "SRE_CALLER_CLIENT_ID must not be the deployment app or SRE Agent identity."
  fi
fi
if [[ "$ENABLE_MONITORING" == true && "$mode" != --check-permissions ]]; then
  require AIOPS_EMAIL
  require AIOPS_TEAMS
fi

rayfin_settings() (
  if [[ "$seed_mirror_operators" == true ]]; then
    export AIOPS_MIRROR_REFRESH_OPERATORS AIOPS_MIRROR_SHORTCUT_OPERATORS
    set -- --mirror-operators "$@"
  fi
  "$PYTHON" scripts/setup-sre-ledger.py "$@" </dev/null
)
seed_mirror_operators=false
if [[ "$ENABLE_APPS" == true && ( -n "${AIOPS_MIRROR_REFRESH_OPERATORS:-}" || -n "${AIOPS_MIRROR_SHORTCUT_OPERATORS:-}" ) ]]; then
  seed_mirror_operators=true
  rayfin_settings || fail "Invalid RTI AIOps mirror operator settings. No cloud resources changed."
fi

confirm() {
  ask "$1 [y/N]"
  case "${REPLY,,}" in
    y|yes) ;;
    *) printf 'Deployment cancelled; no changes made.\n' >&2; exit 0 ;;
  esac
}
if [[ "$mode" == --interactive ]]; then
  printf '\nDeployment summary\nTenant: %s\n' "$AZURE_TENANT_ID"
  if [[ -n "${WORKSPACE_ID:-}" ]]; then printf 'Pinned workspace: %s\n' "$WORKSPACE_ID"; fi
  printf 'Workspace Contributor app: %s; Admin (%s): %s\n' "$AZURE_DEPLOYMENT_APP_ID" "$FABRIC_ADMIN_PRINCIPAL_TYPE" "$FABRIC_ADMIN_PRINCIPAL_ID"
  show_plan
  if [[ "$ENABLE_SRE_AGENT" == true ]]; then
    confirm "Approve this SRE Agent plan for $sre_region, including the new agent creator role, data residency, model processing and separate charges?"
    SRE_REVIEWED_SHA256="$sre_digest"
    SRE_APPROVED_REGION="$sre_region"
  fi
  if [[ "$ENABLE_AZMON_IDENTITY" == true && "$AZMON_AUTH_MODE" == WorkspaceIdentity ]]; then
    confirm "Provision a workspace identity for $WORKSPACE_NAME if missing?"
    confirm "Grant that identity Reader for table discovery and the connection role (including roleAssignments/write) on $LOG_ANALYTICS_WORKSPACE if missing?"
  fi
  confirm 'Apply this deployment? Resources may incur charges'
fi

# Allow only explicit installs for selected stages, without consuming protected input.
AZURE_EXTENSION_USE_DYNAMIC_INSTALL=no AZURE_AUTO_UPGRADE_ENABLE=no AZURE_BICEP_CHECK_VERSION=false \
  check_dependencies </dev/null

providers=(Microsoft.ManagedIdentity Microsoft.Dashboard Microsoft.App \
  Microsoft.OperationalInsights Microsoft.Insights Microsoft.Fabric)
if [[ "$ENABLE_AKS" == true ]]; then providers+=(Microsoft.ContainerService); fi
if [[ "$ENABLE_EVENT_HUBS" == true || "$ENABLE_RUM" == true ]]; then providers+=(Microsoft.EventHub); fi
if [[ "$DEPLOY_KEY_VAULT" == true ]]; then providers+=(Microsoft.KeyVault Microsoft.Network); fi
permission_report="$("$PYTHON" scripts/check-deployment-permissions.py "${providers[@]}" </dev/null)" || {
  permission_status=$?
  if (( permission_status == 130 )); then exit 130; fi
  printf '%s\n' "$permission_report" >&2
  fail "Permission check failed. Resolve the reported errors and rerun 'bash setup.sh --check-permissions'."
}
printf '%s\n' "$permission_report"
log_parameters=()
if [[ -n "${LOG_ANALYTICS_WORKSPACE:-}" ]]; then
  reuse_logs="$(setup_value LOG_ANALYTICS_WORKSPACE_EXISTS <<< "$permission_report")"
  [[ "$reuse_logs" == true || "$reuse_logs" == false ]] \
    || fail "Could not verify the selected Log Analytics workspace. No cloud resources changed."
  log_parameters=("logAnalyticsResourceGroup=$LOG_ANALYTICS_RESOURCE_GROUP" \
    "logAnalyticsWorkspaceName=$LOG_ANALYTICS_WORKSPACE" "reuseLogAnalyticsWorkspace=$reuse_logs")
fi
if [[ -n "$PLATFORM_DCR_NAME" ]]; then
  reuse_dcr="$(setup_value PLATFORM_DCR_EXISTS <<< "$permission_report")"
  [[ "$reuse_dcr" == true || "$reuse_dcr" == false ]] \
    || fail "Could not verify the selected platform DCR. No cloud resources changed."
  log_parameters+=("platformDcrName=$PLATFORM_DCR_NAME" "reusePlatformDcr=$reuse_dcr")
fi
if [[ "$mode" == --check-permissions ]]; then exit 0; fi

if [[ "$ENABLE_AZMON_CONNECTION" == true && -z "${AZMON_CONNECTION_ID:-}" ]]; then
  connection_lookup="$(setup_value AZMON_CONNECTION_LOOKUP <<< "$permission_report")"
  if [[ "$reuse_logs" == true && "$connection_lookup" =~ $uuid_pattern ]]; then
    export AZMON_CONNECTION_ID="$connection_lookup"
    printf 'Reusing verified Azure Monitor connection %s.\n' "$AZMON_CONNECTION_ID"
  elif [[ ( "$reuse_logs" == true && "$connection_lookup" == none ) ||
          ( "$reuse_logs" == false && "$connection_lookup" == deferred ) ]]; then
    [[ "${AZMON_CONNECTION_NAME:-}" =~ [^[:space:]] ]] \
      || fail "No matching connection confirmed. Set AZMON_CONNECTION_ID to reuse one or AZMON_CONNECTION_NAME to allow creation."
    if [[ "$AZMON_AUTH_MODE" == ServicePrincipal && "$DEPLOY_KEY_VAULT" == false ]]; then
      require AZURE_KEY_VAULT_NAME
      require AZURE_KEY_VAULT_SECRET_NAME 'secret name only, never the value'
    fi
  else
    fail "Inconclusive Azure Monitor connection lookup. No cloud resources changed."
  fi
fi

# Reuse the selected CLI profile; never initiate or replace a shared login.
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
tenant="$(az account show --query tenantId -o tsv)"
[[ "${tenant,,}" == "${AZURE_TENANT_ID,,}" ]] || fail "Azure CLI tenant mismatch. Sign in to the configured tenant first."

workspace_args=(--capacity-id "$FABRIC_CAPACITY_ID" --workspace-name "$WORKSPACE_NAME" --eventhouse-name "$EVENTHOUSE_NAME")
if [[ "$ENABLE_EVENT_HUBS" == true && -n "${FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID:-}" ]]; then
  workspace_args+=(--workspace-identity-principal-id "$FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID")
fi
workspace_id_args=()
if [[ -n "${WORKSPACE_ID:-}" ]]; then workspace_id_args+=(--workspace-id "$WORKSPACE_ID"); fi
FABRIC_WORKSPACE_ID="$("$PYTHON" scripts/bootstrap-fabric.py --workspace-only "${workspace_args[@]}" \
  "${workspace_id_args[@]}" --database-name "$KUSTO_DATABASE" --deployment-app-id "$AZURE_DEPLOYMENT_APP_ID" \
  --admin-principal-id "$FABRIC_ADMIN_PRINCIPAL_ID" --admin-principal-type "$FABRIC_ADMIN_PRINCIPAL_TYPE")" \
  || fail "Fabric workspace setup failed. Verify the deployment service principal, capacity and workspace Admin permissions."
FABRIC_WORKSPACE_ID="${FABRIC_WORKSPACE_ID%$'\r'}"
[[ "$FABRIC_WORKSPACE_ID" =~ $uuid_pattern ]] || fail "Fabric workspace setup returned an invalid workspace ID."
printf 'Verified Fabric workspace access for %s.\n' "$WORKSPACE_NAME"
workspace_args+=(--workspace-id "$FABRIC_WORKSPACE_ID")
for provider in "${providers[@]}"; do
  state="$(az provider show --namespace "$provider" --query registrationState -o tsv)"
  if [[ "$state" == Registered ]]; then
    printf '%s is already registered.\n' "$provider"
    continue
  fi
  printf 'Registering %s...\n' "$provider"
  az provider register --namespace "$provider" --wait --output none
  state="$(az provider show --namespace "$provider" --query registrationState -o tsv)"
  [[ "$state" == Registered ]] || fail "$provider registration is $state, not Registered."
done

mkdir -p "$OUTPUT_DIR"
OUTPUT_DIR="$(cd "$OUTPUT_DIR" && pwd)"
for group in "$RESOURCE_GROUP" "$DEMO_RESOURCE_GROUP"; do
  group_exists="$(az group exists --name "$group" --subscription "$AZURE_SUBSCRIPTION_ID" -o tsv)" \
    || fail "Failed to check whether resource group $group exists."
  case "${group_exists,,}" in
    true) printf 'Reusing resource group %s.\n' "$group" ;;
    false)
      printf 'Creating resource group %s in %s...\n' "$group" "$LOCATION"
      az group create --name "$group" --subscription "$AZURE_SUBSCRIPTION_ID" --location "$LOCATION" --output none ;;
    *) fail "Unexpected response checking resource group $group. Expected true or false." ;;
  esac
done
"$PYTHON" scripts/setup-demo-access.py --apply </dev/null

if [[ "$DEPLOY_KEY_VAULT" == true ]]; then
  if [[ "$mode" == --interactive ]]; then
    "$PYTHON" scripts/setup-key-vault.py --apply --interactive
  else
    "$PYTHON" scripts/setup-key-vault.py --apply <&"$vault_input"
    exec {vault_input}<&-
  fi
fi

parameters=("location=$LOCATION" "deployFabricCapacity=false" "deployManagedGrafana=$DEPLOY_GRAFANA" "deployDemoJob=false")
if [[ "$DEPLOY_GRAFANA" == true ]]; then
  parameters+=("grafanaAdminPrincipalId=$GRAFANA_ADMIN_PRINCIPAL_ID" "grafanaAdminPrincipalType=$GRAFANA_ADMIN_PRINCIPAL_TYPE")
fi
az deployment group create --name "$FOUNDATION_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --template-file infra/main.bicep --parameters "${parameters[@]}" deployCollector=false --output none
COLLECTOR_CLIENT_ID="$(output "$FOUNDATION_DEPLOYMENT" collectorIdentityClientId)"
COLLECTOR_TENANT_ID="$(output "$FOUNDATION_DEPLOYMENT" tenantId)"
COLLECTOR_PRINCIPAL_ID="$(output "$FOUNDATION_DEPLOYMENT" collectorIdentityPrincipalId)"
COLLECTOR_IDENTITY_ID="$(output "$FOUNDATION_DEPLOYMENT" collectorIdentityResourceId)"
export COLLECTOR_CLIENT_ID COLLECTOR_TENANT_ID COLLECTOR_PRINCIPAL_ID COLLECTOR_IDENTITY_ID

bootstrap_args=("${workspace_args[@]}" --database-name "$KUSTO_DATABASE")
if [[ "$UPDATE_SCHEMA" == true ]]; then bootstrap_args+=(--update-schema); fi
if [[ "$DEPLOY_GRAFANA" == true ]]; then
  GRAFANA_PRINCIPAL_ID="$(output "$FOUNDATION_DEPLOYMENT" grafanaPrincipalId)"
  export GRAFANA_PRINCIPAL_ID
  GRAFANA_NAME="$(output "$FOUNDATION_DEPLOYMENT" grafanaResourceName)"
  bootstrap_args+=(--grafana-principal-id "$GRAFANA_PRINCIPAL_ID")
fi
"$PYTHON" scripts/bootstrap-fabric.py "${bootstrap_args[@]}" > "$OUTPUT_DIR/fabric.pending.local.json"
confirmed_workspace_id="$(value "$OUTPUT_DIR/fabric.pending.local.json" workspaceId)"
[[ "${confirmed_workspace_id,,}" == "${FABRIC_WORKSPACE_ID,,}" ]] || fail "Fabric bootstrap returned a different workspace."
mv -- "$OUTPUT_DIR/fabric.pending.local.json" "$OUTPUT_DIR/fabric.local.json"
KUSTO_CLUSTER_URI="$(value "$OUTPUT_DIR/fabric.local.json" queryServiceUri)"
KUSTO_DATABASE="$(value "$OUTPUT_DIR/fabric.local.json" databaseName)"
export KUSTO_CLUSTER_URI KUSTO_DATABASE FABRIC_WORKSPACE_ID
"$PYTHON" scripts/grant-collector-ingestion.py --target "$OUTPUT_DIR/fabric.local.json" \
  --client-id "$COLLECTOR_CLIENT_ID" --tenant-id "$COLLECTOR_TENANT_ID" --apply
kql_target=(--workspace "$WORKSPACE_NAME" --workspace-id "$FABRIC_WORKSPACE_ID" --eventhouse "$EVENTHOUSE_NAME" \
  --database "$KUSTO_DATABASE")
monitoring_args=("${kql_target[@]}" --app "$MONITORING_APP_NAME")
if [[ "$ENABLE_APPS" == true ]]; then
  printf 'Preparing on-call tables and verifying roster access...\n'
  "$PYTHON" scripts/deploy-aiops-monitoring.py "${monitoring_args[@]}" --setup-oncall "$ONCALL_PRINCIPAL_ID" \
    --oncall-principal-type "$ONCALL_PRINCIPAL_TYPE" --tenant-id "$AZURE_TENANT_ID" --apply \
    || fail "On-call access setup failed before collector runtime deployment. Review the error and existing grants before retrying."
fi

az deployment group create --name "$RUNTIME_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --template-file infra/main.bicep --parameters "${parameters[@]}" deployCollector=true "${log_parameters[@]}" \
  "kustoClusterUri=$KUSTO_CLUSTER_URI" "kustoDatabase=$KUSTO_DATABASE" --output none
COLLECTOR_APP_NAME="$(output "$RUNTIME_DEPLOYMENT" collectorAppName)"
state="$(az containerapp show --name "$COLLECTOR_APP_NAME" --resource-group "$RESOURCE_GROUP" \
  --query properties.provisioningState -o tsv)"
[[ "$state" == Succeeded ]] || fail "Collector provisioning state is $state."
COLLECTOR_ENVIRONMENT_ID="$(output "$RUNTIME_DEPLOYMENT" collectorEnvironmentId)"
COLLECTOR_ENDPOINT="$(output "$RUNTIME_DEPLOYMENT" collectorInternalEndpoint)"
az deployment group create --name "$DEMO_DEPLOYMENT" --resource-group "$DEMO_RESOURCE_GROUP" \
  --template-file infra/modules/demo-job.bicep --parameters "location=$LOCATION" \
  "environmentId=$COLLECTOR_ENVIRONMENT_ID" "collectorEndpoint=$COLLECTOR_ENDPOINT" --output none
DEMO_JOB_NAME="$(output "$DEMO_DEPLOYMENT" demoJobName "$DEMO_RESOURCE_GROUP")"

if [[ "$DEPLOY_GRAFANA" == true ]]; then
  "$PYTHON" - "$OUTPUT_DIR" <<'PY'
import json, os, sys
from pathlib import Path
folder = Path(sys.argv[1])
database = os.environ["KUSTO_DATABASE"]
source = json.loads(Path("grafana/datasource.json").read_text())
source["jsonData"]["clusterUrl"] = os.environ["KUSTO_CLUSTER_URI"]
source["jsonData"]["defaultDatabase"] = database
(folder / "datasource.local.json").write_text(json.dumps(source))
for name in ("metrics", "logs", "traces"):
    text = Path(f"grafana/{name}.json").read_text().replace("${DS_FABRIC}", source["uid"])
    dashboard = json.loads(text)
    dashboard.pop("__inputs", None)
    selectors = [v for v in dashboard["templating"]["list"] if v["name"] == "database"]
    if len(selectors) != 1:
        sys.exit(f"Expected one database selector in grafana/{name}.json")
    selectors[0]["query"] = database
    selectors[0]["current"].update(text=database, value=database)
    (folder / f"grafana-{name}.local.json").write_text(json.dumps(dashboard))
PY
  existing="$(az grafana data-source list --name "$GRAFANA_NAME" --resource-group "$RESOURCE_GROUP" \
    --query "[?uid=='fabric-eventhouse'].uid" -o tsv)"
  if [[ -n "$existing" ]]; then
    az grafana data-source update --name "$GRAFANA_NAME" --resource-group "$RESOURCE_GROUP" \
      --data-source fabric-eventhouse --definition "$OUTPUT_DIR/datasource.local.json" --output none
  else
    az grafana data-source create --name "$GRAFANA_NAME" --resource-group "$RESOURCE_GROUP" \
      --definition "$OUTPUT_DIR/datasource.local.json" --output none
  fi
  for subject in metrics logs traces; do
    az grafana dashboard import --name "$GRAFANA_NAME" --resource-group "$RESOURCE_GROUP" \
      --definition "$OUTPUT_DIR/grafana-$subject.local.json" --overwrite true --output none
  done
fi
if [[ "$DEPLOY_FABRIC_DASHBOARDS" == true ]]; then
  "$PYTHON" scripts/deploy-fabric-dashboard.py --workspace-id "$FABRIC_WORKSPACE_ID" \
    --database-name "$KUSTO_DATABASE" > "$OUTPUT_DIR/dashboards.local.json"
fi

azmon_args=(--auth-mode "$AZMON_AUTH_MODE")
if [[ "$AZMON_AUTH_MODE" == ServicePrincipal ]]; then azmon_args+=(--app-id "$AZURE_DEPLOYMENT_APP_ID"); fi
if [[ "$ENABLE_AZMON_IDENTITY" == true ]]; then
  "$PYTHON" scripts/setup-azmon-deployment-identity.py --subscription "$AZURE_SUBSCRIPTION_ID" \
    --resource-group "$LOG_ANALYTICS_RESOURCE_GROUP" --log-analytics-workspace "$LOG_ANALYTICS_WORKSPACE" \
    --fabric-workspace-id "$FABRIC_WORKSPACE_ID" "${azmon_args[@]}" --apply
fi
if [[ "$ENABLE_AZMON_CONNECTION" == true ]]; then
  connection_output="$OUTPUT_DIR/azmon-connection.pending.local.json"
  connection_args=(--auth-mode "$AZMON_AUTH_MODE" --grant-setup-owners --json)
  if [[ "$DEPLOY_KEY_VAULT" == true ]]; then connection_args+=(--grant-private-secret); fi
  "$PYTHON" scripts/create-azmon-connection.py "${connection_args[@]}" > "$connection_output"
  AZMON_CONNECTION_ID="$(value "$connection_output" connectionId)"
  LOG_ANALYTICS_WORKSPACE_ID="$(value "$connection_output" sourceWorkspaceId)"
  mv -- "$connection_output" "$OUTPUT_DIR/azmon-connection.local.json"
  export AZMON_CONNECTION_ID LOG_ANALYTICS_WORKSPACE_ID
fi
sync_monitoring_sources() {
  local attempt=$1 status=0
  catalog_pending=''
  if [[ "$ENABLE_AZMON_CATALOG" == true ]]; then
    "${catalog_command[@]}" --apply --setup-attempt "$attempt" || status=$?
    case "$status" in
      0) ;;
      3)
        catalog_pending=empty
        # Verify OpenTelemetry before publishing, even with an empty catalog.
        if [[ "$attempt" == final ]]; then return 0; fi
        ;;
      4) catalog_pending=partial ;;
      *) fail "Azure Monitor catalog sync failed (exit $status). Review the error and deployed resources before retrying." ;;
    esac
  fi
  [[ "$install_monitoring_kql" == true ]] || return 0
  printf 'Checking OpenTelemetry and optional monitoring inputs. These checks do not limit the mirror.\n'
  "$PYTHON" scripts/deploy-aiops-monitoring.py "${monitoring_args[@]}" --preflight monitoring \
    || fail "Cannot verify OpenTelemetry or registered Azure Monitor tables in the selected database. See docs/aiops-monitoring.md."
}
if [[ "$ENABLE_AZMON_CATALOG" == true ]]; then
  catalog_command=("$PYTHON" scripts/create-azmon-mirrored-catalog.py --aiops --all-tables
    --workspace-id "$FABRIC_WORKSPACE_ID" --workspace-name "$WORKSPACE_NAME"
    --capacity-id "$FABRIC_CAPACITY_ID" "${azmon_args[@]}" --tenant-id "$AZURE_TENANT_ID"
    --connection-id "$AZMON_CONNECTION_ID" --source-workspace-id "$LOG_ANALYTICS_WORKSPACE_ID"
    --name "$AZMON_CATALOG_NAME" --eventhouse-target "$OUTPUT_DIR/fabric.local.json")
fi
sync_monitoring_sources initial
if [[ -n "$catalog_pending" ]]; then
  printf 'Initial Azure Monitor sync incomplete. Continuing with OpenTelemetry and any registered tables. Setup rescans only after the remaining stages finish.\n' >&2
fi

if [[ "$ENABLE_AKS_CONTAINER_INSIGHTS" == true || "$ENABLE_RUM" == true ]]; then
  law="$(output "$RUNTIME_DEPLOYMENT" platformLogAnalyticsWorkspaceId)"
  if [[ -n "${LOG_ANALYTICS_WORKSPACE:-}" ]]; then
    expected_law="/subscriptions/$AZURE_SUBSCRIPTION_ID/resourceGroups/$LOG_ANALYTICS_RESOURCE_GROUP/providers/Microsoft.OperationalInsights/workspaces/$LOG_ANALYTICS_WORKSPACE"
    [[ "${law,,}" == "${expected_law,,}" ]] || fail "Runtime workspace does not match LOG_ANALYTICS_RESOURCE_GROUP and LOG_ANALYTICS_WORKSPACE."
  fi
fi
wait_for_aks_access() {
  local delay result status retry_reason timeouts=0
  printf 'Checking Kubernetes namespace creation access on %s...\n' "$AKS_CLUSTER"
  for delay in 0 5 10 15 30 60 60 60 60; do
    if (( delay )); then
      printf '%s on %s; checking again in %ss...\n' "$retry_reason" "$AKS_CLUSTER" "$delay"
      sleep "$delay"
    fi
    status=0
    result="$(kubectl auth can-i create namespaces --all-namespaces --request-timeout=60s 2>&1)" || status=$?
    # Discovery can log a timeout before kubectl returns a definitive yes or no.
    result="${result%$'\r'}"
    case "$status:${result##*$'\n'}" in
      0:yes)
        if [[ "$result" == *$'\n'* ]]; then printf '%s\n' "${result%$'\n'*}" >&2; fi
        printf 'Kubernetes allows namespace creation on %s.\n' "$AKS_CLUSTER"
        return 0 ;;
      1:no|1:'no - '*)
        timeouts=0
        retry_reason='Waiting for AKS RBAC' ;;
      *'context deadline exceeded'*|*'Client.Timeout exceeded'*|*'i/o timeout'*|*'TLS handshake timeout'*|*'timeout awaiting response headers'*)
        retry_reason='AKS API request timed out'
        (( ++timeouts < 3 )) || break ;;
      *)
        printf '%s\n' "$result" >&2
        fail "Cannot check Kubernetes access on $AKS_CLUSTER. Verify kubelogin, the Azure CLI login, AZURE_TENANT_ID and API server connectivity." ;;
    esac
  done
  printf '%s\n' "$result" >&2
  if (( timeouts )); then
    fail "AKS API requests timed out on $AKS_CLUSTER. Check DNS, HTTPS (443), VPN/proxy routing and API server authorized IP ranges from this machine."
  fi
  fail "Kubernetes still denies namespace creation on $AKS_CLUSTER. Verify the setup login's AKS RBAC Cluster Admin assignment before retrying."
}
deploy_aks_and_rum() {
  if [[ "$PROVISION_AKS" == true || "$START_AKS_IF_STOPPED" == true ]]; then
    "$PYTHON" scripts/setup-demo-access.py --apply --prepare-aks </dev/null
  fi
  if [[ "$PROVISION_AKS" == true ]]; then
    local deployed_cluster
    mkdir -p "$OUTPUT_DIR/aks"
    aks_parameters=("location=$LOCATION" \
      "clusterName=$AKS_CLUSTER" \
      "collectorIdentityId=$COLLECTOR_IDENTITY_ID" "adminPrincipalId=$AKS_ADMIN_PRINCIPAL_ID" \
      "adminPrincipalType=$AKS_ADMIN_PRINCIPAL_TYPE" \
      "authorizedIpRanges=${AKS_AUTHORIZED_IP_RANGES:-[]}")
    if [[ "$ENABLE_AKS_CONTAINER_INSIGHTS" == true ]]; then
      law_location="$(az resource show --ids "$law" --api-version 2023-09-01 --query location -o tsv)" \
        || fail "Failed to read the Log Analytics workspace location for AKS Container Insights."
      law_location="${law_location%$'\r'}"
      [[ -n "$law_location" && "$law_location" != null ]] || fail "Missing Log Analytics workspace location for AKS Container Insights."
      aks_parameters+=("logAnalyticsWorkspaceId=$law" "logAnalyticsWorkspaceLocation=$law_location")
    fi
    az deployment group what-if --resource-group "$DEMO_RESOURCE_GROUP" \
      --template-file infra/optional/aks-demo.bicep --parameters "${aks_parameters[@]}" \
      --result-format FullResourcePayloads --no-pretty-print --output json > "$OUTPUT_DIR/aks/plan.local.json"
    "$PYTHON" -c 'import json,sys
p=json.load(open(sys.argv[1]))
if p.get("status") != "Succeeded" or not isinstance(p.get("changes"),list): sys.exit("AKS what-if did not return a successful changes list")
if any(r["changeType"] == "Delete" for r in p["changes"]): sys.exit("AKS what-if contains deletion; review and deploy separately")' "$OUTPUT_DIR/aks/plan.local.json"
    az deployment group create --name "$AKS_DEPLOYMENT" --resource-group "$DEMO_RESOURCE_GROUP" \
      --template-file infra/optional/aks-demo.bicep --parameters "${aks_parameters[@]}" --output none
    deployed_cluster="$(output "$AKS_DEPLOYMENT" aksClusterName "$DEMO_RESOURCE_GROUP")"
    [[ "${deployed_cluster,,}" == "${AKS_CLUSTER,,}" ]] || fail "AKS deployment returned a different cluster. Stopping before access grants."
    AKS_HELM_VALUES="$OUTPUT_DIR/aks/helm.local.yaml"
    "$PYTHON" -c 'import json,os; print(json.dumps({"clusterName":os.environ["AKS_CLUSTER"], "kusto":{"clusterUri":os.environ["KUSTO_CLUSTER_URI"],"database":os.environ["KUSTO_DATABASE"]}, "workloadIdentity":{"clientId":os.environ["COLLECTOR_CLIENT_ID"],"tenantId":os.environ["COLLECTOR_TENANT_ID"]}}))' \
      > "$AKS_HELM_VALUES"
  fi
  # An existing cluster must already trust this collector identity. Never change
  # an unrelated cluster's federated credentials through the reuse path.
  "$PYTHON" scripts/setup-demo-access.py --apply --aks </dev/null
  az aks get-credentials --subscription "$AZURE_SUBSCRIPTION_ID" --resource-group "$DEMO_RESOURCE_GROUP" --name "$AKS_CLUSTER" --file "$KUBECONFIG"
  kubelogin convert-kubeconfig --login azurecli --kubeconfig "$KUBECONFIG"
  wait_for_aks_access
  kubectl apply -f k8s/namespace.yaml
  helm upgrade --install otel-demo k8s/otel-demo --namespace otel-demo \
    --values "$AKS_HELM_VALUES" --set-string "clusterName=$AKS_CLUSTER" \
    --set-string "kusto.clusterUri=$KUSTO_CLUSTER_URI" --set-string "kusto.database=$KUSTO_DATABASE" \
    --set-string "workloadIdentity.clientId=$COLLECTOR_CLIENT_ID" \
    --set-string "workloadIdentity.tenantId=$COLLECTOR_TENANT_ID" --wait --timeout 10m

  [[ "$ENABLE_RUM" == true ]] || return 0
  printf 'Provisioning RUM and waiting for the browser simulator on %s...\n' "$AKS_CLUSTER"
  az deployment group create --name aiops-rum --resource-group "$RESOURCE_GROUP" \
    --template-file infra/optional/rum.bicep --parameters "logAnalyticsWorkspaceId=$law" --output none
  "$PYTHON" scripts/bootstrap-fabric.py "${workspace_args[@]}" \
    --database-name "$KUSTO_DATABASE" \
    --schema-file fabric/rum.kql --update-schema > "$OUTPUT_DIR/rum.local.json"
  hub_namespace="$(output aiops-rum eventHubNamespaceName)"
  hub_name="$(output aiops-rum eventHubName)"
  consumer_group="$(output aiops-rum consumerGroupName)"
  insights="$(output aiops-rum applicationInsightsResourceName)"
  hub_id="$(az eventhubs eventhub show --resource-group "$RESOURCE_GROUP" \
    --namespace-name "$hub_namespace" --name "$hub_name" --query id -o tsv)"
  az role assignment create --assignee-object-id "$COLLECTOR_PRINCIPAL_ID" \
    --assignee-principal-type ServicePrincipal --role "Azure Event Hubs Data Receiver" --scope "$hub_id" --output none
  connection_string="$(az resource show --resource-group "$RESOURCE_GROUP" --name "$insights" \
    --resource-type Microsoft.Insights/components --api-version 2020-02-02 --query properties.ConnectionString -o tsv)" \
    || fail "Failed to read the Application Insights connection string for $insights."
  connection_string="${connection_string%$'\r'}"
  [[ -n "$connection_string" && "$connection_string" != null ]] || fail "Application Insights returned no connection string."
  helm upgrade otel-demo k8s/otel-demo --namespace otel-demo --reuse-values \
    --set rum.enabled=true --set-string "rum.connectionString=$connection_string" \
    --set rum.bridge.enabled=true --set-string "rum.bridge.eventHubNamespace=$hub_namespace.servicebus.windows.net" \
    --set-string "rum.bridge.eventHubName=$hub_name" --set-string "rum.bridge.consumerGroup=$consumer_group" \
    --wait --timeout 10m || {
      printf 'RUM rollout failed. Check pod scheduling events for rum-simulator in otel-demo.\n' >&2
      if [[ "$PROVISION_AKS" == false ]]; then
        printf 'Setup does not resize reused clusters. If events show Insufficient cpu, make capacity available on %s before retrying.\n' "$AKS_CLUSTER" >&2
      fi
      return 1
    }
  "$PYTHON" scripts/deploy-fabric-dashboard.py --workspace-id "$FABRIC_WORKSPACE_ID" \
    --database-name "$KUSTO_DATABASE" --subjects rum > "$OUTPUT_DIR/rum-dashboards.local.json"
}
if [[ "$ENABLE_AKS" == true ]]; then
  # A recreated cluster can have the same name but different credentials.
  aks_config_dir="$(mktemp -d "$OUTPUT_DIR/.aks-kubeconfig.XXXXXXXX")"
  cleanup_aks_config() {
    rm -f -- "$aks_config_dir/config"
    rmdir -- "$aks_config_dir"
  }
  trap cleanup_aks_config EXIT
  KUBECONFIG="$aks_config_dir/config" deploy_aks_and_rum
  trap - EXIT
  cleanup_aks_config
fi
if [[ "$ENABLE_EVENT_HUBS" == true ]]; then
  receiver_id="$("$PYTHON" scripts/bootstrap-fabric.py --event-hubs-receiver "${workspace_args[@]}")" \
    || fail "Cannot verify the Fabric workspace identity. Event Hubs deployment stopped."
  receiver_id="${receiver_id%$'\r'}"
  [[ "$receiver_id" =~ $uuid_pattern ]] || fail "Invalid Event Hubs receiver object ID returned by Fabric."
  az deployment group create --name aiops-event-hubs --resource-group "$RESOURCE_GROUP" \
    --template-file infra/optional/event-hubs.bicep --parameters \
    "collectorPrincipalId=$COLLECTOR_PRINCIPAL_ID" \
    "fabricWorkspaceIdentityPrincipalId=$receiver_id" --output none
  printf 'Broker foundation deployed. Eventstream, Kafka exporter and projections still require separate implementation.\n'
fi

if [[ "$install_monitoring_kql" == true ]]; then
  "$PYTHON" scripts/deploy-aiops-monitoring.py "${monitoring_args[@]}" --install-kql --apply
fi
if [[ "$ENABLE_APPS" == true ]]; then
  apps=(rti-oncall rti-aiops)
  (
    cd apps
    npm ci --ignore-scripts
    for app in "${apps[@]}"; do npm ci --ignore-scripts --prefix "$app/packages/functions"; done
  )
  rayfin_target=(--workspace-id "$FABRIC_WORKSPACE_ID" --tenant "$AZURE_TENANT_ID")
  declare -A rayfin_items=([rti-oncall]=rti-oncall [rti-aiops]=rti-aiops-app)
  rayfin_up() {
    (cd "apps/$1" && npx --no-install "$rayfin_cli" up "${rayfin_target[@]}" --item-name "${rayfin_items[$1]}")
  }
  rayfin_registry() {
    local registry="apps/$1/rayfin/.deployments.json"
    if [[ "$2" == lookup && ! -e "$registry" ]]; then return 0; fi
    "$PYTHON" -c 'import json,sys,uuid
path,workspace,tenant,mode,*names = sys.argv[1:]
try:
    with open(path, encoding="utf-8") as stream:
        registry = json.load(stream)
    matches = [(key, entry) for key, entry in registry["deployments"].items()
               if entry.get("fabricWorkspaceId", "").lower() == workspace.lower()]
    if mode == "lookup" and not matches:
        sys.exit(0)
    if len(matches) != 1:
        sys.exit("Expected one Rayfin deployment in the selected workspace.")
    key, entry = matches[0]
    uuid.UUID(entry["fabricItemId"])
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    sys.exit(f"Missing or invalid Rayfin deployment metadata in {path}.")
if str(entry.get("fabricTenantId")).lower() != tenant.lower() or entry.get("itemName") not in names:
    sys.exit("The recorded Rayfin tenant or app name does not match the deployment target.")
if mode == "lookup":
    print(entry["itemName"])
elif registry.get("active") != key:
    sys.exit("The selected Rayfin deployment is not active.")
elif mode == "item-id":
    print(uuid.UUID(entry["fabricItemId"]))' "$registry" "$FABRIC_WORKSPACE_ID" "$AZURE_TENANT_ID" "${@:2}"
  }
  publish_initial_app() {
    local app=$1 item="${rayfin_items[$1]}" suffix="${FABRIC_WORKSPACE_ID:0:8}"
    local alternate="$item-${suffix,,}" recorded diagnostic status
    recorded="$(rayfin_registry "$app" lookup "$item" "$alternate")" \
      || fail "Cannot verify the Rayfin deployment for $app. Check apps/$app/rayfin/.deployments.json."
    if [[ "${recorded%$'\r'}" != "$alternate" ]]; then
      # Keep stdout attached for Rayfin prompts; only its error stream identifies a name collision.
      local conflict='Fabric API error: 409( Conflict)?[[:space:]]+Details: '
      conflict+="An item with the name $item of type AppBackend already exists in the workspace([.]|[[:space:]]|$)"
      status=0
      diagnostic="$(rayfin_up "$app" 2>&1 >&3)" || status=$?
      if (( status == 0 )) || [[ ! "$diagnostic" =~ $conflict ]]; then
        if [[ -n "$diagnostic" ]]; then printf '%s\n' "$diagnostic" >&2; fi
        return "$status"
      fi
      printf 'Rayfin: Fabric rejected the AppBackend name %s (409). Retrying once as %s without deleting the existing item.\n' "$item" "$alternate" >&2
      printf 'A new item has its own hosting URL and does not inherit Rayfin secrets.\n' >&2
    fi
    rayfin_items[$app]="$alternate"
    rayfin_up "$app"
  } 3>&1
  for app in "${apps[@]}"; do
    publish_initial_app "$app"
    # Declining Rayfin reuse can exit zero. Never register the stale app's hosting URL.
    rayfin_registry "$app" active "${rayfin_items[$app]}" \
      || fail "Rayfin did not confirm ${rayfin_items[$app]} as active. Stopping before live configuration."
  done
  "$PYTHON" scripts/configure-mock-live.py --apps "${apps[@]}" --aiops-sources combined
  for app in "${apps[@]}"; do rayfin_up "$app"; done
fi
if [[ "$ENABLE_MONITORING" == true ]]; then
  "$PYTHON" scripts/deploy-aiops-monitoring.py "${monitoring_args[@]}" --apply
  printf 'Monitoring rules deployed STOPPED. Delivery canary and enablement are separate approvals.\n'
fi
if [[ "$ENABLE_SRE_AGENT" == true ]]; then
  "$PYTHON" scripts/provision-sre-agent.py "${sre_args[@]}" --stage apply --apply \
    --reviewed-sha256 "$SRE_REVIEWED_SHA256" --approve-region "$SRE_APPROVED_REGION"
  sre_verified="$("$PYTHON" scripts/provision-sre-agent.py "${sre_args[@]}" --stage verify --live --setup-values)" \
    || fail "SRE Agent verification failed. No SRE database grants made."
  verified_client_id="$(setup_value SRE_AGENT_IDENTITY_CLIENT_ID <<< "$sre_verified")"
  [[ "$verified_client_id" =~ $uuid_pattern ]] || fail "SRE Agent verification returned no valid identity client ID."
  if [[ "$ENABLE_SRE_GRANTS" == true && -n "${SRE_AGENT_IDENTITY_CLIENT_ID:-}" &&
        "${SRE_AGENT_IDENTITY_CLIENT_ID,,}" != "${verified_client_id,,}" ]]; then
    fail "SRE_AGENT_IDENTITY_CLIENT_ID does not match the verified client ID ($verified_client_id). No SRE database grants made."
  fi
  if [[ "$ENABLE_SRE_GRANTS" == true && "${SRE_LEDGER_CLIENT_ID,,}" == "${verified_client_id,,}" ]]; then
    fail "SRE_LEDGER_CLIENT_ID must not be the SRE Agent's read-only managed identity."
  fi
  SRE_AGENT_IDENTITY_CLIENT_ID="$verified_client_id"
  printf '%s\n' "$sre_verified"
fi
sre_setup_args=("${kql_target[@]}" --resource-group "$RESOURCE_GROUP" \
  --sre-agent "$SRE_AGENT_NAME" --tenant-id "$AZURE_TENANT_ID")
sre_status=disabled
if [[ "$ENABLE_SRE_AGENT" == true || "$ENABLE_SRE_GRANTS" == true ]]; then sre_status=partial; fi
if [[ "$ENABLE_DATA_AGENT" == true || "$ENABLE_OPS_AGENT" == true || "$ENABLE_SRE_GRANTS" == true ]]; then
  "$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage kql --apply
fi
if [[ "$ENABLE_SRE_GRANTS" == true ]]; then
  "$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage grants --apply \
    --ledger-client-id "$SRE_LEDGER_CLIENT_ID" --agent-identity-client-id "$SRE_AGENT_IDENTITY_CLIENT_ID"
  printf 'Review the six bounded Kusto tools before testing and attaching them:\n  %q scripts/setup-sre-agent.py --stage tools --sre-agent %q --database %q --connector-name %q\n' \
    "$PYTHON" "$SRE_AGENT_NAME" "$KUSTO_DATABASE" "${SRE_CONNECTOR_NAME:-aiops-eventhouse}"
  printf 'In %s > Automation > HTTP triggers, verify the approved trigger (SRE_TRIGGER_NAME, default aiops-http-trigger). Compare Trigger details with:\n  %q scripts/setup-sre-agent.py --stage trigger-prompt\n' \
    "$SRE_AGENT_NAME" "$PYTHON"
fi
if [[ "$ENABLE_APPS" == true && ( "$ENABLE_SRE_GRANTS" == true || "$seed_mirror_operators" == true ) ]]; then
  settings_args=(--apply --workspace-id "$FABRIC_WORKSPACE_ID" --item-name "${rayfin_items[rti-aiops]}")
  if [[ "$ENABLE_SRE_GRANTS" == true || -n "${AIOPS_MIRROR_SHORTCUT_OPERATORS:-}" ]]; then
    settings_args+=(--with-eventhouse)
  fi
  if [[ "$ENABLE_SRE_GRANTS" == true ]]; then settings_args+=(--ledger-client-id "$SRE_LEDGER_CLIENT_ID"); fi
  rayfin_settings "${settings_args[@]}"
  if [[ "$seed_mirror_operators" == true ]]; then
    printf 'Check mirror access on %s in Settings > Troubleshooting. Existing lists were not changed. See docs/mock-apps.md for required permissions.\n' "${rayfin_items[rti-aiops]}"
  fi
  if [[ "$ENABLE_SRE_GRANTS" == true ]]; then
    aiops_id="$(rayfin_registry rti-aiops item-id "${rayfin_items[rti-aiops]}")" \
      || fail "Cannot verify the active RTI AIOps item for SRE Agent setup."
    aiops_id="${aiops_id%$'\r'}"
    [[ "$aiops_id" =~ $uuid_pattern ]] || fail "Missing RTI AIOps item ID for integration verification."
    sre_integration=("$PYTHON" scripts/setup-sre-agent.py --stage integrate "${sre_setup_args[@]}" \
      --subscription-id "$AZURE_SUBSCRIPTION_ID" --ledger-client-id "$SRE_LEDGER_CLIENT_ID" \
      --agent-identity-client-id "$SRE_AGENT_IDENTITY_CLIENT_ID" --connector-name "${SRE_CONNECTOR_NAME:-aiops-eventhouse}" \
      --app "${rayfin_items[rti-aiops]}" --item-id "$aiops_id")
    sre_status=pending
    if [[ "$mode" == --apply && -n "${SRE_OPERATORS:-}" ]]; then
      (
        export SRE_LEDGER_CLIENT_ID SRE_AGENT_IDENTITY_CLIENT_ID SRE_OPERATORS
        "$PYTHON" scripts/configure-aiops-agents.py --tenant-id "$AZURE_TENANT_ID" \
          --workspace-id "$FABRIC_WORKSPACE_ID" --item-id "$aiops_id" --setup-missing unattended --apply </dev/null
      )
    fi
    printf 'Guided integration records SRE_TRIGGER_REVIEW_VERIFIED only after a person confirms Review on the verified trigger. No investigation will run.\n'
    printf 'For missing or invalid settings, print the manual Rayfin instructions (no writes):\n  %q scripts/setup-sre-agent.py --stage secrets --app %q\n' \
      "$PYTHON" "${rayfin_items[rti-aiops]}"
  fi
fi
data_agent_status=0
if [[ "$ENABLE_DATA_AGENT" == true ]]; then
  data_agent_command=("$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage data-agent)
  "${data_agent_command[@]}" --apply || data_agent_status=$?
  case "$data_agent_status" in
    0) ;;
    3)
      {
        printf 'Warning: Data Agent pending. Continuing with independent stages.\n'
        printf 'After checking Fabric, retry only the Data Agent from the repository root in Bash with the same sign-in:\n  '
        printf '%q ' "${data_agent_command[@]}"
        printf '%s\n' '--apply'
      } >&2
      ;;
    *) fail "Data Agent setup failed (exit $data_agent_status). Review the error and deployed resources before retrying." ;;
  esac
fi
if [[ "$ENABLE_OPS_AGENT" == true ]]; then
  (
    if [[ -n "${OPS_AGENT_PROFILE:-}" ]]; then export AZURE_CONFIG_DIR="$OPS_AGENT_PROFILE"; fi
    "$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage ops-agent --apply
  )
  printf 'Operations Agent deployed STOPPED. Knowledge source, playbook and start remain portal gates.\n'
fi
if [[ "$RUN_DEMO" == true ]]; then
  az containerapp job start --name "$DEMO_JOB_NAME" --resource-group "$DEMO_RESOURCE_GROUP"
  printf 'Demo execution started; verify completion and per-run Fabric counts before presenting data.\n'
fi

if [[ "$ENABLE_AZMON_CATALOG" == true ]]; then
  printf 'Rescanning all available Log Analytics tables at the end of setup...\n'
  sync_monitoring_sources final
  if [[ -n "$catalog_pending" ]]; then
    {
      printf 'Warning: Azure Monitor sync pending. '
      if [[ "$catalog_pending" == empty ]]; then
        printf 'No Log Analytics tables were discovered.\n'
        printf 'Verify recent streaming data in %s / %s and Reader access for the %s connection identity. Allow time for Azure role changes to propagate.\n' \
          "$LOG_ANALYTICS_RESOURCE_GROUP" "$LOG_ANALYTICS_WORKSPACE" "$AZMON_AUTH_MODE"
        printf 'The OTLP demo writes directly to Eventhouse, not to Log Analytics.\n'
      else
        printf 'The catalog or some Log Analytics tables are still materializing.\n'
        printf 'Check the catalog and table statuses. Allow up to 15 minutes for OneLake paths to appear.\n'
      fi
      if [[ "$AZMON_AUTH_MODE" == ServicePrincipal ]]; then
        printf 'Set FABRIC_SP_PROFILE to the same signed-in service principal profile.\n'
      fi
      printf 'When tables are ready, run catalog sync to create missing shortcuts and verify reads. From the repository root in Bash with the same sign-in (omit --apply to preview first):\n  '
      printf '%q ' "${catalog_command[@]}"
      printf '%s\n' '--apply'
      if [[ "$install_monitoring_kql" == true ]]; then
        printf 'Combined queries use OpenTelemetry now and include registered mirrors on refresh. No app or agent redeployment is needed.\n'
        printf 'After sync, verify the inputs:\n  '
        printf '%q ' "$PYTHON" scripts/deploy-aiops-monitoring.py "${monitoring_args[@]}"
        printf '%s\n' '--preflight monitoring'
      fi
      printf 'See docs/deployment.md#use-the-existing-eventhouse.\n'
    } >&2
  else
    printf 'For tables that start streaming later, see docs/deployment.md#use-the-existing-eventhouse to sync without redeploying.\n'
  fi
fi
if [[ "$sre_status" == pending ]]; then
  integration_exit=0
  if [[ "$mode" == --interactive ]]; then
    (export SRE_OPERATORS; "${sre_integration[@]}" --apply) || integration_exit=$?
  else
    "${sre_integration[@]}" --live </dev/null || integration_exit=$?
  fi
  case "$integration_exit" in
    0)
      [[ "$mode" == --interactive ]] || fail "No operator confirmations in unattended mode. SRE Agent integration not verified."
      sre_status=verified
      ;;
    3)
      {
        printf 'SRE Agent pending. Complete the remaining checks without redeploying. Sign in as an Azure CLI user in the selected tenant and subscription. Keep the same active Rayfin item, export AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID, AZURE_DEPLOYMENT_APP_ID and any SRE_CALLER_CLIENT_ID or SRE_TRIGGER_NAME overrides, then run from this repository:\n  '
        printf '%q ' "${sre_integration[@]}"
        printf '%s\n' '--apply'
        printf 'For a read-only recheck with portal confirmations, replace --apply with --live --interactive.\n'
      } >&2
      ;;
    *) fail "SRE Agent integration verification failed (exit $integration_exit). Inspect the selected resources before retrying." ;;
  esac
fi
if [[ "$sre_status" == partial ]]; then
  printf 'Only selected SRE infrastructure stages ran. RTI AIOps integration NOT VERIFIED (requires ENABLE_SRE_GRANTS and ENABLE_APPS).\n'
elif [[ "$sre_status" == verified ]]; then
  printf 'SRE Agent configuration checks passed, including operator confirmations. Trigger execution was not tested.\n'
fi
if (( data_agent_status != 0 )); then printf 'Setup finished with Data Agent pending.\n'; fi
if (( data_agent_status == 0 )) && [[ -z "${catalog_pending:-}" && ( "$sre_status" == verified || "$sre_status" == disabled ) ]]; then
  printf 'Deployment stages completed. '
fi
printf 'Fabric configuration: %s/fabric.local.json\n' "$OUTPUT_DIR"
printf 'Azure provisioning is not telemetry acceptance: verify fabric/queries.kql and any enabled integration portal gates.\n'
if [[ "$sre_status" == pending ]]; then exit 3; fi
exit 0
}
