targetScope = 'resourceGroup'

param workspaceName string
param location string
param tags object

// Preserve existing settings if another deployment creates the workspace after preflight.
@onlyIfNotExists()
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: workspaceName
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    features: {
      disableLocalAuth: true
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

output workspaceId string = logs.id
