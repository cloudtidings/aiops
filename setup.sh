#!/usr/bin/env bash
# Run with Bash, not "source": failures must stop the deployment.
set -Eeuo pipefail
umask 077
trap 'printf "Setup failed at line %s. Review the error and deployed resources before retrying.\n" "$LINENO" >&2' ERR

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

export AZURE_TENANT_ID="${AZURE_TENANT_ID:-}"
export AZURE_SUBSCRIPTION_ID="${AZURE_SUBSCRIPTION_ID:-}"
export RESOURCE_GROUP="${RESOURCE_GROUP:-rg-observability}"
export DEMO_RESOURCE_GROUP="${DEMO_RESOURCE_GROUP:-rg-observability-demo-apps}"
export LOCATION="${LOCATION:-australiaeast}"
export FABRIC_CAPACITY_ID="${FABRIC_CAPACITY_ID:-}"
export WORKSPACE_NAME="${WORKSPACE_NAME:-WKS-Observability}"
export EVENTHOUSE_NAME="${EVENTHOUSE_NAME:-EH-Observability}"
export KUSTO_DATABASE="${KUSTO_DATABASE:-DB-Observability}"
FOUNDATION_DEPLOYMENT="${FOUNDATION_DEPLOYMENT:-observability-foundation}"
RUNTIME_DEPLOYMENT="${RUNTIME_DEPLOYMENT:-observability-runtime}"
DEMO_DEPLOYMENT="${DEMO_DEPLOYMENT:-observability-demo}"
OUTPUT_DIR="${OUTPUT_DIR:-$ROOT/output}"
PYTHON="${PYTHON:-python3}"

DEPLOY_GRAFANA="${DEPLOY_GRAFANA:-true}"
DEPLOY_FABRIC_DASHBOARDS="${DEPLOY_FABRIC_DASHBOARDS:-true}"
RUN_DEMO="${RUN_DEMO:-false}"
UPDATE_SCHEMA="${UPDATE_SCHEMA:-true}"
ENABLE_AZMON_IDENTITY="${ENABLE_AZMON_IDENTITY:-true}"
ENABLE_AZMON_CONNECTION="${ENABLE_AZMON_CONNECTION:-true}"
ENABLE_AZMON_CATALOG="${ENABLE_AZMON_CATALOG:-true}"
ENABLE_AKS="${ENABLE_AKS:-false}"
PROVISION_AKS="${PROVISION_AKS:-true}"
ENABLE_RUM="${ENABLE_RUM:-true}"
ENABLE_EVENT_HUBS="${ENABLE_EVENT_HUBS:-true}"
ENABLE_APPS="${ENABLE_APPS:-true}"
ENABLE_MONITORING="${ENABLE_MONITORING:-true}"
ENABLE_SRE_AGENT="${ENABLE_SRE_AGENT:-true}"
ENABLE_DATA_AGENT="${ENABLE_DATA_AGENT:-true}"
ENABLE_OPS_AGENT="${ENABLE_OPS_AGENT:-true}"
ENABLE_SRE_GRANTS="${ENABLE_SRE_GRANTS:-true}"
SRE_AGENT_NAME="${SRE_AGENT_NAME:-sre-aiops}"
MONITORING_APP_NAME="${MONITORING_APP_NAME:-app-observability}"

fail() { printf '%s\n' "$*" >&2; exit 1; }
require() { [[ -n "${!1:-}" ]] || fail "Set $1 before deployment."; }
tool() { command -v "$1" >/dev/null || fail "Required command not found: $1"; }
value() {
  "$PYTHON" -c 'import json,sys; v=json.load(open(sys.argv[1], encoding="utf-8"))[sys.argv[2]]; assert isinstance(v,str) and v.strip(), "Missing output: "+sys.argv[2]; print(v)' "$1" "$2"
}
output() {
  local result
  result="$(az deployment group show --resource-group "${3:-$RESOURCE_GROUP}" --name "$1" \
    --query "properties.outputs.$2.value" -o tsv)"
  [[ -n "$result" && "$result" != null ]] || fail "Deployment $1 returned no $2."
  printf '%s\n' "$result"
}

for flag in DEPLOY_GRAFANA DEPLOY_FABRIC_DASHBOARDS RUN_DEMO UPDATE_SCHEMA \
  ENABLE_AZMON_IDENTITY ENABLE_AZMON_CONNECTION ENABLE_AZMON_CATALOG ENABLE_AKS PROVISION_AKS \
  ENABLE_RUM ENABLE_EVENT_HUBS ENABLE_APPS ENABLE_MONITORING ENABLE_SRE_AGENT \
  ENABLE_DATA_AGENT ENABLE_OPS_AGENT ENABLE_SRE_GRANTS; do
  [[ "${!flag}" == true || "${!flag}" == false ]] || fail "$flag must be true or false."
done

case "${1:---plan}" in
  --plan)
    printf 'Target: %s / %s / %s\n' "$AZURE_SUBSCRIPTION_ID" "$RESOURCE_GROUP" "$LOCATION"
    printf 'Demo job and AKS resource group: %s\n' "$DEMO_RESOURCE_GROUP"
    printf 'Baseline: register providers -> Azure foundation -> Fabric bootstrap -> verified ingestor grant -> collector -> separate demo job\n'
    for flag in DEPLOY_GRAFANA DEPLOY_FABRIC_DASHBOARDS RUN_DEMO ENABLE_AZMON_IDENTITY \
      ENABLE_AZMON_CONNECTION ENABLE_AZMON_CATALOG ENABLE_AKS ENABLE_RUM ENABLE_EVENT_HUBS \
      ENABLE_APPS ENABLE_MONITORING ENABLE_SRE_AGENT ENABLE_DATA_AGENT ENABLE_OPS_AGENT ENABLE_SRE_GRANTS; do
      printf '%s=%s\n' "$flag" "${!flag}"
    done
    printf 'Offline plan only. Existing Fabric capacity required. Run with --apply to create billable resources.\n'
    printf 'PROVISION_AKS=%s (used only with ENABLE_AKS=true). Event Hubs creates only the broker foundation.\n' "$PROVISION_AKS"
    exit 0 ;;
  --apply) [[ $# == 1 ]] || fail "Usage: bash setup.sh [--plan|--apply]" ;;
  *) fail "Usage: bash setup.sh [--plan|--apply]" ;;
esac

for name in AZURE_TENANT_ID AZURE_SUBSCRIPTION_ID FABRIC_CAPACITY_ID; do require "$name"; done
[[ "${RESOURCE_GROUP,,}" != "${DEMO_RESOURCE_GROUP,,}" ]] || fail "Monitoring and demo resource groups must be different."
tool az
tool "$PYTHON"
"$PYTHON" -c 'import sys; assert sys.version_info >= (3,10), "Python 3.10+ is required"'
if [[ "$DEPLOY_GRAFANA" == true ]]; then require GRAFANA_ADMIN_PRINCIPAL_ID; fi
if [[ "$ENABLE_AKS" == true ]]; then
  if [[ "$PROVISION_AKS" == true ]]; then
    require AKS_ADMIN_PRINCIPAL_ID
    tool terraform
  else
    for name in AKS_CLUSTER AKS_HELM_VALUES; do require "$name"; done
    [[ -f "$AKS_HELM_VALUES" ]] || fail "AKS_HELM_VALUES must be an existing reviewed Helm values file."
  fi
  for command in kubectl kubelogin helm; do tool "$command"; done
fi
[[ "$ENABLE_RUM" == false || "$ENABLE_AKS" == true ]] || fail "ENABLE_RUM requires ENABLE_AKS and its workload identity."
if [[ "$ENABLE_EVENT_HUBS" == true ]]; then require FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID; fi
if [[ "$ENABLE_AZMON_IDENTITY" == true || "$ENABLE_AZMON_CONNECTION" == true || "$ENABLE_AZMON_CATALOG" == true ]]; then
  for name in LOG_ANALYTICS_RESOURCE_GROUP LOG_ANALYTICS_WORKSPACE AZURE_DEPLOYMENT_APP_ID; do require "$name"; done
fi
if [[ "$ENABLE_AZMON_CONNECTION" == true || "$ENABLE_AZMON_CATALOG" == true ]]; then require FABRIC_SP_PROFILE; fi
if [[ "$ENABLE_AZMON_CONNECTION" == true ]]; then
  for name in KEY_VAULT_READER_PROFILE AZURE_KEY_VAULT_NAME AZURE_KEY_VAULT_SECRET_NAME AZMON_CONNECTION_NAME; do require "$name"; done
fi
if [[ "$ENABLE_AZMON_CATALOG" == true ]]; then
  for name in AZMON_CONNECTION_ID LOG_ANALYTICS_WORKSPACE_ID AZMON_CATALOG_NAME; do require "$name"; done
fi
if [[ "$ENABLE_APPS" == true || "$ENABLE_MONITORING" == true || "$ENABLE_DATA_AGENT" == true || "$ENABLE_OPS_AGENT" == true || "$ENABLE_SRE_GRANTS" == true ]]; then
  tool node
  node -e 'if (Number(process.versions.node.split(".")[0]) < 24) throw Error("Node.js 24+ is required")'
fi
if [[ "$ENABLE_APPS" == true ]]; then
  tool npm
  tool npx
  [[ "$OUTPUT_DIR" == "$ROOT/output" ]] || fail "ENABLE_APPS requires the default OUTPUT_DIR (configure-mock-live.py reads output/fabric.local.json)."
fi
if [[ "$ENABLE_SRE_AGENT" == true ]]; then
  require SRE_REVIEWED_SHA256
  require SRE_APPROVED_REGION
fi
if [[ "$ENABLE_SRE_GRANTS" == true ]]; then
  require SRE_LEDGER_CLIENT_ID
  require SRE_AGENT_IDENTITY_CLIENT_ID
fi
if [[ "$ENABLE_MONITORING" == true ]]; then
  require AIOPS_EMAIL
  require AIOPS_TEAMS
fi

# Reuse the selected CLI profile; never initiate or replace a shared login.
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
tenant="$(az account show --query tenantId -o tsv)"
[[ "${tenant,,}" == "${AZURE_TENANT_ID,,}" ]] || fail "Azure CLI tenant mismatch. Sign in to the configured tenant first."
az bicep version
providers=(Microsoft.ManagedIdentity Microsoft.Dashboard Microsoft.App \
  Microsoft.OperationalInsights Microsoft.Insights Microsoft.Fabric)
if [[ "$ENABLE_AKS" == true ]]; then providers+=(Microsoft.ContainerService); fi
if [[ "$ENABLE_EVENT_HUBS" == true || "$ENABLE_RUM" == true ]]; then providers+=(Microsoft.EventHub); fi
for provider in "${providers[@]}"; do
  printf 'Registering %s...\n' "$provider"
  az provider register --namespace "$provider" --wait --output none
  state="$(az provider show --namespace "$provider" --query registrationState -o tsv)"
  [[ "$state" == Registered ]] || fail "$provider registration is $state, not Registered."
done

mkdir -p "$OUTPUT_DIR"
OUTPUT_DIR="$(cd "$OUTPUT_DIR" && pwd)"
az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --output none
az group create --name "$DEMO_RESOURCE_GROUP" --location "$LOCATION" --output none
parameters=("location=$LOCATION" "deployFabricCapacity=false" "deployManagedGrafana=$DEPLOY_GRAFANA" \
  "deployDemoJob=false" \
  "grafanaAdminPrincipalId=${GRAFANA_ADMIN_PRINCIPAL_ID:-}" \
  "grafanaAdminPrincipalType=${GRAFANA_ADMIN_PRINCIPAL_TYPE:-User}")
az deployment group create --name "$FOUNDATION_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --template-file infra/main.bicep --parameters "${parameters[@]}" deployCollector=false --output none
export COLLECTOR_CLIENT_ID="$(output "$FOUNDATION_DEPLOYMENT" collectorIdentityClientId)"
export COLLECTOR_TENANT_ID="$(output "$FOUNDATION_DEPLOYMENT" tenantId)"
export COLLECTOR_PRINCIPAL_ID="$(output "$FOUNDATION_DEPLOYMENT" collectorIdentityPrincipalId)"
export COLLECTOR_IDENTITY_ID="$(output "$FOUNDATION_DEPLOYMENT" collectorIdentityResourceId)"

bootstrap_args=(--capacity-id "$FABRIC_CAPACITY_ID" --workspace-name "$WORKSPACE_NAME" \
  --eventhouse-name "$EVENTHOUSE_NAME" --database-name "$KUSTO_DATABASE")
if [[ -n "${WORKSPACE_ID:-}" ]]; then bootstrap_args+=(--workspace-id "$WORKSPACE_ID"); fi
if [[ "$UPDATE_SCHEMA" == true ]]; then bootstrap_args+=(--update-schema); fi
if [[ "$DEPLOY_GRAFANA" == true ]]; then
  export GRAFANA_PRINCIPAL_ID="$(output "$FOUNDATION_DEPLOYMENT" grafanaPrincipalId)"
  GRAFANA_NAME="$(output "$FOUNDATION_DEPLOYMENT" grafanaResourceName)"
  bootstrap_args+=(--grafana-principal-id "$GRAFANA_PRINCIPAL_ID")
fi
"$PYTHON" scripts/bootstrap-fabric.py "${bootstrap_args[@]}" > "$OUTPUT_DIR/fabric.pending.local.json"
mv -- "$OUTPUT_DIR/fabric.pending.local.json" "$OUTPUT_DIR/fabric.local.json"
export KUSTO_CLUSTER_URI="$(value "$OUTPUT_DIR/fabric.local.json" queryServiceUri)"
export KUSTO_DATABASE="$(value "$OUTPUT_DIR/fabric.local.json" databaseName)"
export FABRIC_WORKSPACE_ID="$(value "$OUTPUT_DIR/fabric.local.json" workspaceId)"
"$PYTHON" scripts/grant-collector-ingestion.py --target "$OUTPUT_DIR/fabric.local.json" \
  --client-id "$COLLECTOR_CLIENT_ID" --tenant-id "$COLLECTOR_TENANT_ID" --apply

az deployment group create --name "$RUNTIME_DEPLOYMENT" --resource-group "$RESOURCE_GROUP" \
  --template-file infra/main.bicep --parameters "${parameters[@]}" deployCollector=true \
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
source = json.loads(Path("grafana/datasource.json").read_text())
source["jsonData"]["clusterUrl"] = os.environ["KUSTO_CLUSTER_URI"]
source["jsonData"]["defaultDatabase"] = os.environ["KUSTO_DATABASE"]
(folder / "datasource.local.json").write_text(json.dumps(source))
for name in ("metrics", "logs", "traces"):
    text = Path(f"grafana/{name}.json").read_text().replace("${DS_FABRIC}", source["uid"])
    dashboard = json.loads(text)
    dashboard.pop("__inputs", None)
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

if [[ "$ENABLE_AZMON_IDENTITY" == true ]]; then
  "$PYTHON" scripts/setup-azmon-deployment-identity.py --subscription "$AZURE_SUBSCRIPTION_ID" \
    --resource-group "$LOG_ANALYTICS_RESOURCE_GROUP" --log-analytics-workspace "$LOG_ANALYTICS_WORKSPACE" \
    --fabric-workspace-id "$FABRIC_WORKSPACE_ID" --app-id "$AZURE_DEPLOYMENT_APP_ID" --apply
fi
if [[ "$ENABLE_AZMON_CONNECTION" == true ]]; then
  "$PYTHON" scripts/create-azmon-connection.py
fi
if [[ "$ENABLE_AZMON_CATALOG" == true ]]; then
  "$PYTHON" scripts/create-azmon-mirrored-catalog.py --aiops --workspace-id "$FABRIC_WORKSPACE_ID" \
    --capacity-id "$FABRIC_CAPACITY_ID" --app-id "$AZURE_DEPLOYMENT_APP_ID" --tenant-id "$AZURE_TENANT_ID" \
    --connection-id "$AZMON_CONNECTION_ID" --source-workspace-id "$LOG_ANALYTICS_WORKSPACE_ID" \
    --name "$AZMON_CATALOG_NAME" --apply
fi

if [[ "$ENABLE_AKS" == true ]]; then
  if [[ "$PROVISION_AKS" == true ]]; then
    mkdir -p "$OUTPUT_DIR/aks"
    export AKS_ADMIN_PRINCIPAL_ID
    "$PYTHON" - "$OUTPUT_DIR/aks/settings.local.tfvars.json" <<'PY'
import json, os, sys
from pathlib import Path
settings = {key: os.environ[name] for key, name in {
    "subscription_id": "AZURE_SUBSCRIPTION_ID", "tenant_id": "AZURE_TENANT_ID",
    "resource_group_name": "DEMO_RESOURCE_GROUP", "location": "LOCATION",
    "collector_identity_id": "COLLECTOR_IDENTITY_ID", "admin_principal_id": "AKS_ADMIN_PRINCIPAL_ID",
}.items()}
settings.update(admin_principal_type=os.environ.get("AKS_ADMIN_PRINCIPAL_TYPE", "User"),
                environment=os.environ.get("AKS_ENVIRONMENT", "demo"),
                project=os.environ.get("AKS_PROJECT", "observability"),
                authorized_ip_ranges=json.loads(os.environ.get("AKS_AUTHORIZED_IP_RANGES", "[]")))
Path(sys.argv[1]).write_text(json.dumps({"settings": settings}))
PY
    export TF_DATA_DIR="$OUTPUT_DIR/aks/.terraform"
    terraform -chdir=infra/optional/aks-demo init -input=false \
      -backend-config="path=$OUTPUT_DIR/aks/terraform.tfstate"
    terraform -chdir=infra/optional/aks-demo plan -input=false \
      -var-file="$OUTPUT_DIR/aks/settings.local.tfvars.json" -out="$OUTPUT_DIR/aks/deploy.tfplan"
    terraform -chdir=infra/optional/aks-demo show -json "$OUTPUT_DIR/aks/deploy.tfplan" > "$OUTPUT_DIR/aks/plan.local.json"
    "$PYTHON" -c 'import json,sys; p=json.load(open(sys.argv[1])); assert not any("delete" in r["change"]["actions"] for r in p.get("resource_changes", [])), "AKS plan contains deletion or replacement; review and apply separately"' "$OUTPUT_DIR/aks/plan.local.json"
    terraform -chdir=infra/optional/aks-demo apply -input=false "$OUTPUT_DIR/aks/deploy.tfplan"
    AKS_CLUSTER="$(terraform -chdir=infra/optional/aks-demo output -raw cluster_name)"
    [[ -n "$AKS_CLUSTER" ]] || fail "Terraform returned no AKS cluster name."
    export AKS_CLUSTER
    AKS_HELM_VALUES="$OUTPUT_DIR/aks/helm.local.yaml"
    "$PYTHON" -c 'import json,os; print(json.dumps({"clusterName":os.environ["AKS_CLUSTER"], "kusto":{"clusterUri":os.environ["KUSTO_CLUSTER_URI"],"database":os.environ["KUSTO_DATABASE"]}, "workloadIdentity":{"clientId":os.environ["COLLECTOR_CLIENT_ID"],"tenantId":os.environ["COLLECTOR_TENANT_ID"]}}))' \
      > "$AKS_HELM_VALUES"
  fi
  export AKS_CLUSTER
  export KUBECONFIG="${KUBECONFIG:-$OUTPUT_DIR/aks-demo.config}"
  # An existing cluster must already trust this collector identity. Never change
  # an unrelated cluster's federated credentials through the reuse path.
  az aks get-credentials --resource-group "$DEMO_RESOURCE_GROUP" --name "$AKS_CLUSTER" --file "$KUBECONFIG"
  kubelogin convert-kubeconfig --login azurecli --kubeconfig "$KUBECONFIG"
  kubectl apply -f k8s/namespace.yaml
  helm upgrade --install otel-demo k8s/otel-demo --namespace otel-demo \
    --values "$AKS_HELM_VALUES" --set-string "clusterName=$AKS_CLUSTER" \
    --set-string "kusto.clusterUri=$KUSTO_CLUSTER_URI" --set-string "kusto.database=$KUSTO_DATABASE" \
    --set-string "workloadIdentity.clientId=$COLLECTOR_CLIENT_ID" \
    --set-string "workloadIdentity.tenantId=$COLLECTOR_TENANT_ID" --wait --timeout 10m
fi
if [[ "$ENABLE_RUM" == true ]]; then
  law="$(output "$RUNTIME_DEPLOYMENT" platformLogAnalyticsWorkspaceId)"
  az deployment group create --name aiops-rum --resource-group "$RESOURCE_GROUP" \
    --template-file infra/optional/rum.bicep --parameters "logAnalyticsWorkspaceId=$law" --output none
  "$PYTHON" scripts/bootstrap-fabric.py --capacity-id "$FABRIC_CAPACITY_ID" --workspace-id "$FABRIC_WORKSPACE_ID" \
    --eventhouse-name "$EVENTHOUSE_NAME" --database-name "$KUSTO_DATABASE" \
    --schema-file fabric/rum.kql --update-schema > "$OUTPUT_DIR/rum.local.json"
  hub_namespace="$(output aiops-rum eventHubNamespaceName)"
  hub_name="$(output aiops-rum eventHubName)"
  consumer_group="$(output aiops-rum consumerGroupName)"
  insights="$(output aiops-rum applicationInsightsResourceName)"
  hub_id="$(az eventhubs eventhub show --resource-group "$RESOURCE_GROUP" \
    --namespace-name "$hub_namespace" --name "$hub_name" --query id -o tsv)"
  az role assignment create --assignee-object-id "$COLLECTOR_PRINCIPAL_ID" \
    --assignee-principal-type ServicePrincipal --role "Azure Event Hubs Data Receiver" --scope "$hub_id" --output none
  connection_string="$(az monitor app-insights component show --app "$insights" \
    --resource-group "$RESOURCE_GROUP" --query connectionString -o tsv)"
  [[ -n "$connection_string" ]] || fail "Application Insights returned no connection string."
  helm upgrade otel-demo k8s/otel-demo --namespace otel-demo --reuse-values \
    --set rum.enabled=true --set-string "rum.connectionString=$connection_string" \
    --set rum.bridge.enabled=true --set-string "rum.bridge.eventHubNamespace=$hub_namespace.servicebus.windows.net" \
    --set-string "rum.bridge.eventHubName=$hub_name" --set-string "rum.bridge.consumerGroup=$consumer_group" \
    --wait --timeout 10m
  "$PYTHON" scripts/deploy-fabric-dashboard.py --workspace-id "$FABRIC_WORKSPACE_ID" \
    --database-name "$KUSTO_DATABASE" --subjects rum > "$OUTPUT_DIR/rum-dashboards.local.json"
fi
if [[ "$ENABLE_EVENT_HUBS" == true ]]; then
  az deployment group create --name aiops-event-hubs --resource-group "$RESOURCE_GROUP" \
    --template-file infra/optional/event-hubs.bicep --parameters \
    "collectorPrincipalId=$COLLECTOR_PRINCIPAL_ID" \
    "fabricWorkspaceIdentityPrincipalId=$FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID" --output none
  printf 'Broker foundation deployed. Eventstream, Kafka exporter and projections still require separate implementation.\n'
fi

if [[ "$ENABLE_APPS" == true ]]; then
  # Rayfin must create real hosting URLs before the SPA registration can be configured.
  (cd apps; npm ci --ignore-scripts; npm ci --ignore-scripts --prefix rti-oncall/packages/functions; \
    npm ci --ignore-scripts --prefix rti-aiops/packages/functions)
  for app in rti-oncall rti-aiops; do
    item="$app"; [[ "$app" != rti-aiops ]] || item=rti-aiops-app
    (cd "apps/$app"; npx @microsoft/rayfin-cli@2.1.0 up --workspace-id "$FABRIC_WORKSPACE_ID" --item-name "$item")
  done
  "$PYTHON" scripts/configure-mock-live.py --apps rti-oncall rti-aiops
  for app in rti-oncall rti-aiops; do
    item="$app"; [[ "$app" != rti-aiops ]] || item=rti-aiops-app
    (cd "apps/$app"; npx @microsoft/rayfin-cli@2.1.0 up --workspace-id "$FABRIC_WORKSPACE_ID" --item-name "$item")
  done
fi
monitoring_args=(--workspace "$WORKSPACE_NAME" --eventhouse "$EVENTHOUSE_NAME" \
  --database "$KUSTO_DATABASE" --app "$MONITORING_APP_NAME")
if [[ "$ENABLE_MONITORING" == true || "$ENABLE_DATA_AGENT" == true || "$ENABLE_OPS_AGENT" == true || "$ENABLE_SRE_GRANTS" == true ]]; then
  "$PYTHON" scripts/deploy-aiops-monitoring.py "${monitoring_args[@]}" --install-kql --apply
fi
if [[ "$ENABLE_MONITORING" == true ]]; then
  "$PYTHON" scripts/deploy-aiops-monitoring.py "${monitoring_args[@]}" --apply
  printf 'Monitoring rules deployed STOPPED. Delivery canary and enablement are separate approvals.\n'
fi
if [[ "$ENABLE_SRE_AGENT" == true ]]; then
  sre_args=(--subscription-id "$AZURE_SUBSCRIPTION_ID" --tenant-id "$AZURE_TENANT_ID" \
    --resource-group "$RESOURCE_GROUP" --location "$LOCATION" --sre-agent "$SRE_AGENT_NAME")
  "$PYTHON" scripts/provision-sre-agent.py "${sre_args[@]}" --stage apply --apply \
    --reviewed-sha256 "$SRE_REVIEWED_SHA256" --approve-region "$SRE_APPROVED_REGION"
  "$PYTHON" scripts/provision-sre-agent.py "${sre_args[@]}" --stage verify --live
fi
sre_setup_args=("${monitoring_args[@]}" --resource-group "$RESOURCE_GROUP" \
  --sre-agent "$SRE_AGENT_NAME" --tenant-id "$AZURE_TENANT_ID")
if [[ "$ENABLE_DATA_AGENT" == true || "$ENABLE_OPS_AGENT" == true || "$ENABLE_SRE_GRANTS" == true ]]; then
  "$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage kql --apply
fi
if [[ "$ENABLE_SRE_GRANTS" == true ]]; then
  "$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage grants --apply \
    --ledger-client-id "$SRE_LEDGER_CLIENT_ID" --agent-identity-client-id "$SRE_AGENT_IDENTITY_CLIENT_ID"
fi
if [[ "$ENABLE_DATA_AGENT" == true ]]; then
  "$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage data-agent --apply
fi
if [[ "$ENABLE_OPS_AGENT" == true ]]; then
  "$PYTHON" scripts/setup-sre-agent.py "${sre_setup_args[@]}" --stage ops-agent --apply
  printf 'Operations Agent deployed STOPPED. Knowledge source, playbook and start remain portal gates.\n'
fi
if [[ "$RUN_DEMO" == true ]]; then
  az containerapp job start --name "$DEMO_JOB_NAME" --resource-group "$DEMO_RESOURCE_GROUP"
  printf 'Demo execution started; verify completion and per-run Fabric counts before presenting data.\n'
fi
printf 'Deployment stages completed. Fabric configuration: %s/fabric.local.json\n' "$OUTPUT_DIR"
printf 'Azure provisioning is not telemetry acceptance: verify fabric/queries.kql and any enabled integration portal gates.\n'
