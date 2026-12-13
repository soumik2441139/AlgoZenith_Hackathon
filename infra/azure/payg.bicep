// CodeDNA Phase 4 Revision — Event-Driven Pay-As-You-Go Azure Infrastructure
// - Frontend: Azure Static Web Apps Free (24/7 HTTPS, ₹0/mo)
// - Backend + AI Service: Azure Container Apps Consumption (scale-to-zero, shared free grant)
// - Validation Worker: Dedicated On-Demand Linux VM (pull-based over HTTPS, ZERO Public IP ingress)
// - Budget Alert: Microsoft.Consumption/budgets at ₹450/₹500 (alerts only — NOT a hard spending cap)
// NOTE: Do NOT deploy without explicit operator approval.

@description('Azure region')
param location string = 'centralindia'

@description('On-demand validation worker VM size (Standard_B2ats_v2 for worker-only 530MB peak; Standard_B1ms for extra 2 GiB headroom)')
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

@description('Container image references from verified GHCR CI manifest')
param backendImage string = 'ghcr.io/soumik2441139/codedna-backend:sha-06444466a7f4'
param aiServiceImage string = 'ghcr.io/soumik2441139/codedna-ai-service:sha-06444466a7f4'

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

// 2. Managed Identity for Backend Container App (least-privilege VM start/deallocate/read only)
resource backendIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'codedna-backend-mi'
  location: location
}

// 3. Container Apps Environment (Consumption plan — scale-to-zero)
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

// 4. Private AI Intelligence Service Container App (internal ingress only, single-process, scale-to-zero)
resource aiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'codedna-ai-service'
  location: location
  properties: {
    managedEnvironmentId: acaEnv.id
    configuration: {
      ingress: {
        external: false
        targetPort: 8001
        transport: 'http'
      }
    }
    template: {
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
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1 // Single-process AI budget ledger safety (NOT a spending cap!)
      }
    }
  }
}

// 5. Public Backend API Container App (scale-to-zero, Managed Identity attached)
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
            { name: 'USE_MOCK_AI', value: 'false' }
            { name: 'USE_MOCK_VALIDATION', value: 'false' }
            { name: 'SERVICE_TIMEOUT_SECONDS', value: '150' }
            { name: 'WORKER_IDLE_SHUTDOWN_SECONDS', value: '300' }
            { name: 'WORKER_MAX_DAILY_RUNTIME_SECONDS', value: '7200' }
            { name: 'WORKER_MAX_MONTHLY_RUNTIME_SECONDS', value: '198000' }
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

// 6. Dedicated On-Demand Validation Worker VM (NO Public IP; pulls jobs outbound via worker_agent.py)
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

resource workerVm 'Microsoft.Compute/virtualMachines@2024-03-01' = {
  name: 'codedna-worker-vm'
  location: location
  properties: {
    hardwareProfile: { vmSize: workerVmSize }
    osProfile: {
      computerName: 'codedna-worker'
      adminUsername: adminUsername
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

// Cost Management Alert (alerts only — NOT a hard spending cap!)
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
      Forecast_110: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 110
        thresholdType: 'Forecasted'
        contactEmails: [alertEmail]
      }
    }
  }
}

output frontendHost string = staticWebApp.properties.defaultHostname
output backendFqdn string = backendApp.properties.configuration.ingress.fqdn
output workerVmName string = workerVm.name
output publicIpProvisioned bool = false
