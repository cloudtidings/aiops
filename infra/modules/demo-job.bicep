targetScope = 'resourceGroup'

param location string = resourceGroup().location
param tags object = {
  project: 'fabric-rti-monitoring'
  purpose: 'observability-demo'
  'managed-by': 'bicep'
}
param jobName string = 'frti-synthetic-${uniqueString(resourceGroup().id)}'

@description('Existing collector environment ARM ID, which can be in the monitoring resource group.')
@minLength(1)
param environmentId string

@description('Internal HTTPS collector endpoint in the shared Container Apps environment.')
@minLength(1)
param collectorEndpoint string

param emitterImage string = 'python:3.15.3-slim'

resource demoJob 'Microsoft.App/jobs@2025-07-01' = {
  name: jobName
  location: location
  tags: tags
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 300
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
    }
    template: {
      containers: [
        {
          name: 'synthetic-telemetry'
          image: emitterImage
          command: [
            'python3'
            '-c'
            loadTextContent('../../demo/emit.py')
          ]
          args: [
            '--endpoint'
            collectorEndpoint
            '--count'
            '60'
            '--interval'
            '1'
          ]
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
        }
      ]
    }
  }
}

output demoJobName string = demoJob.name
