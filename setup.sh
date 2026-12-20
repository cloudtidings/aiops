export AZURE_TENANT_ID='0e3a70ba-c59d-43d2-b4d0-91f9cb142532'
export AZURE_SUBSCRIPTION_ID='c291f59f-68e3-4b6c-9081-84af376d50d1'
export RESOURCE_GROUP='rg-aiops'
export LOCATION='australiaeast'
export FOUNDATION_DEPLOYMENT='aiops-foundation'
export RUNTIME_DEPLOYMENT='aiops-runtime'

az login --tenant "$AZURE_TENANT_ID"
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
az account show --query '{subscription:id,tenant:tenantId}' -o table
az bicep version

az group create --name "$RESOURCE_GROUP" --location "$LOCATION"

export GRAFANA_PRINCIPAL_ID='77e27995-ad2b-4540-a166-ab64c3c43d67'
export FABRIC_CAPACITY_ID='e2f245ff-616a-4d22-bc1c-65f0a6dd174d'
export WORKSPACE_NAME='WKS-Observability'
export KUSTO_DATABASE='DB-Observability'
export EVENTHOUSE_NAME='EH-Observability'
export EVENTSTREAM_NAME='ES-Observability'
export KUSTO_CLUSTER_URI=https://trd-p07pwwadtd1qdsft3k.z2.kusto.fabric.microsoft.com
export WORKSPACE_ID='52f07f91-f730-473a-8117-b7bb61ecdcd2'

python3 scripts/bootstrap-fabric.py \
  --capacity-id "$FABRIC_CAPACITY_ID" \
  --workspace-name "$WORKSPACE_NAME" \
  --eventhouse-name "$EVENTHOUSE_NAME" \
  --database-name "$KUSTO_DATABASE" \
  --grafana-principal-id "$GRAFANA_PRINCIPAL_ID" \
  > output/fabric.local.json


  az account get-access-token --resource https://api.fabric.microsoft.com --query expiresOn -o tsv
az account get-access-token --resource https://kusto.kusto.windows.net --query expiresOn -o tsv