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

  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops/providers/Microsoft.ManagedIdentity/userAssignedIdentities/prod-id-collector-aiops"
      client_id    = "00000000-0000-0000-0000-000000000011"
      principal_id = "00000000-0000-0000-0000-000000000012"
    }
  }

  mock_resource "azurerm_container_app_environment" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops/providers/Microsoft.App/managedEnvironments/prod-cae-aiops"
    }
  }

  mock_resource "azurerm_container_app" {
    defaults = {
      ingress = {
        fqdn = "prod-ca-aiops.internal.example.azurecontainerapps.io"
      }
    }
  }

  mock_resource "azurerm_kubernetes_cluster" {
    defaults = {
      id              = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops/providers/Microsoft.ContainerService/managedClusters/prod-aks-aiops"
      oidc_issuer_url = "https://australiaeast.oic.prod-aks.azure.com/00000000-0000-0000-0000-000000000002/00000000-0000-0000-0000-000000000003/"
    }
  }

  mock_resource "azurerm_monitor_data_collection_rule" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-aiops/providers/Microsoft.Insights/dataCollectionRules/containers"
    }
  }
}

variables {
  subscription_id        = "00000000-0000-0000-0000-000000000001"
  resource_group_name    = "rg-aiops"
  location               = "australiaeast"
  create_resource_group  = false
  environment            = "prod"
  project                = "aiops"
  deploy_aks             = true
  deploy_collector       = true
  aks_admin_principal_id = "00000000-0000-0000-0000-000000000021"
  kusto_cluster_uri      = "https://example.kusto.fabric.microsoft.com"
  kusto_database         = "AIops"
  aiops = {
    tenant_id             = "00000000-0000-0000-0000-000000000002"
    collector_config_path = "tests/production-collector.yaml"
  }
}

run "collector_only_aks_values_match_the_production_subject" {
  command = plan

  assert {
    condition = yamldecode(output.aiops_collector_helm_values) == {
      clusterName = "prod-aks-aiops"
      kusto = {
        clusterUri = "https://example.kusto.fabric.microsoft.com"
        database   = "AIops"
      }
      workloadIdentity = {
        clientId           = "00000000-0000-0000-0000-000000000011"
        tenantId           = "00000000-0000-0000-0000-000000000002"
        namespace          = "aiops"
        serviceAccountName = "otel-collector"
      }
    }
    error_message = "Collector-only chart values must match the production federated subject and query URI."
  }

  assert {
    condition = (
      output.aks_helm_values == "" &&
      output.demo_job_name == "" &&
      module.aks[0].workload_namespace == "aiops"
    )
    error_message = "Production must not emit demo chart values or the synthetic job."
  }
}

run "demo_profile_has_no_production_chart_values" {
  command = plan

  variables {
    aiops                 = null
    resource_group_name   = null
    create_resource_group = true
    environment           = "dev"
    project               = "frti"
    location              = "westus3"
    kusto_database        = "observability"
  }

  assert {
    condition     = output.aiops_collector_helm_values == "" && output.aks_helm_values != ""
    error_message = "The demo keeps its own chart values and never emits the production collector values."
  }
}
