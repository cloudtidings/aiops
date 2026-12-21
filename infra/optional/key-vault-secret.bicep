targetScope = 'resourceGroup'

param vaultName string
@minLength(1)
@maxLength(127)
param secretName string

@secure()
@minLength(1)
param secretValue string

resource vault 'Microsoft.KeyVault/vaults@2024-11-01' existing = {
  name: vaultName
}

// A concurrent creator must not have its credential replaced.
@onlyIfNotExists()
resource credential 'Microsoft.KeyVault/vaults/secrets@2024-11-01' = {
  parent: vault
  name: secretName
  properties: {
    value: secretValue
  }
}
