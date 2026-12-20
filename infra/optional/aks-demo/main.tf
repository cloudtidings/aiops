terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  backend "local" {}
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "5.12.0"
    }
  }
}

variable "settings" {
  description = "Demo cluster inputs; the monitoring identity and demo resource group already exist."
  type = object({
    subscription_id       = string
    tenant_id             = string
    resource_group_name   = string
    location              = string
    collector_identity_id = string
    admin_principal_id    = string
    admin_principal_type  = string
    environment           = string
    project               = string
    authorized_ip_ranges  = list(string)
  })
  validation {
    condition     = contains(["User", "Group", "ServicePrincipal"], var.settings.admin_principal_type)
    error_message = "Supply the actual AKS administrator principal type."
  }
}

provider "azurerm" {
  subscription_id                 = var.settings.subscription_id
  tenant_id                       = var.settings.tenant_id
  resource_provider_registrations = "none"
  storage_use_azuread             = true
  features {}
}

module "aks" {
  source = "../../terraform/modules/aks"

  subscription_id       = var.settings.subscription_id
  tenant_id             = var.settings.tenant_id
  resource_group_name   = var.settings.resource_group_name
  location              = var.settings.location
  collector_identity_id = var.settings.collector_identity_id
  admin_principal_id    = var.settings.admin_principal_id
  admin_principal_type  = var.settings.admin_principal_type
  environment           = var.settings.environment
  project               = var.settings.project
  authorized_ip_ranges  = var.settings.authorized_ip_ranges
  kubernetes_version    = null
  node_count            = 1
  node_os_disk_type     = "Ephemeral"
  node_vm_size          = "Standard_D2ds_v5"
  tags = {
    Project   = "fabric-rti-monitoring"
    Purpose   = "Observability demo"
    ManagedBy = "Terraform"
  }
}

output "cluster_name" {
  description = "Demo cluster used by the setup script."
  value       = module.aks.cluster_name
}
