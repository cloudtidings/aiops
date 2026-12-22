targetScope = 'resourceGroup'

@minLength(1)
param ruleName string
param workspaceId string
param location string
param tags object

var streams = [
  'microsoft.app/managedenvironments:Logs-ContainerAppConsoleLogs'
  'microsoft.app/managedenvironments:Logs-ContainerAppSystemLogs'
]

@onlyIfNotExists()
resource rule 'Microsoft.Insights/dataCollectionRules@2024-03-11' = {
  name: ruleName
  location: location
  tags: tags
  kind: 'PlatformTelemetry'
  properties: {
    dataSources: {
      platformTelemetry: [
        {
          name: 'containerApps'
          streams: streams
        }
      ]
    }
    destinations: {
      logAnalytics: [
        {
          name: 'workspace'
          workspaceResourceId: workspaceId
        }
      ]
    }
    dataFlows: [
      {
        streams: streams
        destinations: [ 'workspace' ]
      }
    ]
  }
}
