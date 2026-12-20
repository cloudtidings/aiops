mock_provider "azurerm" {
  override_during = plan

  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000002"
    }
  }

  mock_data "azurerm_resource_group" {
    defaults = {
      id       = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops"
      location = "australiaeast"
    }
  }

  mock_resource "azurerm_log_analytics_workspace" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops/providers/Microsoft.OperationalInsights/workspaces/aiops-workspace"
    }
  }

  mock_data "azurerm_log_analytics_workspace" {
    defaults = {
      id       = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops/providers/Microsoft.OperationalInsights/workspaces/existing-workspace"
      location = "australiaeast"
    }
  }
}

variables {
  subscription_id       = "00000000-0000-0000-0000-000000000001"
  resource_group_name   = "rg-aiops"
  location              = "australiaeast"
  create_resource_group = false
  environment           = "prod"
  project               = "aiops"
  aiops                 = { tenant_id = "00000000-0000-0000-0000-000000000002" }
}

run "foundation_does_not_start_runtime" {
  command = plan

  assert {
    condition = (
      length(module.aks) == 0 && length(module.collector) == 0 &&
      output.grafana_endpoint == "" && output.fabric_capacity_arm_id == "" &&
      azurerm_log_analytics_workspace.aiops[0].name == "aiops-workspace" &&
      !azurerm_log_analytics_workspace.aiops[0].local_authentication_enabled &&
      azurerm_application_insights.aiops[0].workspace_id == azurerm_log_analytics_workspace.aiops[0].id &&
      output.platform_log_analytics_workspace_id == azurerm_application_insights.aiops[0].workspace_id
    )
    error_message = "Bootstrap only the identity and shared Azure Monitor foundation before Fabric."
  }
}

run "reuse_workspace_without_ownership" {
  command = plan

  variables {
    aiops = {
      tenant_id             = "00000000-0000-0000-0000-000000000002"
      existing_workspace_id = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops/providers/Microsoft.OperationalInsights/workspaces/existing-workspace"
    }
  }

  assert {
    condition = (
      length(azurerm_log_analytics_workspace.aiops) == 0 &&
      azurerm_application_insights.aiops[0].workspace_id == var.aiops.existing_workspace_id
    )
    error_message = "Reuse the identified Log Analytics workspace without creating or adopting one."
  }
}

run "reject_mixed_demo_features" {
  command = plan

  variables {
    deploy_managed_grafana = true
  }

  expect_failures = [var.aiops]
}
