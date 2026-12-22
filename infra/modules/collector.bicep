targetScope = 'resourceGroup'

param location string
param tags object
param nameSuffix string
param collectorIdentityId string
param collectorIdentityClientId string
param logAnalyticsWorkspaceName string = ''
param logAnalyticsResourceGroup string = resourceGroup().name
param reuseLogAnalyticsWorkspace bool = true
param platformDcrName string = ''
param reusePlatformDcr bool = false

@minLength(1)
param kustoClusterUri string

@minLength(1)
param kustoDatabase string

param collectorImage string
param emitterImage string
param deployDemoJob bool = true

var collectorName = 'aiops-collector-${nameSuffix}'
var workspaceName = empty(logAnalyticsWorkspaceName) ? 'aiops-platform-${nameSuffix}' : logAnalyticsWorkspaceName
var usePlatformDcr = !empty(platformDcrName)
var createPlatformDcr = usePlatformDcr && !reusePlatformDcr

// The selected workspace can belong to a different resource group.
module logs './log-analytics.bicep' = if (!reuseLogAnalyticsWorkspace) {
  name: 'platform-logs-${nameSuffix}'
  scope: resourceGroup(logAnalyticsResourceGroup)
  params: {
    workspaceName: workspaceName
    location: location
    tags: tags
  }
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: workspaceName
  scope: resourceGroup(logAnalyticsResourceGroup)
}

var workspaceId = reuseLogAnalyticsWorkspace ? workspace.id : logs!.outputs.workspaceId

module createRule './platform-dcr.bicep' = if (createPlatformDcr) {
  name: 'platform-dcr-${nameSuffix}'
  scope: resourceGroup(logAnalyticsResourceGroup)
  params: {
    ruleName: platformDcrName
    workspaceId: workspaceId
    location: createPlatformDcr ? workspace.location : location
    tags: tags
  }
}

resource environment 'Microsoft.App/managedEnvironments@2025-07-01' = {
  name: 'aiops-env-${nameSuffix}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    zoneRedundant: false
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!usePlatformDcr) {
  name: 'platform-logs'
  scope: environment
  properties: {
    workspaceId: workspaceId
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        category: 'ContainerAppConsoleLogs'
        enabled: true
      }
      {
        category: 'ContainerAppSystemLogs'
        enabled: true
      }
    ]
  }
}

resource platformDcr 'Microsoft.Insights/dataCollectionRules@2024-03-11' existing = if (usePlatformDcr) {
  name: platformDcrName
  scope: resourceGroup(logAnalyticsResourceGroup)
}

// Check the actual destination even if the rule appeared after preflight.
var dcrTargets = usePlatformDcr ? (platformDcr!.properties.destinations.?logAnalytics ?? []) : []
var dcrWorkspaceId = length(dcrTargets) == 1 ? (dcrTargets[0].?workspaceResourceId ?? '') : ''
var validDcr = usePlatformDcr
  ? platformDcr!.kind == 'PlatformTelemetry' && dcrWorkspaceId =~ workspaceId
  : false

resource platformLogs 'Microsoft.Insights/dataCollectionRuleAssociations@2024-03-11' = if (usePlatformDcr) {
  name: 'platform-logs'
  scope: environment
  properties: {
    dataCollectionRuleId: validDcr
      ? platformDcr.id
      : fail('Expected a PlatformTelemetry DCR targeting the selected Log Analytics workspace.')
  }
  dependsOn: [ createRule ]
}

resource collector 'Microsoft.App/containerApps@2025-07-01' = {
  name: collectorName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${collectorIdentityId}': {}
    }
  }
  properties: {
    environmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        targetPort: 4318
        transport: 'http'
        allowInsecure: false
        traffic: [
          {
            latestRevision: true
            weight: 100
          }
        ]
      }
    }
    template: {
      containers: [
        {
          name: 'collector'
          image: collectorImage
          args: [
            '--config=env:OTEL_CONFIG'
          ]
          env: [
            {
              name: 'OTEL_CONFIG'
              value: loadTextContent('../../collector/cloud.yaml')
            }
            {
              name: 'KUSTO_CLUSTER_URI'
              value: kustoClusterUri
            }
            {
              name: 'KUSTO_DATABASE'
              value: kustoDatabase
            }
            {
              name: 'AZURE_CLIENT_ID'
              value: collectorIdentityClientId
            }
          ]
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          probes: [
            for probeType in ['Startup', 'Readiness', 'Liveness']: {
              type: probeType
              httpGet: {
                path: '/'
                port: 13133
                scheme: 'HTTP'
              }
              initialDelaySeconds: 10
              periodSeconds: 10
              timeoutSeconds: 3
              failureThreshold: 6
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

module demoJob './demo-job.bicep' = if (deployDemoJob) {
  name: 'synthetic-job'
  params: {
    location: location
    tags: tags
    jobName: 'aiops-synthetic-${nameSuffix}'
    environmentId: environment.id
    collectorEndpoint: 'https://${collector.properties.configuration.ingress.fqdn}'
    emitterImage: emitterImage
  }
}

output collectorAppName string = collector.name
output collectorInternalEndpoint string = 'https://${collector.properties.configuration.ingress.fqdn}'
output demoJobName string = deployDemoJob ? demoJob!.outputs.demoJobName : ''
output collectorEnvironmentId string = environment.id
output platformLogAnalyticsWorkspaceId string = workspaceId
