variable "aiops" {
  description = "Opt in to the dedicated AIOps foundation. Set both runtime flags only after Fabric bootstrap and the ingestion grant."
  type = object({
    tenant_id                   = string
    existing_workspace_id       = optional(string, "")
    collector_config_path       = optional(string, "")
    allow_restricted_public_api = optional(bool, false)
    node_count                  = optional(number, 3)
    node_vm_size                = optional(string, "Standard_D4ds_v5")
    zones                       = optional(list(string), ["1", "2", "3"])
  })
  default = null

  validation {
    condition = var.aiops == null ? true : (
      can(regex("^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$", var.aiops.tenant_id)) &&
      !var.create_resource_group && var.resource_group_name == "rg-aiops" && var.location == "australiaeast" &&
      var.environment == "prod" && var.project == "aiops" &&
      !var.deploy_managed_grafana && !var.deploy_fabric_capacity && !var.deploy_event_hubs &&
      var.deploy_aks == var.deploy_collector
    )
    error_message = "AIOps requires an explicit tenant, prod/aiops in existing rg-aiops (australiaeast), no optional services and both runtimes together or neither."
  }

  validation {
    condition = var.aiops == null ? true : (
      var.aiops.existing_workspace_id == "" || can(regex(
        "(?i)^/subscriptions/${var.subscription_id}/resourcegroups/rg-aiops/providers/microsoft\\.operationalinsights/workspaces/[a-z0-9][a-z0-9-]{2,61}[a-z0-9]$",
        var.aiops.existing_workspace_id
      ))
    )
    error_message = "Reuse only a Log Analytics workspace ARM ID in the target subscription and resource group."
  }

  validation {
    condition = var.aiops == null ? true : (
      var.aiops.node_count >= 3 && floor(var.aiops.node_count) == var.aiops.node_count &&
      length(distinct(var.aiops.zones)) == length(var.aiops.zones) &&
      alltrue([for zone in var.aiops.zones : contains(["1", "2", "3"], zone)]) &&
      (!var.deploy_collector || (var.aiops.collector_config_path != "" && var.kusto_database == "AIops"))
    )
    error_message = "Use at least three nodes and unique supported zones. Runtime requires a production collector configuration and the AIops database."
  }
}

locals {
  reuse_workspace    = local.production ? var.aiops.existing_workspace_id != "" : false
  aiops_workspace_id = !local.production ? "" : (local.reuse_workspace ? data.azurerm_log_analytics_workspace.existing[0].id : azurerm_log_analytics_workspace.aiops[0].id)
}

data "azurerm_log_analytics_workspace" "existing" {
  count = local.reuse_workspace ? 1 : 0

  name                = basename(var.aiops.existing_workspace_id)
  resource_group_name = module.foundation.resource_group_name

  lifecycle {
    postcondition {
      condition     = lower(self.id) == lower(var.aiops.existing_workspace_id) && self.location == var.location
      error_message = "The selected workspace must match the approved ID and region."
    }
  }
}

resource "azurerm_log_analytics_workspace" "aiops" {
  count = local.production && !local.reuse_workspace ? 1 : 0

  name                            = "aiops-workspace"
  resource_group_name             = module.foundation.resource_group_name
  location                        = var.location
  sku                             = "PerGB2018"
  retention_in_days               = 30
  local_authentication_enabled    = false
  allow_resource_only_permissions = false
  tags                            = local.tags

  lifecycle {
    prevent_destroy = true
  }
}

resource "azurerm_application_insights" "aiops" {
  count = local.production ? 1 : 0

  name                = "prod-appi-aiops"
  resource_group_name = module.foundation.resource_group_name
  location            = var.location
  workspace_id        = local.aiops_workspace_id
  application_type    = "web"
  tags                = local.tags

  lifecycle {
    prevent_destroy = true
    precondition {
      condition = (
        lower(module.foundation.tenant_id) == lower(var.aiops.tenant_id) &&
        lower(module.foundation.resource_group_id) == lower("/subscriptions/${var.subscription_id}/resourceGroups/rg-aiops") &&
        module.foundation.resource_group_location == var.location
      )
      error_message = "The connected tenant or existing resource group does not match the approved deployment target."
    }
  }
}

output "application_insights_id" {
  description = "Application Insights ARM ID; obtain runtime configuration privately, not via Terraform outputs."
  value       = local.production ? azurerm_application_insights.aiops[0].id : ""
}

output "aiops_collector_helm_values" {
  description = "Non-secret identity values for the collector-only k8s/aiops-collector chart. Write to a private *.local.yaml file; empty unless the AIOps AKS runtime is enabled."
  value = local.production && var.deploy_aks ? yamlencode({
    clusterName = module.aks[0].cluster_name
    kusto = {
      clusterUri = var.kusto_cluster_uri
      database   = var.kusto_database
    }
    workloadIdentity = {
      clientId           = module.foundation.collector_identity_client_id
      tenantId           = module.foundation.tenant_id
      namespace          = module.aks[0].workload_namespace
      serviceAccountName = module.aks[0].collector_service_account
    }
  }) : ""
}
