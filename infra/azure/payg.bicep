// CodeDNA Phase 4 Revision — Complete Event-Driven Pay-As-You-Go Azure Infrastructure
// - Frontend: Azure Static Web Apps Free (24/7 HTTPS, ₹0/mo)
// - Backend + AI Service: Azure Container Apps Consumption (scale-to-zero, shared free grant)
// - Durable AI Budget Ledger & Watchdog State: Azure Storage Account (Standard_LRS) + Azure Files mount
// - Independent Runtime Watchdog & Reconciler: Azure Container Apps Scheduled Job (*/5 * * * *)
// - Database: External/Managed PostgreSQL Flexible Server URL via ACA Secret (Months 1–12 student free;
//   see .internal/PAYG_WORKLOAD_COST_MODEL.md for Month-13+ database sustainability blocker!)
// - Validation Worker: Dedicated On-Demand Linux VM (cloud-init bootstrap, pull-based over HTTPS,
//   ZERO Public IP ingress, VM-scoped least-privilege RBAC)
// - Budget Alert: Microsoft.Consumption/budgets at ₹450/₹500 (alerts only — NOT a hard spending cap)
// NOTE: Do NOT deploy without explicit operator approval.

@description('Azure region')
param location string = 'centralindia'

@description('On-demand validation worker VM size (Standard_B2ats_v2 for worker-only; Standard_B1ms for 2 GiB headroom)')
@allowed(['Standard_B2ats_v2', 'Standard_B1ms'])
param workerVmSize string = 'Standard_B2ats_v2'

@description('Worker OS disk SKU (Standard_LRS S4 32GB = ₹156.98/mo ex-GST)')
@allowed(['Standard_LRS', 'StandardSSD_LRS'])
param workerOsDiskType string = 'Standard_LRS'

@description('Admin SSH username for private console/bastion maintenance')
param adminUsername string = 'azureuser'

@secure()
param sshPublicKey string

@description('Email address for Azure Cost Management budget alerts')
param alertEmail string

@description('Budget start date (YYYY-MM-01)')
param budgetStartDate string = '2026-12-01'

@description('Immutable digest-pinned GHCR container images from verified CI release manifest')
param backendImage string = 'ghcr.io/soumik2441139/codedna-backend@sha256:REPLACE_WITH_VERIFIED_DIGEST'
param aiServiceImage string = 'ghcr.io/soumik2441139/codedna-ai-service@sha256:REPLACE_WITH_VERIFIED_DIGEST'
param sandboxImage string = 'ghcr.io/soumik2441139/codedna-sandbox@sha256:REPLACE_WITH_VERIFIED_DIGEST'

@description('Pinned repository URL & commit SHA installed on fresh Azure validation worker VMs (H9)')
param repoUrl string = 'https://github.com/soumik2441139/AlgoZenith_Hackathon.git'
param releaseCommitSha string = 'REPLACE_WITH_VERIFIED_COMMIT_SHA'

@description('AI budget ledger backend: file (single-replica Azure Files default) or postgres (shared DB ledger, H2)')
@allowed(['file', 'postgres'])
param aiBudgetBackend string = 'file'

@description('GHCR credentials for pulling private/rate-limited images')
param registryServer string = 'ghcr.io'
param registryUsername string = 'soumik2441139'
@secure()
param registryPassword string

@description('Managed relational database connection URL (PostgreSQL TLS / Azure SQL)')
@secure()
param databaseUrl string

@description('Shared secret authenticating outbound pull worker to backend internal endpoints')
@secure()
param workerSharedSecret string

@description('Independent reconciler/watchdog bearer token')
@secure()
param workerReconcilerToken string

@description('Globally unique lowercase storage account name for durable AI budget & watchdog state')
param storageAccountName string = 'codednapayg${uniqueString(resourceGroup().id)}'

// Built-in Virtual Machine Contributor role definition ID (scoped ONLY to workerVm below)
var vmContributorRoleId = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '9980e02c-c2be-4d73-94e8-173b1dc7cf3c')

// 1. Azure Static Web Apps Free (24/7 Frontend, free *.azurestaticapps.net TLS)
resource staticWebApp 'Microsoft.Web/staticSites@2023-12-01' = {
  name: 'codedna-frontend-swa'
  location: 'eastasia' // Nearest SWA Free region for India users
  sku: {
    name: 'Free'
    tier: 'Free'
  }
  properties: {}
}

// 2. Managed Identities (least-privilege, scoped strictly to codedna-worker-vm)
resource backendIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'codedna-backend-mi'
  location: location
}

resource watchdogIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'codedna-watchdog-mi'
  location: location
}

// 3. Durable Storage for AI Budget Ledger & Watchdog State across ACA scale-to-zero restarts
resource stateStorage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: take(toLower(storageAccountName), 24)
  location: location
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
  }
}

resource fileServices 'Microsoft.Storage/storageAccounts/fileServices@2023-05-01' = {
  parent: stateStorage
  name: 'default'
}

resource aiBudgetShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: fileServices
  name: 'ai-budget'
  properties: {
    shareQuota: 1
  }
}

resource watchdogStateShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: fileServices
  name: 'watchdog-state'
  properties: {
    shareQuota: 1
  }
}

// 4. Container Apps Environment (Consumption plan — scale-to-zero)
resource acaEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'codedna-payg-env'
  location: location
  properties: {
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
  }
}

resource acaAiBudgetStorage 'Microsoft.App/managedEnvironments/storages@2024-03-01' = {
  parent: acaEnv
  name: 'ai-budget-vol'
  properties: {
    azureFile: {
      accountName: stateStorage.name
      accountKey: stateStorage.listKeys().keys[0].value
      shareName: aiBudgetShare.name
      accessMode: 'ReadWrite'
    }
  }
}

resource acaWatchdogStorage 'Microsoft.App/managedEnvironments/storages@2024-03-01' = {
  parent: acaEnv
  name: 'watchdog-state-vol'
  properties: {
    azureFile: {
      accountName: stateStorage.name
      accountKey: stateStorage.listKeys().keys[0].value
      shareName: watchdogStateShare.name
      accessMode: 'ReadWrite'
    }
  }
}

// 5. Private AI Intelligence Service Container App (internal ingress only, single-process, durable budget ledger)
resource aiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codedna-ai-service'
  location: location
  properties: {
    managedEnvironmentId: acaEnv.id
    configuration: {
      registries: [
        {
          server: registryServer
          username: registryUsername
          passwordSecretRef: 'ghcr-password'
        }
      ]
      secrets: [
        { name: 'ghcr-password', value: registryPassword }
        { name: 'database-url', value: databaseUrl }
      ]
      ingress: {
        external: false
        targetPort: 8001
        transport: 'http'
      }
    }
    template: {
      volumes: [
        {
          name: 'ai-budget'
          storageName: acaAiBudgetStorage.name
          storageType: 'AzureFile'
        }
      ]
      containers: [
        {
          name: 'ai-service'
          image: aiServiceImage
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: [
            { name: 'AI_ENABLED', value: 'false' }
            { name: 'USE_MOCK_AI', value: 'false' }
            { name: 'AI_BUDGET_BACKEND', value: aiBudgetBackend }
            { name: 'AI_BUDGET_DATABASE_URL', secretRef: 'database-url' }
            { name: 'AI_BUDGET_STATE_PATH', value: '/var/lib/codedna-ai/budget_state.json' }
          ]
          volumeMounts: [
            {
              volumeName: 'ai-budget'
              mountPath: '/var/lib/codedna-ai'
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1 // Single-process AI budget ledger safety
      }
    }
  }
}

// 6. Public Backend API Container App (scale-to-zero, Managed Identity, PAYG_MODE=true fail-closed)
resource backendApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codedna-backend'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${backendIdentity.id}': {}
    }
  }
  properties: {
    managedEnvironmentId: acaEnv.id
    configuration: {
      registries: [
        {
          server: registryServer
          username: registryUsername
          passwordSecretRef: 'ghcr-password'
        }
      ]
      secrets: [
        { name: 'ghcr-password', value: registryPassword }
        { name: 'database-url', value: databaseUrl }
        { name: 'worker-shared-secret', value: workerSharedSecret }
        { name: 'worker-reconciler-token', value: workerReconcilerToken }
      ]
      ingress: {
        external: true
        targetPort: 8000
        transport: 'http'
      }
    }
    template: {
      containers: [
        {
          name: 'backend'
          image: backendImage
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: [
            { name: 'PAYG_MODE', value: 'true' }
            { name: 'USE_MOCK_AI', value: 'false' }
            { name: 'USE_MOCK_VALIDATION', value: 'false' }
            { name: 'COOKIE_SECURE', value: 'true' }
            { name: 'CODEDNA_ENVIRONMENT', value: 'production' }
            { name: 'ALLOW_ANONYMOUS_DEMO', value: 'false' }
            { name: 'EMAIL_VERIFICATION_REQUIRED', value: 'true' }
            { name: 'AI_SERVICE_URL', value: 'http://${aiApp.properties.configuration.ingress.fqdn}' }
            { name: 'CORS_ORIGINS', value: 'https://${staticWebApp.properties.defaultHostname}' }
            { name: 'DATABASE_URL', secretRef: 'database-url' }
            { name: 'WORKER_SHARED_SECRET', secretRef: 'worker-shared-secret' }
            { name: 'WORKER_RECONCILER_TOKEN', secretRef: 'worker-reconciler-token' }
            { name: 'AZURE_SUBSCRIPTION_ID', value: subscription().subscriptionId }
            { name: 'AZURE_RESOURCE_GROUP', value: resourceGroup().name }
            { name: 'AZURE_WORKER_VM_NAME', value: 'codedna-worker-vm' }
            { name: 'AZURE_MANAGED_IDENTITY_CLIENT_ID', value: backendIdentity.properties.clientId }
            { name: 'SERVICE_TIMEOUT_SECONDS', value: '150' }
            { name: 'WORKER_IDLE_SHUTDOWN_SECONDS', value: '300' }
            { name: 'WORKER_MAX_DAILY_RUNTIME_SECONDS', value: '7200' }
            { name: 'WORKER_MAX_MONTHLY_RUNTIME_SECONDS', value: '198000' }
            { name: 'WORKER_MAX_CONTINUOUS_RUNTIME_SECONDS', value: '3600' }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
      }
    }
  }
}

// 7. Dedicated On-Demand Validation Worker VM (NO Public IP; pulls jobs outbound via worker_agent.py)
// NOTE: On new Azure VNets where Default Outbound Access is retired, verify outbound HTTPS reachability
// in staging before cutover (NAT Gateway costs ~₹3,876/mo incl. GST and breaks the ₹500 ceiling).
resource workerNsg 'Microsoft.Network/networkSecurityGroups@2023-09-01' = {
  name: 'codedna-worker-nsg'
  location: location
  properties: {
    securityRules: [
      {
        name: 'DenyAllInboundInternet'
        properties: {
          priority: 4000
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
    ]
  }
}

resource workerVnet 'Microsoft.Network/virtualNetworks@2023-09-01' = {
  name: 'codedna-worker-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: ['10.20.0.0/16'] }
    subnets: [
      {
        name: 'codedna-worker-subnet'
        properties: {
          addressPrefix: '10.20.0.0/24'
          networkSecurityGroup: { id: workerNsg.id }
        }
      }
    ]
  }
}

resource workerNic 'Microsoft.Network/networkInterfaces@2023-09-01' = {
  name: 'codedna-worker-nic'
  location: location
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          privateIPAllocationMethod: 'Dynamic'
          subnet: { id: workerVnet.properties.subnets[0].id }
        }
      }
    ]
  }
}

var workerCloudInit = '''#cloud-config
package_update: true
packages:
  - docker.io
  - git
  - curl
  - python3-venv
  - python3-pip
write_files:
  - path: /opt/codedna/worker.env
    permissions: '0600'
    content: |
      CODEDNA_BACKEND_URL=https://${backendApp.properties.configuration.ingress.fqdn}
      CODEDNA_LOCAL_ENGINE_URL=http://127.0.0.1:8002
      CODEDNA_EXECUTION_PROVIDER=docker
      CODEDNA_PRODUCT_WALL_SECONDS=120
      CODEDNA_SANDBOX_IMAGE=${sandboxImage}
      CODEDNA_REPO_URL=${repoUrl}
      CODEDNA_RELEASE_SHA=${releaseCommitSha}
      WORKER_SHARED_SECRET=${workerSharedSecret}
runcmd:
  - systemctl enable --now docker
  - usermod -aG docker ${adminUsername}
  - mkdir -p /opt/codedna
  - git clone --no-checkout "${repoUrl}" /opt/codedna/repo
  - git -C /opt/codedna/repo fetch --depth 1 origin "${releaseCommitSha}"
  - git -C /opt/codedna/repo checkout --force "${releaseCommitSha}"
  - chmod +x /opt/codedna/repo/scripts/bootstrap_azure_worker.sh
  - /opt/codedna/repo/scripts/bootstrap_azure_worker.sh
'''

resource workerVm 'Microsoft.Compute/virtualMachines@2024-03-01' = {
  name: 'codedna-worker-vm'
  location: location
  properties: {
    hardwareProfile: { vmSize: workerVmSize }
    osProfile: {
      computerName: 'codedna-worker'
      adminUsername: adminUsername
      customData: base64(workerCloudInit)
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: {
          publicKeys: [
            {
              path: '/home/${adminUsername}/.ssh/authorized_keys'
              keyData: sshPublicKey
            }
          ]
        }
      }
    }
    storageProfile: {
      imageReference: {
        publisher: 'Canonical'
        offer: 'ubuntu-24_04-lts'
        sku: 'server'
        version: 'latest'
      }
      osDisk: {
        createOption: 'FromImage'
        diskSizeGB: 32
        managedDisk: { storageAccountType: workerOsDiskType }
      }
    }
    networkProfile: {
      networkInterfaces: [{ id: workerNic.id }]
    }
  }
}

// 8. Least-Privilege RBAC: Scope VM start/deallocate/read STRICTLY to codedna-worker-vm (not RG/subscription)
resource backendVmRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(workerVm.id, backendIdentity.id, vmContributorRoleId)
  scope: workerVm
  properties: {
    roleDefinitionId: vmContributorRoleId
    principalId: backendIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource watchdogVmRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(workerVm.id, watchdogIdentity.id, vmContributorRoleId)
  scope: workerVm
  properties: {
    roleDefinitionId: vmContributorRoleId
    principalId: watchdogIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// 9. Independent Event-Driven Reconciler & Runtime Watchdog (ACA Scheduled Job, every 5 min)
// Runs even when codedna-backend has scaled to 0; independently deallocates orphaned VM if backend is down.
resource watchdogJob 'Microsoft.App/jobs@2024-03-01' = {
  name: 'codedna-worker-watchdog'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${watchdogIdentity.id}': {}
    }
  }
  properties: {
    environmentId: acaEnv.id
    configuration: {
      registries: [
        {
          server: registryServer
          username: registryUsername
          passwordSecretRef: 'ghcr-password'
        }
      ]
      secrets: [
        { name: 'ghcr-password', value: registryPassword }
        { name: 'worker-reconciler-token', value: workerReconcilerToken }
      ]
      triggerType: 'Schedule'
      replicaTimeout: 120
      replicaRetryLimit: 1
      scheduleTriggerConfig: {
        cronExpression: '*/5 * * * *'
        parallelism: 1
        replicaCompletionCount: 1
      }
    }
    template: {
      volumes: [
        {
          name: 'watchdog-state'
          storageName: acaWatchdogStorage.name
          storageType: 'AzureFile'
        }
      ]
      containers: [
        {
          name: 'watchdog'
          image: backendImage
          command: ['python', 'scripts/worker_watchdog.py']
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: [
            { name: 'CODEDNA_BACKEND_URL', value: 'https://${backendApp.properties.configuration.ingress.fqdn}' }
            { name: 'WORKER_RECONCILER_TOKEN', secretRef: 'worker-reconciler-token' }
            { name: 'AZURE_SUBSCRIPTION_ID', value: subscription().subscriptionId }
            { name: 'AZURE_RESOURCE_GROUP', value: resourceGroup().name }
            { name: 'AZURE_WORKER_VM_NAME', value: workerVm.name }
            { name: 'AZURE_MANAGED_IDENTITY_CLIENT_ID', value: watchdogIdentity.properties.clientId }
            { name: 'WATCHDOG_MAX_ORPHAN_SECONDS', value: '3600' }
            { name: 'WATCHDOG_STATE_FILE', value: '/var/lib/codedna-watchdog/state.json' }
          ]
          volumeMounts: [
            {
              volumeName: 'watchdog-state'
              mountPath: '/var/lib/codedna-watchdog'
            }
          ]
        }
      ]
    }
  }
}

// 10. Cost Management Alert (alerts only — NOT a hard spending cap!)
resource monthlyBudget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: 'codedna-payg-budget-inr'
  properties: {
    category: 'Cost'
    amount: 450
    timeGrain: 'Monthly'
    timePeriod: { startDate: budgetStartDate }
    notifications: {
      Actual_80: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
      Actual_100: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 100
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
      Actual_110: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 110
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
    }
  }
}

output frontendUrl string = 'https://${staticWebApp.properties.defaultHostname}'
output backendUrl string = 'https://${backendApp.properties.configuration.ingress.fqdn}'
output backendIdentityClientId string = backendIdentity.properties.clientId
output watchdogIdentityClientId string = watchdogIdentity.properties.clientId
output workerVmId string = workerVm.id
