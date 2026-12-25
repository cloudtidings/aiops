"""Exercise the live preflight against read-only ARM, Fabric and CLI fakes."""

from contextlib import redirect_stderr, redirect_stdout
import base64
import importlib
import io
import json
import os
from pathlib import Path
import ssl
import sys
import unittest
from unittest.mock import Mock, patch
import urllib.error

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    azure = importlib.import_module("azure_deployment")
    check = azure.load_script("check-deployment-permissions")

SUB = "00000000-0000-0000-0000-000000000001"
TENANT = "00000000-0000-0000-0000-000000000002"
APP = "00000000-0000-0000-0000-000000000003"
ADMIN = "00000000-0000-0000-0000-000000000004"
SP = "00000000-0000-0000-0000-000000000005"
CAPACITY = "00000000-0000-0000-0000-000000000006"
WORKSPACE = "00000000-0000-0000-0000-000000000007"
IDENTITY = "00000000-0000-0000-0000-000000000008"
CONNECTION = "00000000-0000-0000-0000-000000000009"
CONNECTION_ROLE = "00000000-0000-0000-0000-00000000000a"
ROOT = f"/subscriptions/{SUB}"
DEMO = ROOT + "/resourceGroups/demo"
CLUSTER = DEMO + "/providers/Microsoft.ContainerService/managedClusters/demo-aks-observability"
SRE_AGENT = ROOT + "/resourceGroups/monitoring/providers/Microsoft.App/agents/sre-custom"
AKS_ROLES = {"b1ff04bb-8a4e-4dc4-8eb5-8693973ce19b", "4abbcc35-e782-43d8-92c5-2d3f1bd2253f"}
CONTRIBUTOR = "b24988ac-6180-42a0-ab88-20f7382dd24c"
DEMO_GRANT = {"principalId": SP, "scope": DEMO,
              "roleDefinitionId": ROOT + "/providers/Microsoft.Authorization/roleDefinitions/" + CONTRIBUTOR}
SOURCE_GROUP = ROOT + "/resourceGroups/logs"
SOURCE = SOURCE_GROUP + "/providers/Microsoft.OperationalInsights/workspaces/source"
CREATOR = ROOT + "/providers/Microsoft.Authorization/roleDefinitions/" + APP
READER = "acdd72a7-3385-48ef-bd42-f606fba81ae7"
RULE_PATH = "/providers/Microsoft.Insights/dataCollectionRules/platform"
RULE_WRITE = "Microsoft.Insights/dataCollectionRules/write"
PLATFORM = dict(LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source", PLATFORM_DCR_NAME="platform")
CONNECTORS = "/connections/supportedConnectionTypes?showAllCreationMethods=true"
WS = {"id": WORKSPACE, "displayName": "Monitoring", "capacityId": CAPACITY}
GRANTS = [{"principal": {"id": SP, "type": "ServicePrincipal"}, "role": "Contributor"},
          {"principal": {"id": ADMIN, "type": "User"}, "role": "Admin"}]


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(AZURE_TENANT_ID=TENANT, AZURE_SUBSCRIPTION_ID=SUB, AZURE_DEPLOYMENT_APP_ID=APP,
                        RESOURCE_GROUP="monitoring", DEMO_RESOURCE_GROUP="demo", FABRIC_CAPACITY_ID=CAPACITY,
                        ENABLE_AKS_CONTAINER_INSIGHTS="true", AKS_CLUSTER="demo-aks-observability",
                        FABRIC_ADMIN_PRINCIPAL_ID=ADMIN, FABRIC_ADMIN_PRINCIPAL_TYPE="User",
                        WORKSPACE_NAME="Monitoring", KUSTO_DATABASE="Telemetry", EVENTHOUSE_NAME="Test")
        for flag in ("DEPLOY_GRAFANA", "DEPLOY_KEY_VAULT", "ENABLE_AKS", "ENABLE_EVENT_HUBS", "ENABLE_RUM",
                     "ENABLE_SRE_AGENT", "ENABLE_SRE_GRANTS", "ENABLE_OPS_AGENT", "ENABLE_APPS", "RUN_DEMO", "ENABLE_AZMON_IDENTITY",
                     "ENABLE_AZMON_CONNECTION", "ENABLE_AZMON_CATALOG"):
            self.env[flag] = "false"
        self.permissions = [{"actions": ["*"], "notActions": ["Microsoft.Authorization/*/Write"]}]
        self.providers = ["Microsoft.ManagedIdentity", "Microsoft.App"]
        self.registrations = dict.fromkeys(self.providers, "Registered")
        self.provider_reads = []
        self.new_group = False
        self.new_demo = False
        self.demo_grants = [DEMO_GRANT]
        self.cluster = {"id": CLUSTER, "properties": {
            "aadProfile": {"enableAzureRBAC": True, "tenantID": TENANT},
            "powerState": {"code": "Running"}, "provisioningState": "Succeeded",
        }}
        self.cluster_permissions = None
        self.sre_permissions = None
        self.aks_grants = []
        self.resources = []
        self.caller_type = "servicePrincipal"
        self.active_tenant = TENANT
        self.workspace = dict(WS)
        self.log_group = {"id": SOURCE_GROUP}
        self.log_workspace = {"id": SOURCE, "properties": {"customerId": WORKSPACE}}
        self.rules = {}
        self.connection = {"id": CONNECTION, "myRole": "User",
                           "credentialDetails": {"credentialType": "WorkspaceIdentity"},
                           "connectionDetails": {"type": "AzureMonitorMirroredCatalog", "path": WORKSPACE + ";endpoint"}}
        self.source_roles = set()
        self.role_principal = IDENTITY
        self.pages = {"/workspaces": [WS], f"/workspaces/{WORKSPACE}/roleAssignments": GRANTS,
                      f"/workspaces/{WORKSPACE}/kqlDatabases": [], "/connections": [],
                      CONNECTORS: [{"type": "AzureMonitorMirroredCatalog",
                                    "supportedCredentialTypes": ["ServicePrincipal", "WorkspaceIdentity"],
                                    "creationMethods": [{"name": "Contents", "parameters": [
                                        {"name": "workspaceId", "dataType": "Text", "required": True}]}]}]}
        self.client = Mock(spec=azure.bootstrap.FabricClient)
        self.client.list_all.side_effect = self.pages.__getitem__
        self.client.request.side_effect = self.fabric_get
        self.cli_calls = []

    def cli(self, *args, profile=None):
        self.cli_calls.append((args, profile))
        if args[0] == "ad":
            self.assertNotIn("--subscription", args)
        elif args[0] == "role":
            self.assertEqual(args[args.index("--subscription") + 1], SUB)
        if args[:2] == ("account", "show"):
            user = {"type": "user"} if profile in ("reader", "ops", "other-tenant") else {"type": self.caller_type, "name": APP}
            tenant = APP if profile == "other-tenant" else TENANT
            if not profile and "--subscription" not in args:
                tenant = self.active_tenant
            return {"tenantId": tenant, "id": SUB, "user": user, "environmentName": "AzureCloud"}
        if args[:3] == ("ad", "sp", "list"):
            return [{"appId": APP, "id": SP}]
        if args[:3] == ("ad", "app", "show"):
            return {"appId": APP, "signInAudience": "AzureADMyOrg"}
        if args[:3] == ("ad", "signed-in-user", "show"):
            return ADMIN
        if args[:3] == ("role", "definition", "list"):
            return [{"roleType": "CustomRole", "id": CREATOR,
                     "permissions": [{"actions": list(check.identity.ACTIONS)}], "assignableScopes": [SOURCE_GROUP]}]
        if args[:3] == ("role", "assignment", "list"):
            scope = args[args.index("--scope") + 1]
            if scope == CLUSTER:
                return self.aks_grants
            if scope in (ROOT, DEMO):
                self.assertEqual(args[args.index("--assignee-object-id") + 1], SP)
                if "--role" not in args:
                    self.assertIn("--include-inherited", args)
                return self.demo_grants
            self.assertEqual(scope, SOURCE)
            self.assertEqual(args[args.index("--assignee-object-id") + 1], self.role_principal)
            role = args[args.index("--role") + 1]
            return [{"principalId": self.role_principal, "scope": SOURCE,
                     "roleDefinitionId": ROOT + "/providers/Microsoft.Authorization/roleDefinitions/" +
                     role.rsplit("/", 1)[-1]}] if role in self.source_roles else []
        raise AssertionError(args)

    def arm_get(self, url, path, optional=False):
        self.assertTrue(url.startswith(azure.ARM + "/"))
        if path == ROOT + "/providers":
            self.provider_reads.append(url)
            return {"value": [{"namespace": name, "registrationState": state}
                              for name, state in self.registrations.items()]}
        if path == SRE_AGENT:
            self.assertEqual(self.caller_type, "user")
            self.assertTrue(optional)
            return {"id": path} if self.sre_permissions is not None else None
        if path == SRE_AGENT + "/providers/Microsoft.Authorization/permissions":
            self.assertEqual(self.caller_type, "user")
            return {"value": self.sre_permissions}
        if path == CLUSTER:
            return self.cluster
        if path == CLUSTER + "/providers/Microsoft.Authorization/permissions" and self.cluster_permissions is not None:
            return {"value": self.cluster_permissions}
        if path.endswith("/providers/Microsoft.Authorization/permissions"):
            return {"value": self.permissions}
        if path.endswith("/resources"):
            return {"value": self.resources}
        if path == SOURCE_GROUP:
            return self.log_group
        if path.endswith(RULE_PATH):
            self.assertTrue(optional)
            rule = self.rules.get(path)
            if isinstance(rule, azure.Error):
                raise rule
            return rule
        if path == SOURCE:
            if isinstance(self.log_workspace, azure.Error):
                raise self.log_workspace
            if self.log_workspace is None and not optional:
                raise azure.Error("Log Analytics workspace not found")
            return self.log_workspace
        if path in (ROOT + "/resourceGroups/monitoring", DEMO):
            return None if self.new_group or (path == DEMO and self.new_demo) else {"id": path}
        raise AssertionError(path)

    def fabric_get(self, method, path):
        self.assertEqual(method, "GET")
        if path == "/workspaces/" + WORKSPACE:
            return 200, {}, self.workspace
        if path == "/connections/" + CONNECTION:
            return 200, {}, self.connection
        if path == f"/connections/{CONNECTION}/roleAssignments/{CONNECTION_ROLE}":
            return 200, {}, self.connection_role
        if path.endswith("/kqlDatabases/database"):
            return 200, {}, {"properties": {"parentEventhouseItemId": "eventhouse",
                                            "queryServiceUri": "https://example.kusto.fabric.microsoft.com"}}
        raise AssertionError(path)

    def run_check(self, **flags):
        output = io.StringIO()
        with patch.dict(os.environ, {**self.env, **flags}, clear=True), \
                patch.object(azure.bootstrap, "azure_json", self.cli), \
                patch("urllib.request.build_opener"), \
                patch.object(azure.ArmReader, "_read", self.arm_get), \
                patch.object(check, "fabric_client", return_value=self.client), \
                redirect_stdout(output), redirect_stderr(output):
            code = check.main(self.providers)
        self.client.mutate.assert_not_called()
        self.client.execute_schema_commands.assert_not_called()
        return code, output.getvalue()

    def test_baseline_needs_no_subscription_changes_or_unrelated_admin_rights(self):
        code, text = self.run_check()
        self.assertEqual(code, 0, text)
        self.assertIn("UNVERIFIED: Database Admin", text)
        self.assertNotIn("roleAssignments/write", text)
        self.assertNotIn("create workspaces", text)

    def test_early_and_late_blockers_appear_once_next_to_the_final_count(self):
        code, text = self.run_check(ENABLE_OPS_AGENT="true", DEPLOY_GRAFANA="true")
        self.assertEqual(code, 1)
        progress, footer = text.split("Permission check: ")
        self.assertNotIn("BLOCKED:", progress)
        self.assertIn("2 blocker(s)", footer)
        self.assertEqual(footer.count("BLOCKED:"), 2)
        self.assertIn("BLOCKED: Operations Agent", footer)
        self.assertIn("BLOCKED: Missing at", footer)
        self.assertIn("Microsoft.Authorization/roleAssignments/write", footer)

    def test_platform_logs_need_workspace_write_only_when_creating_in_the_target_group(self):
        self.permissions[0]["notActions"].append("Microsoft.OperationalInsights/workspaces/write")
        options = dict(LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("LOG_ANALYTICS_WORKSPACE_EXISTS=true", text)
        self.assertIn(SOURCE, text)
        self.log_workspace = None
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at {SOURCE_GROUP}: Microsoft.OperationalInsights/workspaces/write", text)
        code, text = self.run_check()
        self.assertEqual(code, 1, text)
        self.assertIn("resourceGroups/monitoring: Microsoft.OperationalInsights/workspaces/write", text)

    def test_new_log_workspace_defers_customer_id_checks_without_looking_up_a_connection(self):
        self.caller_type = "user"
        self.permissions = [{"actions": ["*"]}]
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        self.log_workspace = None
        options = dict(ENABLE_AZMON_IDENTITY="true", ENABLE_AZMON_CONNECTION="true", ENABLE_AZMON_CATALOG="true",
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("LOG_ANALYTICS_WORKSPACE_EXISTS=false", text)
        self.assertIn("AZMON_CONNECTION_LOOKUP=deferred", text)
        self.assertIn(SOURCE, text)
        self.assertNotIn("/connections", [call.args[0] for call in self.client.list_all.call_args_list])
        for pin in ({"LOG_ANALYTICS_WORKSPACE_ID": WORKSPACE}, {"AZMON_CONNECTION_ID": CONNECTION}):
            code, text = self.run_check(**options, **pin)
            self.assertEqual(code, 1, text)
            self.assertIn(next(iter(pin)), text)

    def test_invalid_or_denied_workspace_lookup_never_plans_creation(self):
        for response in (azure.Error("ARM HTTP 403"), {}, dict(self.log_workspace, id=SOURCE + "-wrong")):
            with self.subTest(response=response):
                self.log_workspace = response
                code, text = self.run_check(LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
                self.assertEqual(code, 1, text)
                self.assertNotIn("LOG_ANALYTICS_WORKSPACE_EXISTS=false", text)

    def test_missing_workspace_requires_a_verified_external_group(self):
        self.log_workspace = None
        for response in (None, {}, {"id": DEMO}):
            with self.subTest(response=response):
                self.log_group = response
                code, text = self.run_check(LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
                self.assertEqual(code, 1, text)
                self.assertIn("LOG_ANALYTICS_RESOURCE_GROUP", text)
                self.assertNotIn("PLAN: Create Log Analytics workspace", text)

    def platform_rule(self, workspace=SOURCE, categories=("Group-All",)):
        streams = [f"microsoft.app/managedenvironments:Logs-{category}" for category in categories]
        return {"id": SOURCE_GROUP + RULE_PATH, "kind": "PlatformTelemetry", "properties": {
            "dataSources": {"platformTelemetry": [{"streams": streams}]},
            "destinations": {"logAnalytics": [{"name": "logs", "workspaceResourceId": workspace}]},
            "dataFlows": [{"streams": streams, "destinations": ["logs"]}],
        }}

    def test_existing_platform_rule_skips_rule_write_but_needs_environment_association(self):
        excluded = [RULE_WRITE, "Microsoft.Insights/diagnosticSettings/write",
                    "Microsoft.OperationalInsights/workspaces/sharedKeys/action"]
        self.permissions = [{"actions": ["*"], "notActions": excluded}]
        for categories in (["ContainerAppConsoleLogs", "ContainerAppSystemLogs"], ["Group-All"]):
            with self.subTest(categories=categories):
                self.rules[SOURCE_GROUP + RULE_PATH] = self.platform_rule(SOURCE.upper(), categories)
                code, text = self.run_check(**PLATFORM)
                self.assertEqual(code, 0, text)
                self.assertIn("PLATFORM_DCR_EXISTS=true", text)
                self.assertIn(SOURCE_GROUP + RULE_PATH, text)
        code, text = self.run_check(ENABLE_RUM="true", **PLATFORM)
        self.assertEqual(code, 1, text)
        self.assertIn("Microsoft.Insights/diagnosticSettings/write", text)
        excluded.append("Microsoft.Insights/dataCollectionRuleAssociations/write")
        code, text = self.run_check(**PLATFORM)
        self.assertEqual(code, 1, text)
        self.assertIn("resourceGroups/monitoring: Microsoft.Insights/dataCollectionRuleAssociations/write", text)

    def test_missing_platform_rule_uses_the_workspace_group_even_when_the_workspace_exists(self):
        self.permissions[0]["notActions"].append(RULE_WRITE)
        code, text = self.run_check(**PLATFORM)
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at {SOURCE_GROUP}: {RULE_WRITE}", text)
        self.permissions = [{"actions": ["*"]}]
        self.log_workspace = None
        code, text = self.run_check(**PLATFORM)
        self.assertEqual(code, 0, text)
        self.assertIn("LOG_ANALYTICS_WORKSPACE_EXISTS=false", text)
        self.assertIn("PLATFORM_DCR_EXISTS=false", text)
        self.assertIn(SOURCE_GROUP + RULE_PATH, text)
        code, text = self.run_check(PLATFORM_DCR_NAME="platform")
        self.assertEqual(code, 0, text)
        self.assertIn(ROOT + "/resourceGroups/monitoring" + RULE_PATH, text)

    def test_unverified_or_incompatible_platform_rule_is_not_replaced(self):
        no_logs = self.platform_rule()
        no_logs["properties"]["dataFlows"] = []
        failed = self.platform_rule()
        failed["properties"]["provisioningState"] = "Failed"
        for response in (azure.Error("ARM HTTP 403"), {}, dict(self.platform_rule(), id=DEMO + RULE_PATH),
                         dict(self.platform_rule(), kind="Linux"), self.platform_rule(SOURCE + "-other"), no_logs, failed):
            with self.subTest(response=response):
                self.rules[SOURCE_GROUP + RULE_PATH] = response
                code, text = self.run_check(**PLATFORM)
                self.assertEqual(code, 1, text)
                self.assertNotIn("PLATFORM_DCR_EXISTS=", text)

    def test_entra_lookups_are_tenant_scoped_but_role_checks_use_the_subscription(self):
        self.source_roles = {CREATOR, READER}
        self.role_principal = SP
        code, text = self.run_check(ENABLE_AZMON_IDENTITY="true", AZMON_AUTH_MODE="ServicePrincipal",
                                    LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        self.assertEqual(code, 0, text)
        self.assertIn("Verified ServicePrincipal role", text)
        self.assertCountEqual([args[:3] for args, _ in self.cli_calls if args[0] == "ad"],
                              [("ad", "sp", "list"), ("ad", "app", "show")])

    def test_wrong_active_tenant_blocks_before_any_directory_lookup(self):
        self.active_tenant = SUB
        code, text = self.run_check()
        self.assertEqual(code, 1, text)
        self.assertIn("az account set", text)
        self.assertFalse(any(args[0] == "ad" for args, _ in self.cli_calls))

    def test_contributor_exclusion_and_separate_grant_are_evaluated_per_role(self):
        code, text = self.run_check(DEPLOY_GRAFANA="true")
        self.assertEqual(code, 1)
        self.assertIn("roleAssignments/write", text)
        self.assertIn("resourceGroups/monitoring", text)
        self.permissions.append({"actions": ["microsoft.authorization/roleassignments/WRITE"]})
        code, text = self.run_check(DEPLOY_GRAFANA="true")
        self.assertEqual(code, 0, text)

    def test_new_groups_and_providers_check_inherited_actions_without_registering(self):
        self.caller_type = "user"
        self.new_group = True
        self.demo_grants = []
        self.registrations["Microsoft.App"] = "NotRegistered"
        self.permissions = [{"actions": ["*/read"]}]
        code, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("Microsoft.App/register/action", text)
        self.assertNotIn("Microsoft.ManagedIdentity/register/action", text)
        self.assertIn("resourceGroups/write", text)
        self.assertIn("Microsoft.App/jobs/write", text)
        self.assertIn("Microsoft.Authorization/roleAssignments/write", text)

    def test_provider_check_reads_the_selected_subscription_once_and_matches_required_names_only(self):
        self.registrations["microsoft.app"] = self.registrations.pop("Microsoft.App")
        self.registrations["Microsoft.Other"] = "NotRegistered"
        code, text = self.run_check()
        self.assertEqual(code, 0, text)
        self.assertIn("Required Azure providers are registered", text)
        self.assertEqual(self.provider_reads, [azure.ARM + ROOT + "/providers?api-version=2021-04-01"])

    def test_missing_ambiguous_or_invalid_registration_blocks_before_fabric(self):
        for rows in ({}, {"Microsoft.App": "Registered", "microsoft.app": "NotRegistered"},
                     {"Microsoft.App": None}, {"Microsoft.App": []}, {"Microsoft.App": " "},
                     {"Microsoft.App": "unexpected"}):
            with self.subTest(rows=rows):
                self.registrations = {"Microsoft.ManagedIdentity": "Registered", **rows}
                code, text = self.run_check()
                self.assertEqual(code, 1, text)
                self.assertIn("BLOCKED:", text)
                self.assertIn("Microsoft.App", text)
                self.assertNotIn("Required Azure providers are registered", text)
                self.client.list_all.assert_not_called()

    def test_provider_read_shows_progress_and_distinguishes_timeout_from_cancellation(self):
        for error, expected in ((TimeoutError("private detail"), 1), (KeyboardInterrupt(), 130)):
            report, progress = io.StringIO(), io.StringIO()

            def read(request, *, timeout):
                self.assertIn("Checking Azure provider registrations", progress.getvalue())
                self.assertEqual(request.get_method(), "GET")
                self.assertEqual(timeout, 60)
                raise error

            with self.subTest(error=error), patch.dict(os.environ, self.env, clear=True), \
                    patch.object(azure.bootstrap, "azure_json", self.cli), \
                    patch.object(azure.bootstrap, "azure_cli_token", return_value="private token"), \
                    patch("urllib.request.build_opener") as opener, patch.object(check, "fabric_client") as fabric, \
                    redirect_stdout(report), redirect_stderr(progress):
                opener.return_value.open.side_effect = read
                self.assertEqual(check.main(self.providers), expected)
                fabric.assert_not_called()
                self.assertNotIn("private", report.getvalue() + progress.getvalue())
                if expected == 130:
                    self.assertIn("Permission check cancelled", progress.getvalue())
                    self.assertNotIn("BLOCKED:", report.getvalue())
                else:
                    self.assertIn("Permission check: 1 blocker(s)", report.getvalue())
                    self.assertIn("BLOCKED:", report.getvalue())
                    self.assertIn("management.azure.com timed out", report.getvalue())

    def test_missing_demo_group_checks_inheritance_before_planning_a_grant(self):
        self.new_demo = True
        self.demo_grants = [dict(DEMO_GRANT, scope=ROOT)]
        code, text = self.run_check()
        self.assertEqual(code, 0, text)
        self.assertIn(f"Create resource group {DEMO}", text)
        self.assertNotIn("roleAssignments/write", text)
        self.demo_grants = []
        code, text = self.run_check()
        self.assertEqual(code, 1, text)
        self.assertIn(f"Grant Azure Contributor on {DEMO}", text)
        self.assertIn(f"Missing at {ROOT}: Microsoft.Authorization/roleAssignments/write", text)

    def test_demo_grant_requires_group_rights_even_if_cluster_grants_are_possible(self):
        self.demo_grants = [dict(DEMO_GRANT, principalId=ADMIN), dict(DEMO_GRANT, scope=SOURCE_GROUP)]
        self.resources = [{"type": "Microsoft.ContainerService/managedClusters"}]
        code, text = self.run_check(ENABLE_AKS="true", PROVISION_AKS="true")
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at {DEMO}: Microsoft.Authorization/roleAssignments/write", text)

    def test_aks_preflight_checks_the_cluster_not_unrelated_group_grants(self):
        self.caller_type = "user"
        options = dict(ENABLE_AKS="true", PROVISION_AKS="false")
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at {CLUSTER}: {check.ASSIGN}", text)
        self.assertNotIn(f"Missing at {DEMO}:", text)
        for principal in (ADMIN, SP):
            self.assertIn(principal, text)
        self.cluster_permissions = [{"actions": [check.ASSIGN]}]
        for provision in ("true", "false"):
            code, text = self.run_check(ENABLE_AKS="true", PROVISION_AKS=provision)
            self.assertEqual(code, 0, text)
        self.assertFalse(any("create" in args for args, _ in self.cli_calls))

        self.cluster = None
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn(CLUSTER, text)
        self.resources = [{"type": "Microsoft.ContainerService/managedClusters"}]
        code, text = self.run_check(ENABLE_AKS="true", PROVISION_AKS="true")
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at {DEMO}: {check.ASSIGN}", text)
        self.assertIn(CLUSTER, text)

    def test_stopped_aks_requires_opt_in_and_cluster_start_permission_without_starting_in_preflight(self):
        start = "Microsoft.ContainerService/managedClusters/start/action"
        self.cluster["properties"]["powerState"]["code"] = "Stopped"
        for provision in ("true", "false"):
            with self.subTest(provision=provision):
                options = dict(ENABLE_AKS="true", PROVISION_AKS=provision)
                self.cluster_permissions = [{"actions": [check.ASSIGN]}]
                code, text = self.run_check(**options)
                self.assertEqual(code, 1, text)
                self.assertIn("Stopped", text)
                self.assertIn("START_AKS_IF_STOPPED=true", text)
                self.assertIn(f"az aks start --resource-group demo --name demo-aks-observability --subscription {SUB}", text)
                code, text = self.run_check(**options, START_AKS_IF_STOPPED="true")
                self.assertEqual(code, 1, text)
                self.assertIn(f"Missing at {CLUSTER}: {start}", text)
                self.cluster_permissions[0]["actions"].append(start)
                code, text = self.run_check(**options, START_AKS_IF_STOPPED="true")
                self.assertEqual(code, 0, text)
                self.assertIn("compute charges", text)
        with self.assertRaisesRegex(azure.Error, "Stopped"):
            self.apply_aks_grants(START_AKS_IF_STOPPED="true")
        self.assertEqual(self.aks_grants, [])

    def test_aks_start_opt_in_skips_running_and_new_clusters_and_rejects_unverified_states(self):
        options = dict(ENABLE_AKS="true", PROVISION_AKS="true", START_AKS_IF_STOPPED="true")
        self.permissions = [{"actions": ["*"], "notActions": ["Microsoft.ContainerService/managedClusters/start/action"]}]
        for cluster in (self.cluster, None):
            with self.subTest(cluster=cluster), patch.object(self, "cluster", cluster):
                code, text = self.run_check(**options)
                self.assertEqual(code, 0, text)
                with patch.dict(os.environ, {**self.env, **options}, clear=True), patch("urllib.request.build_opener"), \
                        patch.object(azure.ArmReader, "_read", self.arm_get), \
                        patch.object(azure.bootstrap, "azure_json") as cli:
                    check.demo_access.prepare_aks(azure.ArmReader())
                    cli.assert_not_called()
        for power, provisioning in ((None, "Succeeded"), ({}, "Succeeded"), ({"code": "Unknown"}, "Succeeded"),
                                    ({"code": "Running"}, "Stopping"), ({"code": "Stopped"}, "Starting")):
            with self.subTest(power=power, provisioning=provisioning):
                self.cluster["properties"].update(powerState=power, provisioningState=provisioning)
                code, text = self.run_check(**options)
                self.assertEqual(code, 1, text)
                self.assertIn(CLUSTER, text)
                self.assertNotIn("az aks start", text)

    def test_aks_apply_starts_once_and_waits_for_both_running_and_succeeded(self):
        stopped = dict(self.cluster, properties=dict(self.cluster["properties"], powerState={"code": "Stopped"}))
        starting = dict(self.cluster, properties=dict(self.cluster["properties"], provisioningState="Starting"))
        with patch.dict(os.environ, self.env, clear=True), patch("urllib.request.build_opener"), \
                patch.object(azure.bootstrap, "azure_json") as cli, patch("time.sleep"), redirect_stdout(io.StringIO()):
            os.environ.update(ENABLE_AKS="true", PROVISION_AKS="false")
            arm = azure.ArmReader()
            with patch.object(arm, "get", return_value=stopped), self.assertRaisesRegex(azure.Error, "Stopped"):
                check.demo_access.prepare_aks(arm)
            cli.assert_not_called()
            os.environ["START_AKS_IF_STOPPED"] = "true"
            with patch.object(arm, "get", side_effect=[stopped, stopped, starting, self.cluster]) as read:
                check.demo_access.prepare_aks(arm)
            self.assertEqual([call.args[0] for call in read.call_args_list], [CLUSTER] * 4)
            cli.assert_called_once_with("aks", "start", "--resource-group", "demo", "--name", "demo-aks-observability",
                                        "--no-wait", "--subscription", SUB, profile=None)

    def test_aks_start_failure_or_timeout_never_reissues_start(self):
        self.cluster["properties"]["powerState"]["code"] = "Stopped"
        with patch.dict(os.environ, self.env, clear=True), patch("urllib.request.build_opener"), \
                patch.object(azure.ArmReader, "_read", self.arm_get), patch("time.sleep"), redirect_stdout(io.StringIO()):
            os.environ.update(ENABLE_AKS="true", PROVISION_AKS="true", START_AKS_IF_STOPPED="true")
            for failure, message in ((azure.Error("Start denied"), "Start denied"), (None, "Timed out")):
                with self.subTest(failure=failure), patch.object(azure.bootstrap, "azure_json", side_effect=failure) as cli:
                    with self.assertRaisesRegex(azure.Error, message):
                        check.demo_access.prepare_aks(azure.ArmReader())
                    cli.assert_called_once()

    def apply_aks_grants(self, *, readback_scope=CLUSTER, provision="false", **settings):
        creates = []

        def cli(*args, profile=None):
            if args[:3] == ("role", "assignment", "create"):
                self.assertEqual(args[args.index("--subscription") + 1], SUB)
                self.assertEqual(args[args.index("--scope") + 1], CLUSTER)
                principal = args[args.index("--assignee-object-id") + 1]
                kind = args[args.index("--assignee-principal-type") + 1]
                role = args[args.index("--role") + 1]
                creates.append((principal, kind, role))
                grant = {"principalId": principal, "scope": readback_scope,
                         "roleDefinitionId": ROOT + "/providers/Microsoft.Authorization/roleDefinitions/" + role}
                self.aks_grants.append(grant)
                return grant
            return self.cli(*args, profile=profile)

        env = dict(self.env, ENABLE_AKS="true", PROVISION_AKS=provision, **settings)
        with patch.dict(os.environ, env, clear=True), patch.object(azure.bootstrap, "azure_json", cli), \
                patch("urllib.request.build_opener"), \
                patch.object(azure.ArmReader, "_read", self.arm_get), patch("time.sleep"), redirect_stdout(io.StringIO()):
            check.demo_access.ensure_aks_access(azure.ArmReader(), azure.account())
        return creates

    def test_aks_reuse_grants_both_object_ids_once_and_needs_no_write_right_on_rerun(self):
        self.caller_type = "user"
        self.assertCountEqual(self.apply_aks_grants(), [
            (oid, kind, role) for oid, kind in ((ADMIN, "User"), (SP, "ServicePrincipal")) for role in AKS_ROLES
        ])
        self.assertEqual(self.apply_aks_grants(), [])
        code, text = self.run_check(ENABLE_AKS="true", PROVISION_AKS="false")
        self.assertEqual(code, 0, text)
        self.assertNotIn(check.ASSIGN, text)
        removed = self.aks_grants.pop()
        self.assertEqual(len(self.apply_aks_grants()), 1)
        self.assertEqual(self.aks_grants[-1], removed)

    def test_aks_matching_cli_app_and_bicep_admin_are_not_granted_twice(self):
        self.assertCountEqual(self.apply_aks_grants(provision="true", AKS_ADMIN_PRINCIPAL_ID=ADMIN),
                              [(SP, "ServicePrincipal", role) for role in AKS_ROLES])
        self.assertEqual(self.apply_aks_grants(provision="true", AKS_ADMIN_PRINCIPAL_ID=SP,
                                               AKS_ADMIN_PRINCIPAL_TYPE="ServicePrincipal"), [])
        self.aks_grants.clear()
        with self.assertRaisesRegex(azure.Error, "not confirmed"):
            self.apply_aks_grants(provision="true", AKS_ADMIN_PRINCIPAL_ID=SP,
                                  AKS_ADMIN_PRINCIPAL_TYPE="ServicePrincipal")
        self.assertEqual(self.aks_grants, [])

    def test_aks_does_not_accept_an_unverified_target_or_wrong_grant_scope(self):
        for cluster in (None, dict(self.cluster, id=DEMO), dict(self.cluster, properties={"aadProfile": {}})):
            with self.subTest(cluster=cluster), patch.object(self, "cluster", cluster), self.assertRaises(azure.Error):
                self.apply_aks_grants()
            self.assertEqual(self.aks_grants, [])
        with self.assertRaisesRegex(azure.Error, "not confirmed"):
            self.apply_aks_grants(readback_scope=DEMO)

    def test_aks_container_insights_checks_only_the_selected_scopes_when_provisioning(self):
        rules = ["Microsoft.Insights/dataCollectionRules/read", RULE_WRITE,
                 "Microsoft.Insights/dataCollectionRuleAssociations/write"]
        self.permissions = [{"actions": ["*"], "notActions": [*rules, check.WORKSPACE_READ]}]
        options = dict(ENABLE_AKS="true", PROVISION_AKS="true")
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at {DEMO}: {', '.join(sorted(rules))}", text)
        self.assertIn(f"Missing at {ROOT}/resourceGroups/monitoring: {check.WORKSPACE_READ}", text)
        for flag in ("ENABLE_AKS", "PROVISION_AKS", "ENABLE_AKS_CONTAINER_INSIGHTS"):
            with self.subTest(disabled=flag):
                code, text = self.run_check(**{**options, flag: "false"})
                self.assertEqual(code, 0, text)

    def test_planned_contributor_covers_demo_writes_only_for_the_matching_deployment_sp(self):
        self.demo_grants = []
        self.permissions = [{"actions": ["*"], "notActions": ["Microsoft.App/jobs/write"]}]
        code, text = self.run_check()
        self.assertEqual(code, 0, text)
        self.caller_type = "user"
        code, text = self.run_check()
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at {DEMO}: Microsoft.App/jobs/write", text)

    def apply_demo_grant(self, readback):
        def cli(*args, profile=None):
            if args[:3] == ("role", "assignment", "create"):
                self.cli_calls.append((args, profile))
                self.demo_grants = readback
                return DEMO_GRANT
            return self.cli(*args, profile=profile)

        with patch.dict(os.environ, self.env, clear=True), patch.object(azure.bootstrap, "azure_json", cli), \
                patch("urllib.request.build_opener"), \
                patch.object(azure.ArmReader, "_read", self.arm_get), patch("time.sleep"), redirect_stdout(io.StringIO()):
            check.demo_access.ensure_access(azure.ArmReader())

    def test_demo_grant_uses_object_id_and_is_not_repeated_or_added_over_inherited_owner(self):
        self.demo_grants = []
        self.apply_demo_grant([DEMO_GRANT])
        self.apply_demo_grant([DEMO_GRANT])
        self.demo_grants = [dict(DEMO_GRANT, scope=ROOT, roleDefinitionId=ROOT +
                                 "/providers/Microsoft.Authorization/roleDefinitions/8e3af657-a8ff-443c-a75c-2fe8c4bcb635")]
        self.apply_demo_grant([DEMO_GRANT])
        create, = [args for args, _ in self.cli_calls if args[:3] == ("role", "assignment", "create")]
        for option, value in (("--assignee-object-id", SP), ("--assignee-principal-type", "ServicePrincipal"),
                              ("--scope", DEMO), ("--subscription", SUB), ("--role", CONTRIBUTOR)):
            self.assertEqual(create[create.index(option) + 1], value)

    def test_demo_grant_requires_exact_readback_and_does_not_override_conditions(self):
        self.demo_grants = [dict(DEMO_GRANT, condition="restricted")]
        with self.assertRaisesRegex(azure.Error, "conditional"):
            self.apply_demo_grant([DEMO_GRANT])
        self.assertFalse(any("create" in args for args, _ in self.cli_calls))
        self.demo_grants = []
        with self.assertRaisesRegex(azure.Error, "not confirmed"):
            self.apply_demo_grant([dict(DEMO_GRANT, scope=SOURCE_GROUP)])

    def test_unreadable_or_conditional_grants_are_not_reported_as_verified(self):
        for grants in ([{"actions": ["*"], "condition": "scope-dependent"}], [{"actions": "*"}]):
            self.permissions = grants
            code, text = self.run_check()
            self.assertEqual(code, 0, text)
            self.assertIn("UNVERIFIED:", text)
            self.assertNotIn("PASS: Azure actions", text)

    def test_existing_workspace_only_requires_admin_for_privileged_changes(self):
        self.pages[f"/workspaces/{WORKSPACE}/roleAssignments"] = GRANTS[:1]
        self.pages["/workspaces?roles=Admin"] = []
        code, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("workspace Admin is required", text)
        self.pages["/workspaces?roles=Admin"] = [WS]
        code, text = self.run_check()
        self.assertEqual(code, 0, text)

    def test_admin_type_mismatch_identifies_the_setting_instead_of_claiming_a_read_failure(self):
        path = f"/workspaces/{WORKSPACE}/roleAssignments"
        self.pages[path] = [GRANTS[0], {"principal": {"id": ADMIN, "type": "Group"}, "role": "Admin"}]
        code, text = self.run_check()
        self.assertEqual(code, 1, text)
        self.assertIn("FABRIC_ADMIN_PRINCIPAL_ID", text)
        self.assertIn("FABRIC_ADMIN_PRINCIPAL_TYPE=Group", text)
        self.assertNotIn("Member or Admin", text)
        self.assertNotIn("Cannot complete a required read", text)
        code, text = self.run_check(FABRIC_ADMIN_PRINCIPAL_TYPE="Group")
        self.assertEqual(code, 0, text)

    def test_workspace_role_conflicts_identify_the_affected_principal_without_granting_access(self):
        path = f"/workspaces/{WORKSPACE}/roleAssignments"
        for roles, setting, problem in (
            ([*GRANTS, dict(GRANTS[0], role="Member")], "AZURE_DEPLOYMENT_APP_ID", "Multiple"),
            ([dict(GRANTS[0], principal={"id": SP, "type": "User"})], "AZURE_DEPLOYMENT_APP_ID", "ServicePrincipal"),
            ([dict(GRANTS[1], principal={"id": ADMIN, "type": "ServicePrincipal"})], "FABRIC_ADMIN_PRINCIPAL_ID", "user or security group"),
        ):
            with self.subTest(roles=roles):
                self.pages[path] = roles
                code, text = self.run_check()
                self.assertEqual(code, 1, text)
                self.assertIn(setting, text)
                self.assertIn(problem, text)
                self.assertNotIn("Member or Admin", text)
                self.assertNotIn("FABRIC_ADMIN_PRINCIPAL_TYPE=ServicePrincipal", text)

    def test_event_hubs_can_wait_for_workspace_identity_on_existing_and_new_workspaces(self):
        self.caller_type = "user"
        self.permissions = [{"actions": ["*"]}]
        options = dict(ENABLE_EVENT_HUBS="true", ENABLE_AZMON_IDENTITY="true",
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        self.pages["/workspaces?roles=Admin"] = [WS]
        self.pages["/capacities"] = [{"id": CAPACITY, "state": "Active"}]
        for workspaces in ([WS], []):
            self.pages["/workspaces"] = workspaces
            code, text = self.run_check(**options)
            self.assertEqual(code, 0, text)
            self.assertIn("PLAN: Event Hubs", text)
            self.assertIn("will be provisioned", text)

    def test_event_hubs_requires_an_existing_identity_when_provisioning_is_off(self):
        self.permissions = [{"actions": ["*"]}]
        self.role_principal = SP
        sp_setup = dict(ENABLE_AZMON_IDENTITY="true", AZMON_AUTH_MODE="ServicePrincipal",
                        LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        for options in ({}, sp_setup):
            with self.subTest(options=options):
                self.workspace = dict(WS)
                code, text = self.run_check(ENABLE_EVENT_HUBS="true", **options)
                self.assertEqual(code, 1, text)
                self.assertIn("ENABLE_AZMON_IDENTITY", text)
                self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
                code, text = self.run_check(ENABLE_EVENT_HUBS="true", **options)
                self.assertEqual(code, 0, text)
                self.assertIn(IDENTITY, text)

    def test_explicit_event_hubs_receiver_is_never_silently_replaced(self):
        self.caller_type = "user"
        self.permissions = [{"actions": ["*"]}]
        options = dict(ENABLE_EVENT_HUBS="true", FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID=APP,
                       ENABLE_AZMON_IDENTITY="true", ENABLE_AZMON_CONNECTION="true", ENABLE_AZMON_CATALOG="true",
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn("no workspace identity", text)
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn("unset FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID", text)
        self.assertIn(IDENTITY, text)
        del options["FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID"]
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn(IDENTITY, text)
        options["FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID"] = IDENTITY
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)

    def test_new_workspace_requires_active_accessible_capacity_without_assuming_tenant_policy(self):
        self.pages["/workspaces"] = []
        self.pages["/capacities"] = [{"id": CAPACITY, "state": "Inactive"}]
        code, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("active Fabric capacity", text)
        self.pages["/capacities"][0]["state"] = "Active"
        code, text = self.run_check()
        self.assertEqual(code, 0, text)
        self.assertIn("tenant permission to create workspaces", text)

    def test_existing_database_only_uses_show_and_requires_admin(self):
        self.pages[f"/workspaces/{WORKSPACE}/kqlDatabases"] = [{"id": "database", "displayName": "Telemetry"}]
        self.pages[f"/workspaces/{WORKSPACE}/eventhouses"] = [{"id": "eventhouse", "displayName": "Test"}]
        with patch.object(azure.bootstrap, "kusto_rows", return_value=[{"Role": "Database User"}]) as rows:
            code, text = self.run_check()
            self.assertEqual(code, 1)
            self.assertIn("Database Admin on Telemetry", text)
            self.assertTrue(rows.call_args.args[3].startswith(".show database "))
            self.assertIn('Role =~ strcat("Database ", current_database(), " Admin")', rows.call_args.args[3])
            rows.return_value = [{"Role": "Database Telemetry Admin"}]
            code, text = self.run_check()
            self.assertEqual(code, 0, text)

    def test_profiles_checked_separately_without_reading_the_connection_secret(self):
        self.permissions = [{"actions": ["*"]}]
        options = dict(ENABLE_AZMON_CONNECTION="true", AZMON_AUTH_MODE="ServicePrincipal", LOG_ANALYTICS_RESOURCE_GROUP="logs",
                       LOG_ANALYTICS_WORKSPACE="source", FABRIC_SP_PROFILE="sp", KEY_VAULT_READER_PROFILE="reader")
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("AZMON_CONNECTION_LOOKUP=none", text)
        self.assertIn("No secret value", text)
        self.assertEqual({profile for _, profile in self.cli_calls}, {None, "reader", "sp"})
        table_read = "Microsoft.OperationalInsights/workspaces/tables/read"
        self.permissions = [{"actions": ["*"], "notActions": [table_read]}]
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn(f"Missing at FABRIC_SP_PROFILE: {SOURCE}: {table_read}", text)
        self.permissions = [{"actions": ["*"]}]
        options["KEY_VAULT_READER_PROFILE"] = "sp"
        self.assertEqual(self.run_check(**options)[0], 1)

    def test_ledger_write_permissions_are_unverified_and_never_exercised(self):
        code, text = self.run_check(ENABLE_APPS="true", ENABLE_SRE_GRANTS="true")
        self.assertEqual(code, 0, text)
        self.assertIn("UNVERIFIED: Rayfin secret", text)
        self.assertIn("addPassword", text)
        self.assertNotIn("addPassword", self.run_check(ENABLE_APPS="true")[1])

    def test_sre_portal_distinguishes_owner_reader_and_chat_without_blocking_setup(self):
        self.caller_type = "user"
        self.permissions = [{"actions": ["*"]}]
        owner = {"actions": ["*"], "dataActions": []}
        reader = {"dataActions": ["Microsoft.App/agents/*"], "notDataActions": ["*/write"]}
        chat = {"dataActions": ["microsoft.app/agents/threads/WRITE"]}
        for permissions, expected in (
            ([owner], "view threads=not granted; chat=not granted"),
            ([owner, reader], "view threads=granted; chat=not granted"),
            ([reader, dict(chat, condition="conditional")], "view threads=granted; chat=conditional"),
            ([reader, chat], "view threads=granted; chat=granted"),
        ):
            with self.subTest(expected=expected):
                self.sre_permissions = permissions
                code, text = self.run_check(ENABLE_SRE_AGENT="true", SRE_AGENT_NAME="sre-custom")
                self.assertEqual(code, 0, text)
                self.assertIn(SRE_AGENT, text)
                self.assertIn(expected, text)
                if expected.endswith("chat=granted"):
                    self.assertIn("PASS: SRE Agent portal", text)
                else:
                    self.assertIn("UNVERIFIED: SRE Agent portal", text)
                    self.assertIn("SRE Agent Standard User", text)

    def test_sre_portal_skips_service_principals_and_defers_missing_agents(self):
        options = dict(ENABLE_SRE_AGENT="true", SRE_AGENT_NAME="sre-custom")
        self.permissions = [{"actions": ["*"]}]
        self.assertNotIn("SRE Agent portal", self.run_check(**options)[1])
        self.caller_type = "user"
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("after provisioning", text)
        self.assertNotIn("SRE Agent Standard User", text)
        self.sre_permissions = [{"actions": ["*"], "dataActions": "invalid"}]
        code, text = self.run_check(**options, SRE_TRIGGER_NAME="custom-trigger")
        self.assertEqual(code, 0, text)
        self.assertIn("UNVERIFIED: SRE Agent portal", text)
        self.assertIn("UNVERIFIED: SRE HTTP trigger custom-trigger", text)
        self.assertNotIn("chat=granted", text)

    def test_ops_agent_requires_a_user_in_the_selected_tenant_not_an_implicit_reader(self):
        for profile in ("", "sp", "other-tenant"):
            with self.subTest(profile=profile):
                code, text = self.run_check(ENABLE_OPS_AGENT="true", OPS_AGENT_PROFILE=profile,
                                            KEY_VAULT_READER_PROFILE="reader")
                self.assertEqual(code, 1, text)
                self.assertIn("OPS_AGENT_PROFILE", text)
                self.assertIn("tenant" if profile == "other-tenant" else "requires a signed-in user", text)
        self.assertNotIn("reader", {profile for _, profile in self.cli_calls})
        self.assertEqual(self.run_check(OPS_AGENT_PROFILE="other-tenant")[0], 0)

    def test_ops_agent_checks_delegated_access_with_a_separate_or_current_user(self):
        claims = base64.urlsafe_b64encode(b'{"scp":"Item.ReadWrite.All"}').decode()
        self.client.token_provider = Mock(return_value=f"test.{claims}.signature")
        code, text = self.run_check(ENABLE_OPS_AGENT="true", OPS_AGENT_PROFILE="ops")
        self.assertEqual(code, 0, text)
        self.assertEqual([args for args, profile in self.cli_calls if profile], [("account", "show")])
        self.assertIn((("account", "show"), "ops"), self.cli_calls)
        self.caller_type = "user"
        self.assertEqual(self.run_check(ENABLE_OPS_AGENT="true")[0], 0)
        self.client.token_provider.return_value = "not-a-delegated-token"
        code, text = self.run_check(ENABLE_OPS_AGENT="true", OPS_AGENT_PROFILE="ops")
        self.assertEqual(code, 1, text)
        self.assertIn("signed-in user", text)

    def test_missing_workspace_identity_requires_user_admin_and_scoped_assignment_rights(self):
        options = dict(ENABLE_AZMON_CONNECTION="true", ENABLE_AZMON_IDENTITY="true",
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        code, text = self.run_check(**options)
        self.assertEqual(code, 1)
        self.assertIn("signed-in Azure CLI user", text)
        self.caller_type = "user"
        self.pages["/workspaces?roles=Admin"] = []
        code, text = self.run_check(**options)
        self.assertEqual(code, 1)
        self.assertIn("workspace Admin", text)
        self.pages["/workspaces?roles=Admin"] = [WS]
        code, text = self.run_check(**options)
        self.assertEqual(code, 1)
        self.assertIn(f"Missing at {SOURCE}: Microsoft.Authorization/roleAssignments/write", text)
        self.permissions = [{"actions": ["*"]}]
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("will be provisioned", text)
        self.assertNotIn("Key Vault", text)
        self.assertEqual({profile for _, profile in self.cli_calls}, {None})

    def test_existing_workspace_identity_uses_its_own_role_and_user_database_grant(self):
        self.caller_type = "user"
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        self.pages[f"/workspaces/{WORKSPACE}/kqlDatabases"] = [{"id": "database", "displayName": "Telemetry"}]
        self.pages[f"/workspaces/{WORKSPACE}/eventhouses"] = [{"id": "eventhouse", "displayName": "Test"}]
        options = dict(ENABLE_AZMON_CONNECTION="true", ENABLE_AZMON_CATALOG="true", AZMON_AUTH_MODE="WorkspaceIdentity",
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source", FABRIC_SP_PROFILE="unused")
        with patch.object(azure.bootstrap, "has_database_admin", return_value=True) as db:
            code, text = self.run_check(**options)
            self.assertEqual(code, 1)
            self.assertIn("source role", text)
            self.source_roles.add(CREATOR)
            code, text = self.run_check(**options)
            self.assertEqual(code, 1, text)
            self.assertIn("Reader", text)
            self.assertIn("ENABLE_AZMON_IDENTITY", text)
            self.source_roles.add(READER)
            db.reset_mock()
            code, text = self.run_check(**options)
            self.assertEqual(code, 0, text)
            db.assert_called_once()
            self.assertEqual({profile for _, profile in self.cli_calls}, {None})
            self.pages[CONNECTORS][0]["supportedCredentialTypes"] = ["ServicePrincipal"]
            code, text = self.run_check(**options)
            self.assertEqual(code, 1)
            self.assertIn("does not advertise WorkspaceIdentity", text)

    def test_reused_connection_still_checks_missing_reader_before_identity_setup(self):
        self.caller_type = "user"
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        self.source_roles.add(CREATOR)
        options = dict(ENABLE_AZMON_IDENTITY="true", ENABLE_AZMON_CATALOG="true", AZMON_CONNECTION_ID=CONNECTION,
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
                       LOG_ANALYTICS_WORKSPACE_ID=WORKSPACE)
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn("Reader", text)
        self.assertIn(f"Missing at {SOURCE}: Microsoft.Authorization/roleAssignments/write", text)
        self.assertNotIn("roleDefinitions/write", text)
        self.assertNotIn("Verified WorkspaceIdentity role", text)
        self.source_roles.add(READER)
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("Verified WorkspaceIdentity role", text)
        self.assertNotIn("roleAssignments/write", text)

    def test_workspace_connection_checks_deployment_and_admin_owners_not_the_workspace_identity(self):
        self.caller_type = "user"
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        del self.pages[CONNECTORS]
        options = dict(ENABLE_AZMON_CONNECTION="true", AZMON_AUTH_MODE="WorkspaceIdentity",
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
                       AZMON_CONNECTION_ID=CONNECTION)
        roles = f"/connections/{CONNECTION}/roleAssignments"
        self.pages[roles] = [dict(grant, role="Owner") for grant in GRANTS]
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("Existing Azure Monitor WorkspaceIdentity connection", text)
        self.assertFalse(any("role" in args and DEMO not in args for args, _ in self.cli_calls))
        self.pages[roles].pop(0)
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn("must be a connection Owner", text)
        self.connection["myRole"] = "Owner"
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("1 Owner grant change", text)
        self.connection["credentialDetails"]["credentialType"] = "ServicePrincipal"
        code, text = self.run_check(**options)
        self.assertEqual(code, 1)
        self.assertIn("does not match", text)

    def test_unclear_deployment_owner_requires_matching_fabric_detail_and_graph_identity(self):
        self.caller_type = "user"
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        self.connection["myRole"] = "Owner"
        options = dict(ENABLE_AZMON_CONNECTION="true", LOG_ANALYTICS_RESOURCE_GROUP="logs",
                       LOG_ANALYTICS_WORKSPACE="source", AZMON_CONNECTION_ID=CONNECTION)
        roles = f"/connections/{CONNECTION}/roleAssignments"
        owner = {"id": CONNECTION_ROLE, "principal": {"id": SP, "type": "User"}, "role": "Owner"}
        self.pages[roles] = [owner]
        self.connection_role = dict(owner, principal={"id": SP, "servicePrincipalDetails": {"aadAppId": APP}})
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn("Warning:", text)
        self.assertIn("AZURE_DEPLOYMENT_APP_ID", text)
        self.assertIn("1 Owner grant change", text)
        self.assertIn(f"AZMON_CONNECTION_LOOKUP={CONNECTION}", text)

        for detail in (dict(owner, id=SP), dict(owner, role="User"), dict(owner, role="PendingOwner"),
                       dict(owner, principal={"id": ADMIN, "type": "ServicePrincipal"}),
                       dict(owner, principal={"id": SP, "type": "ServicePrincipalProfile"}),
                       dict(owner, principal={"id": SP, "servicePrincipalDetails": {"aadAppId": ADMIN}}),
                       dict(owner, principal={"id": SP, "type": "User", "userDetails": {"userPrincipalName": "private"}})):
            with self.subTest(detail=detail):
                self.connection_role = detail
                code, text = self.run_check(**options)
                self.assertEqual(code, 1, text)
                self.assertNotIn("AZMON_CONNECTION_LOOKUP=", text)
                self.assertNotIn("private", text)

    def test_catalog_only_reuse_does_not_manage_connection_access(self):
        self.caller_type = "user"
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        code, text = self.run_check(ENABLE_AZMON_CATALOG="true", AZMON_CONNECTION_ID=CONNECTION,
                                    LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
                                    LOG_ANALYTICS_WORKSPACE_ID=WORKSPACE)
        self.assertEqual(code, 0, text)
        self.assertIn("UNVERIFIED: Identity setup is disabled", text)
        self.assertIn("Reader", text)
        self.assertNotIn(f"/connections/{CONNECTION}/roleAssignments",
                         [call.args[0] for call in self.client.list_all.call_args_list])

    def test_workspace_connection_with_different_name_requires_explicit_id_before_sharing(self):
        self.caller_type = "user"
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        self.connection.update(displayName="other", myRole="Owner")
        self.pages["/connections"] = [self.connection]
        code, text = self.run_check(ENABLE_AZMON_CONNECTION="true", AZMON_CONNECTION_NAME="requested",
                                    LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        self.assertEqual(code, 1, text)
        self.assertIn("AZMON_CONNECTION_ID", text)
        self.assertNotIn("AZMON_CONNECTION_LOOKUP=", text)

    def test_connection_lookup_verifies_named_summary_and_never_guesses_between_matches(self):
        self.caller_type = "user"
        self.workspace["workspaceIdentity"] = {"applicationId": APP, "servicePrincipalId": IDENTITY}
        self.connection.update(displayName="mirror", myRole="Owner")
        self.pages["/connections"] = [{"id": CONNECTION, "displayName": "mirror"}]
        self.pages[f"/connections/{CONNECTION}/roleAssignments"] = []
        del self.pages[CONNECTORS]
        options = dict(ENABLE_AZMON_CONNECTION="true", AZMON_CONNECTION_NAME="mirror",
                       LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn(f"AZMON_CONNECTION_LOOKUP={CONNECTION}", text)
        self.assertIn("2 Owner grant change", text)
        self.pages["/connections"].append(self.connection)
        code, text = self.run_check(**options)
        self.assertEqual(code, 0, text)
        self.assertIn(f"AZMON_CONNECTION_LOOKUP={CONNECTION}", text)
        self.pages["/connections"].append(dict(self.connection, id=SUB))
        code, text = self.run_check(**options)
        self.assertEqual(code, 1, text)
        self.assertIn("AZMON_CONNECTION_ID", text)
        self.assertNotIn("AZMON_CONNECTION_LOOKUP=", text)

    def test_arm_read_errors_distinguish_tls_timeouts_and_non_json_without_echoing_private_details(self):
        with patch.dict(os.environ, self.env), patch.object(azure.bootstrap, "azure_cli_token", return_value="test"):
            arm = azure.ArmReader()
            arm.opener = Mock()
            arm.opener.open.side_effect = [
                urllib.error.URLError(ssl.SSLCertVerificationError("private detail")),
                TimeoutError("private detail"),
                io.StringIO("<html>private detail</html>"),
            ]
            for message in ("certificate", "timed out", "JSON"):
                with self.subTest(message=message), self.assertRaisesRegex(azure.Error, message) as caught:
                    arm.get(DEMO, "2022-09-01", optional=True)
                self.assertNotIn("private detail", str(caught.exception))

    def test_arm_pagination_uses_only_get_and_rejects_a_different_host(self):
        path = ROOT + "/providers/Microsoft.Authorization/permissions"
        with patch.dict(os.environ, self.env), patch.object(azure.bootstrap, "azure_cli_token", return_value="test"):
            arm = azure.ArmReader()
            next_link = azure.ARM + path + "?page=2"
            arm.opener = Mock()
            arm.opener.open.side_effect = [
                io.StringIO(json.dumps({"value": [], "nextLink": next_link})),
                io.StringIO(json.dumps({"value": self.permissions})),
                io.StringIO(json.dumps({"value": [], "nextLink": "https://other.invalid" + path})),
            ]
            self.assertEqual(arm.list(path, "2022-04-01"), self.permissions)
            with self.assertRaisesRegex(azure.Error, "pagination URL"):
                arm.list(path, "2022-04-01")
            self.assertEqual([c.args[0].get_method() for c in arm.opener.open.call_args_list], ["GET"] * 3)
