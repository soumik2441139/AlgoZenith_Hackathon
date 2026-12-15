// Disposable hybrid staging stack. Deploy only to a new, explicitly approved resource group.
// The existing payg.bicep remains the independent Docker/VM baseline.
targetScope = 'resourceGroup'

param location string = 'centralindia'
param enableLogAnalytics bool = false
param frontendImage string
param backendImage string
param aiServiceImage string
param modalConsumerImage string
@secure()
param registryPassword string
param registryUsername string = 'soumik2441139'
@secure()
param databaseUrl string
@secure()
param workerSharedSecret string
@secure()
param workerReconcilerToken string
@secure()
param qstashToken string
@secure()
param qstashCurrentSigningKey string
@secure()
param qstashNextSigningKey string
@secure()
param modalTokenId string
@secure()
param modalTokenSecret string
@secure()
param sentryDsn string = ''
param sandboxImage string
param modalMonthlyUsd string = '0.50'


var registry = [
  { server: 'ghcr.io', username: registryUsername, passwordSecretRef: 'ghcr-password' }
]
var registrySecret = { name: 'ghcr-password', value: registryPassword }

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = if (enableLogAnalytics) {
  name: 'codedna-staging-logs'
  location: location
  properties: {
    retentionInDays: 30
    sku: { name: 'PerGB2018' }
    workspaceCapping: { dailyQuotaGb: 1 }
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'codedna-staging-env'
  location: location
  properties: {
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    appLogsConfiguration: enableLogAnalytics ? {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace!.properties.customerId
        sharedKey: workspace!.listKeys().primarySharedKey
      }
    } : { destination: 'none' }
  }
}

resource backendIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'codedna-staging-backend-mi'
  location: location
}

resource ai 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codedna-staging-ai'
  location: location
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      registries: registry
      secrets: [registrySecret, { name: 'database-url', value: databaseUrl }]
      ingress: { external: false, targetPort: 8001, transport: 'http' }
    }
    template: {
      containers: [{
        name: 'ai-service'
        image: aiServiceImage
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        env: [
          { name: 'AI_ENABLED', value: 'false' }
          { name: 'USE_MOCK_AI', value: 'false' }
          { name: 'AI_BUDGET_BACKEND', value: 'postgres' }
          { name: 'AI_BUDGET_DATABASE_URL', secretRef: 'database-url' }
        ]
      }]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

resource backend 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codedna-staging-backend'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${backendIdentity.id}': {} }
  }
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      registries: registry
      secrets: [
        registrySecret
        { name: 'database-url', value: databaseUrl }
        { name: 'worker-secret', value: workerSharedSecret }
        { name: 'reconciler-token', value: workerReconcilerToken }
        { name: 'qstash-token', value: qstashToken }
        { name: 'qstash-current', value: qstashCurrentSigningKey }
        { name: 'qstash-next', value: qstashNextSigningKey }
        { name: 'sentry-dsn', value: sentryDsn }
      ]
      ingress: { external: false, targetPort: 8000, transport: 'http' }
    }
    template: {
      containers: [{
        name: 'backend'
        image: backendImage
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        env: [
          { name: 'PAYG_MODE', value: 'true' }
          { name: 'CODEDNA_EXECUTION_PROVIDER', value: 'modal' }
          { name: 'MODAL_CONSUMER_TRIGGER_MODE', value: 'azure_aca_job' }
          { name: 'AZURE_MODAL_CONSUMER_JOB_NAME', value: 'codedna-modal-consumer' }
          { name: 'AZURE_SUBSCRIPTION_ID', value: subscription().subscriptionId }
          { name: 'AZURE_RESOURCE_GROUP', value: resourceGroup().name }
          { name: 'AZURE_MANAGED_IDENTITY_CLIENT_ID', value: backendIdentity.properties.clientId }
          { name: 'DATABASE_URL', secretRef: 'database-url' }
          { name: 'DB_USE_NULL_POOL', value: 'true' }
          { name: 'AI_SERVICE_URL', value: 'http://${ai.properties.configuration.ingress.fqdn}' }
          { name: 'WORKER_SHARED_SECRET', secretRef: 'worker-secret' }
          { name: 'WORKER_RECONCILER_TOKEN', secretRef: 'reconciler-token' }
          { name: 'QSTASH_ENABLED', value: 'true' }
          { name: 'QSTASH_TOKEN', secretRef: 'qstash-token' }
          { name: 'QSTASH_CURRENT_SIGNING_KEY', secretRef: 'qstash-current' }
          { name: 'QSTASH_NEXT_SIGNING_KEY', secretRef: 'qstash-next' }
          { name: 'QSTASH_DISPATCH_URL', value: 'https://codedna-staging-frontend.${environment.properties.defaultDomain}/api/v1/internal/qstash/dispatch' }
          { name: 'QSTASH_PUBLISH_LEASE_SECONDS', value: '30' }
          { name: 'SENTRY_DSN', secretRef: 'sentry-dsn' }
          { name: 'SENTRY_ENVIRONMENT', value: 'staging' }
          { name: 'COOKIE_SECURE', value: 'true' }
          { name: 'CORS_ORIGINS', value: 'https://codedna-staging-frontend.${environment.properties.defaultDomain}' }
          { name: 'USE_MOCK_AI', value: 'false' }
          { name: 'USE_MOCK_VALIDATION', value: 'false' }
          { name: 'SERVICE_TIMEOUT_SECONDS', value: '150' }
        ]
      }]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

resource frontend 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codedna-staging-frontend'
  location: location
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      registries: registry
      secrets: [registrySecret]
      ingress: { external: true, targetPort: 80, transport: 'http' }
    }
    template: {
      containers: [{
        name: 'frontend'
        image: frontendImage
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        env: [{ name: 'BACKEND_UPSTREAM', value: 'https://${backend.properties.configuration.ingress.fqdn}' }]
      }]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

resource consumer 'Microsoft.App/jobs@2024-03-01' = {
  name: 'codedna-modal-consumer'
  location: location
  properties: {
    environmentId: environment.id
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 600
      replicaRetryLimit: 1
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: registry
      secrets: [
        registrySecret
        { name: 'worker-secret', value: workerSharedSecret }
        { name: 'database-url', value: databaseUrl }
        { name: 'modal-id', value: modalTokenId }
        { name: 'modal-secret', value: modalTokenSecret }
      ]
    }
    template: {
      containers: [{
        name: 'consumer'
        image: modalConsumerImage
        resources: { cpu: json('0.5'), memory: '1Gi' }
        env: [
          { name: 'CODEDNA_BACKEND_URL', value: 'https://${backend.properties.configuration.ingress.fqdn}' }
          { name: 'WORKER_SHARED_SECRET', secretRef: 'worker-secret' }
          { name: 'CODEDNA_MODAL_SPEND_DATABASE_URL', secretRef: 'database-url' }
          { name: 'MODAL_TOKEN_ID', secretRef: 'modal-id' }
          { name: 'MODAL_TOKEN_SECRET', secretRef: 'modal-secret' }
          { name: 'CODEDNA_MODAL_APP_NAME', value: 'codedna-sandbox' }
          { name: 'CODEDNA_MODAL_SANDBOX_IMAGE', value: sandboxImage }
          { name: 'CODEDNA_MODAL_REQUIRE_DIGEST', value: 'true' }
          { name: 'CODEDNA_MODAL_MAX_MONTHLY_USD', value: modalMonthlyUsd }
        ]
      }]
    }
  }
}

// The backend can start only this job; job start can use its configured secrets.
resource jobStartRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(resourceGroup().id, 'codedna-modal-consumer-start')
  scope: resourceGroup()
  properties: {
    roleName: 'CodeDNA Modal consumer start'
    type: 'CustomRole'
    description: 'Read and start the dedicated CodeDNA Modal consumer job only.'
    permissions: [{ actions: ['Microsoft.App/jobs/read', 'Microsoft.App/jobs/start/action'], notActions: [] }]
    assignableScopes: [resourceGroup().id]
  }
}
resource backendJobStart 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(consumer.id, backendIdentity.id, jobStartRole.id)
  scope: consumer
  properties: {
    roleDefinitionId: jobStartRole.id
    principalId: backendIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource watchdog 'Microsoft.App/jobs@2024-03-01' = {
  name: 'codedna-staging-watchdog'
  location: location
  properties: {
    environmentId: environment.id
    configuration: {
      triggerType: 'Schedule'
      replicaTimeout: 120
      replicaRetryLimit: 1
      scheduleTriggerConfig: { cronExpression: '*/5 * * * *', parallelism: 1, replicaCompletionCount: 1 }
      registries: registry
      secrets: [registrySecret, { name: 'reconciler-token', value: workerReconcilerToken }]
    }
    template: {
      containers: [{
        name: 'watchdog'
        image: backendImage
        command: ['python', 'scripts/worker_watchdog.py']
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        env: [
          { name: 'CODEDNA_BACKEND_URL', value: 'https://${backend.properties.configuration.ingress.fqdn}' }
          { name: 'WORKER_RECONCILER_TOKEN', secretRef: 'reconciler-token' }
        ]
      }]
    }
  }
}

output frontendUrl string = 'https://${frontend.properties.configuration.ingress.fqdn}'
output backendUrl string = 'https://${backend.properties.configuration.ingress.fqdn}'
output consumerJobId string = consumer.id
