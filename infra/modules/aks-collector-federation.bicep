targetScope = 'resourceGroup'

param identityName string
param credentialName string
param issuer string

resource collectorIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: identityName
}

resource credential 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = {
  parent: collectorIdentity
  name: credentialName
  properties: {
    issuer: issuer
    subject: 'system:serviceaccount:otel-demo:otel-collector'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}
