// CodeDNA Architecture A — Optimized Budget Single-VM Infrastructure (<= ₹500/mo incl. 18% GST)
// Region: centralindia | ZERO Static Public IP (outbound-only Cloudflare Tunnel)
// NOTE: Do NOT deploy without explicit operator approval.

@description('Azure region for all resources')
param location string = 'centralindia'

@description('VM size sized for measured 1.09 GiB idle / ~1.45 GiB peak C++17 compile RAM')
@allowed(['Standard_B1ms', 'Standard_B2s'])
param vmSize string = 'Standard_B1ms'

@description('OS disk SKU (Standard_LRS S4 32GB = ₹156.98/mo ex-GST vs Premium P4 = ₹490.51/mo)')
@allowed(['Standard_LRS', 'StandardSSD_LRS'])
param osDiskType string = 'Standard_LRS'

@description('Admin SSH username')
param adminUsername string = 'azureuser'

@description('SSH public key for private/bastion/console administration (never commit private keys)')
@secure()
param sshPublicKey string

@description('Monthly budget alert amount in INR (alerts only — NOT a hard spending cap)')
param monthlyBudgetInr int = 450

@description('Email address for Azure Cost Management budget alerts')
param alertEmail string

@description('Budget start date (first of month, YYYY-MM-01)')
param budgetStartDate string = '2026-12-01'

@description('Daily auto-shutdown time in HHmm (UTC), e.g., 1730 = 23:00 IST')
param autoShutdownTimeUtc string = '1730'

resource vnet 'Microsoft.Network/virtualNetworks@2023-09-01' = {
  name: 'codedna-budget-vnet'
  location: location
  properties: {
    addressSpace: {
      addressPrefixes: ['10.10.0.0/16']
    }
    subnets: [
      {
        name: 'codedna-app-subnet'
        properties: {
          addressPrefix: '10.10.0.0/24'
          networkSecurityGroup: {
            id: nsg.id
          }
        }
      }
    ]
  }
}

// Strict zero-inbound NSG: all public ingress flows through outbound-only Cloudflare Tunnel.
// Ports 8000 (backend), 8001 (ai-service), 8002 (validation-engine) remain strictly private.
resource nsg 'Microsoft.Network/networkSecurityGroups@2023-09-01' = {
  name: 'codedna-budget-nsg'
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

// NO Public IP attached — eliminates ₹339.09/mo ex-GST (₹400.13/mo incl. GST) 24/7 static PIP charge.
resource nic 'Microsoft.Network/networkInterfaces@2023-09-01' = {
  name: 'codedna-budget-nic'
  location: location
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          privateIPAllocationMethod: 'Dynamic'
          subnet: {
            id: vnet.properties.subnets[0].id
          }
        }
      }
    ]
  }
}

resource vm 'Microsoft.Compute/virtualMachines@2024-03-01' = {
  name: 'codedna-vm-budget'
  location: location
  properties: {
    hardwareProfile: {
      vmSize: vmSize
    }
    osProfile: {
      computerName: 'codedna-vm'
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
        managedDisk: {
          storageAccountType: osDiskType
        }
      }
    }
    networkProfile: {
      networkInterfaces: [
        {
          id: nic.id
        }
      ]
    }
  }
}

// Daily auto-shutdown safety net so forgotten sessions cannot burn monthly compute budget.
resource autoShutdown 'Microsoft.DevTestLab/schedules@2018-09-15' = {
  name: 'shutdown-computevm-${vm.name}'
  location: location
  properties: {
    status: 'Enabled'
    taskType: 'ComputeVmShutdownTask'
    dailyRecurrence: {
      time: autoShutdownTimeUtc
    }
    timeZoneId: 'UTC'
    targetResourceId: vm.id
    notificationSettings: {
      status: 'Disabled'
    }
  }
}

// Cost alert at 80%, 100% of ₹450 planned ceiling, and 111% (₹500 hard target).
// IMPORTANT: Azure Budgets trigger email alerts only; they do NOT stop resources automatically.
resource monthlyBudget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: 'codedna-monthly-budget-inr'
  properties: {
    category: 'Cost'
    amount: monthlyBudgetInr
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: budgetStartDate
    }
    notifications: {
      Actual_80_Pct: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
      Actual_100_Pct: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 100
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
      Forecast_110_Pct: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 110
        thresholdType: 'Forecasted'
        contactEmails: [alertEmail]
      }
    }
  }
}

output vmName string = vm.name
output vmSize string = vm.properties.hardwareProfile.vmSize
output osDiskType string = osDiskType
output publicIpProvisioned bool = false
