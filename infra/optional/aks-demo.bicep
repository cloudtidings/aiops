targetScope = 'resourceGroup'

param location string = resourceGroup().location
param clusterName string = 'demo-aks-observability'

@description('Existing collector managed identity ARM ID, in the monitoring resource group.')
@minLength(1)
param collectorIdentityId string

@description('Runtime Log Analytics workspace ARM ID. Leave empty to omit AKS Container Insights.')
param logAnalyticsWorkspaceId string = ''

@description('Region of the selected Log Analytics workspace, which may differ from the AKS region.')
param logAnalyticsWorkspaceLocation string = ''

@description('Entra object ID receiving Cluster Admin and Cluster User on this cluster only.')
@minLength(36)
@maxLength(36)
param adminPrincipalId string

@allowed(['User', 'Group', 'ServicePrincipal'])
param adminPrincipalType string = 'User'

@description('Optional approved CIDRs allowed to reach the public AKS API server.')
param authorizedIpRanges array = []

param tags object = {
  Project: 'fabric-rti-monitoring'
  Purpose: 'Observability demo'
  ManagedBy: 'Bicep'
}

var enableContainerInsights = !empty(logAnalyticsWorkspaceId)

resource cluster 'Microsoft.ContainerService/managedClusters@2026-07-01' = {
  name: clusterName
  location: location
  tags: tags
  sku: {
    name: 'Base'
    tier: 'Free'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    dnsPrefix: clusterName
    nodeResourceGroup: '${resourceGroup().name}-aks-nodes'
    enableRBAC: true
    disableLocalAccounts: true
    azureMonitorProfile: enableContainerInsights ? {
      containerInsights: {
        enabled: true
        logAnalyticsWorkspaceResourceId: logAnalyticsWorkspaceId
        disablePrometheusMetricsScraping: true
      }
    } : null
    aadProfile: {
      managed: true
      enableAzureRBAC: true
      tenantID: tenant().tenantId
    }
    apiServerAccessProfile: {
      enablePrivateCluster: false
      authorizedIPRanges: authorizedIpRanges
    }
    oidcIssuerProfile: {
      enabled: true
    }
    securityProfile: {
      workloadIdentity: {
        enabled: true
      }
    }
    autoUpgradeProfile: {
      upgradeChannel: 'patch'
      nodeOSUpgradeChannel: 'NodeImage'
    }
    nodeProvisioningProfile: {
      mode: 'Manual'
    }
    agentPoolProfiles: [
      {
        name: 'system'
        mode: 'System'
        type: 'VirtualMachineScaleSets'
        count: 1
        vmSize: 'Standard_D2ds_v5'
        osType: 'Linux'
        osSKU: 'AzureLinux'
        osDiskType: 'Ephemeral'
        osDiskSizeGB: 64
        enableAutoScaling: true
        minCount: 1
        maxCount: 2
        tags: tags
        upgradeSettings: {
          maxSurge: '10%'
        }
      }
    ]
    networkProfile: {
      networkPlugin: 'azure'
      networkPluginMode: 'overlay'
      networkDataplane: 'cilium'
      networkPolicy: 'cilium'
      loadBalancerSku: 'standard'
      outboundType: 'loadBalancer'
    }
  }
}

var containerLogStreams = [ 'Microsoft-ContainerLogV2' ]

resource containerInsightsRule 'Microsoft.Insights/dataCollectionRules@2024-03-11' = if (enableContainerInsights) {
  name: take('MSCI-${logAnalyticsWorkspaceLocation}-${clusterName}', 64)
  location: !empty(logAnalyticsWorkspaceLocation) ? logAnalyticsWorkspaceLocation : fail('Container Insights requires the Log Analytics workspace location.')
  tags: tags
  kind: 'Linux'
  properties: {
    dataSources: {
      extensions: [
        {
          name: 'ContainerInsightsExtension'
          extensionName: 'ContainerInsights'
          streams: containerLogStreams
          extensionSettings: {
            dataCollectionSettings: {
              interval: '1m'
              namespaceFilteringMode: 'Off'
              namespaces: []
              enableContainerLogV2: true
            }
          }
        }
      ]
    }
    destinations: {
      logAnalytics: [
        {
          name: 'workspace'
          workspaceResourceId: logAnalyticsWorkspaceId
        }
      ]
    }
    dataFlows: [
      {
        streams: containerLogStreams
        destinations: [ 'workspace' ]
      }
    ]
  }
}

resource containerInsightsAssociation 'Microsoft.Insights/dataCollectionRuleAssociations@2024-03-11' = if (enableContainerInsights) {
  name: 'ContainerInsightsExtension'
  scope: cluster
  properties: {
    dataCollectionRuleId: containerInsightsRule.id
  }
}

var clusterAdminRoleId = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b1ff04bb-8a4e-4dc4-8eb5-8693973ce19b')
var clusterUserRoleId = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4abbcc35-e782-43d8-92c5-2d3f1bd2253f')

resource clusterAdmin 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(cluster.id, adminPrincipalId, clusterAdminRoleId)
  scope: cluster
  properties: {
    roleDefinitionId: clusterAdminRoleId
    principalId: adminPrincipalId
    principalType: adminPrincipalType
  }
}

resource clusterUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(cluster.id, adminPrincipalId, clusterUserRoleId)
  scope: cluster
  properties: {
    roleDefinitionId: clusterUserRoleId
    principalId: adminPrincipalId
    principalType: adminPrincipalType
  }
}

var identityParts = split(collectorIdentityId, '/')

module collectorFederation '../modules/aks-collector-federation.bicep' = {
  name: '${clusterName}-collector-federation'
  scope: resourceGroup(identityParts[2], identityParts[4])
  params: {
    identityName: last(identityParts)
    credentialName: '${clusterName}-collector'
    issuer: cluster.properties.oidcIssuerProfile.issuerURL
  }
}

output aksClusterName string = cluster.name
output aksNodeResourceGroup string = cluster.properties.nodeResourceGroup
output aksOidcIssuerUrl string = cluster.properties.oidcIssuerProfile.issuerURL
