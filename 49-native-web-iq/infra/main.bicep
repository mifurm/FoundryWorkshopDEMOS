targetScope = 'resourceGroup'

param location string = 'eastus2'
@description('Presenter object ID; ARM Reader access does not grant Web IQ runtime access.')
param principalId string
param accountName string = 'webiq-workshop-${uniqueString(resourceGroup().id)}'

var securityTags = {
  SecurityControl: 'Ignore'
  SecurityExemption: 'StorageAccountKeyAccess'
}

// ARM and the official CLI guide expose this provider before Bicep ships its types.
#disable-next-line BCP081
resource account 'Microsoft.WebIQ/accounts@2026-06-01-preview' = {
  tags: securityTags
  name: accountName
  location: 'global'
  kind: 'WebIQ.Grounding'
  sku: {
    name: 'G3'
  }
  properties: {
    statisticsEnabled: false
  }
}

var readerRoleId = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'acdd72a7-3385-48ef-bd42-f606fba81ae7')
resource presenterRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(account.id, principalId, readerRoleId)
  scope: account
  properties: {
    roleDefinitionId: readerRoleId
    principalId: principalId
    principalType: 'User'
  }
}

output endpoint string = 'https://api.microsoft.ai/v3/'
output webIqResourceId string = account.id
output workshopLocation string = location
