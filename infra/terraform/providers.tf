provider "azurerm" {
  subscription_id                 = var.subscription_id
  tenant_id                       = local.production ? var.aiops.tenant_id : null
  resource_provider_registrations = "none"
  storage_use_azuread             = true

  features {}
}
