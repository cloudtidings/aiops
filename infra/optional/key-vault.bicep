targetScope = 'resourceGroup'

@minLength(3)
@maxLength(24)
param vaultName string
param location string
param deploymentAppId string
param vnetId string
param subnetName string
param endpointLocation string

@description('Existing private DNS zone linked to this VNet. Leave empty to create the zone and link here.')
param existingZoneId string = ''

var tags = {
  project: 'fabric-rti-monitoring'
  purpose: 'private-deployment-vault'
  'managed-by': 'bicep'
}
var createDns = empty(existingZoneId)

@onlyIfNotExists()
resource vault 'Microsoft.KeyVault/vaults@2024-11-01' = {
  name: vaultName
  location: location
  tags: union(tags, { deploymentAppId: deploymentAppId })
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 90
    enablePurgeProtection: true
    publicNetworkAccess: 'Disabled'
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'None'
    }
  }
}

@onlyIfNotExists()
resource endpoint 'Microsoft.Network/privateEndpoints@2024-05-01' = {
  name: 'pe-${vaultName}'
  location: endpointLocation
  tags: tags
  properties: {
    subnet: {
      id: '${vnetId}/subnets/${subnetName}'
    }
    privateLinkServiceConnections: [
      {
        name: vaultName
        properties: {
          privateLinkServiceId: vault.id
          groupIds: [ 'vault' ]
        }
      }
    ]
  }
}

@onlyIfNotExists()
resource zone 'Microsoft.Network/privateDnsZones@2024-06-01' = if (createDns) {
  name: 'privatelink.vaultcore.azure.net'
  location: 'global'
  tags: tags
}

@onlyIfNotExists()
resource link 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = if (createDns) {
  parent: zone
  name: 'vault-${uniqueString(toLower(vnetId))}'
  location: 'global'
  tags: tags
  properties: {
    virtualNetwork: {
      id: vnetId
    }
    registrationEnabled: false
  }
}

@onlyIfNotExists()
resource zoneGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = {
  parent: endpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'vault'
        properties: {
          privateDnsZoneId: createDns ? zone!.id : existingZoneId
        }
      }
    ]
  }
  dependsOn: [ link ]
}
