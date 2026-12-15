export AZURE_TENANT_ID='0e3a70ba-c59d-43d2-b4d0-91f9cb142532'
export AZURE_SUBSCRIPTION_ID='c291f59f-68e3-4b6c-9081-84af376d50d1'
export RESOURCE_GROUP='rg-aiops-demo'
export LOCATION='australiaeast'
export FOUNDATION_DEPLOYMENT='aiops-foundation'
export RUNTIME_DEPLOYMENT='aiops-runtime'

az login --tenant "$AZURE_TENANT_ID"
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
az account show --query '{subscription:id,tenant:tenantId}' -o table
az bicep version

az group create --name "$RESOURCE_GROUP" --location "$LOCATION"