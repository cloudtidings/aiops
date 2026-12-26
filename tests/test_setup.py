"""Offline orchestration tests: no Azure commands or credentials are used."""

import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("collector_grant", ROOT / "scripts/grant-collector-ingestion.py")
grant = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(grant)
CLIENT = "00000000-0000-0000-0000-000000000001"
TENANT = "00000000-0000-0000-0000-000000000002"
DEPLOYMENT_APP = "00000000-0000-0000-0000-000000000008"
FABRIC_ADMIN = "00000000-0000-0000-0000-000000000009"
RECEIVER = "00000000-0000-0000-0000-00000000000a"
SRE_IDENTITY = "00000000-0000-0000-0000-00000000000b"
LEDGER_APP = "00000000-0000-0000-0000-00000000000c"
TARGET = {"databaseName": "Observability", "queryServiceUri": "https://example.kusto.fabric.microsoft.com"}
RAYFIN_PROBE = ["npx", "--offline", "--no-install", "--package=@microsoft/rayfin-cli@2.1.0",
                "--", "node", "scripts/check-rayfin-storage.mjs"]
RAYFIN_CONFLICT = ("Deployment failed: Fabric API error: 409\n"
                   "   Details: An item with the name {} of type AppBackend already exists in the workspace. "
                   "Please delete the item and retry")
AKS_TIMEOUT = "context deadline exceeded (Client.Timeout exceeded while awaiting headers)"


class GrantTests(unittest.TestCase):
    def client_with_results(self, *payloads):
        client = Mock()
        client.kusto_token_provider.return_value = "test-token"
        client.opener.open.side_effect = [io.StringIO(json.dumps(payload)) for payload in payloads]
        return client

    def count_result(self, count):
        column = {"ColumnName": "Count", "ColumnType": "long", "DataType": "Int64"}
        return {"Tables": [{"Columns": [column], "Rows": [[count]]}]}

    def test_preview_does_not_request_tokens_or_write(self):
        client = Mock()
        with patch("sys.stdout", new=io.StringIO()):
            grant.grant(client, TARGET, CLIENT, TENANT)
        self.assertEqual(client.mock_calls, [])

    def test_retry_reuses_verified_collector_grant(self):
        client = self.client_with_results(self.count_result(1))
        with patch("sys.stdout", new=io.StringIO()):
            grant.grant(client, TARGET, CLIENT, TENANT, apply=True)
        client.execute_schema_commands.assert_not_called()
        client.opener.open.assert_called_once()

    def test_grant_is_verified_by_role_and_exact_application_principal(self):
        client = self.client_with_results(self.count_result(0), self.count_result(1))
        with patch("sys.stdout", new=io.StringIO()):
            grant.grant(client, TARGET, CLIENT, TENANT, apply=True)
        client.execute_schema_commands.assert_called_once()
        command = client.execute_schema_commands.call_args.args[2][0]
        self.assertIn(f"('aadapp={CLIENT};{TENANT}')", command)
        before, after = [json.loads(call.args[0].data) for call in client.opener.open.call_args_list]
        self.assertEqual(before, after)
        self.assertEqual(after["db"], TARGET["databaseName"])
        query = after["csl"]
        self.assertIn('Role =~ strcat("Database ", current_database(), " Ingestor")', query)
        self.assertIn('Role == "Database Ingestor"', query)
        self.assertIn('Role == "Database Observability Ingestor"', query)
        self.assertIn(f'PrincipalFQN =~ "aadapp={CLIENT};{TENANT}"', query)

    def test_unconfirmed_grant_stops_runtime(self):
        client = self.client_with_results(self.count_result(0), self.count_result(0))
        with self.assertRaisesRegex(grant.bootstrap.FabricError, "did not confirm"):
            grant.grant(client, TARGET, CLIENT, TENANT, apply=True)
        client.execute_schema_commands.assert_called_once()

    def test_malformed_or_partial_role_readback_never_authorizes_a_write(self):
        column = {"ColumnName": "Count", "ColumnType": "long"}
        for payload in ({}, {"Tables": [{"Columns": [], "Rows": [[1]]}]},
                        {"Tables": [{"Columns": [dict(column, ColumnType="string")], "Rows": [[1]]}]},
                        {"Tables": [{"Columns": [column, column], "Rows": [[1]]}]},
                        self.count_result(True), self.count_result(-1),
                        dict(self.count_result(1), HasErrors=True)):
            with self.subTest(payload=payload):
                client = self.client_with_results(payload)
                with self.assertRaises(grant.bootstrap.FabricError):
                    grant.grant(client, TARGET, CLIENT, TENANT, apply=True)
                client.execute_schema_commands.assert_not_called()

    def test_invalid_database_is_rejected_before_writes(self):
        client = Mock()
        with self.assertRaisesRegex(grant.bootstrap.FabricError, "database name"):
            grant.grant(client, {**TARGET, "databaseName": "bad'] name"}, CLIENT, TENANT, True)
        self.assertEqual(client.mock_calls, [])


def bash_path(path):
    text = str(path).replace("\\", "/")
    return "/" + text[0].lower() + text[2:] if len(text) > 1 and text[1] == ":" else text


BASH = (str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe")
        if os.name == "nt" else shutil.which("bash"))

FAKE_RUNNER = r'''
import json, os, subprocess, sys
from pathlib import Path
kind, *args = sys.argv[1:]
if "--mirror-operators" not in args:
    assert not any(name.startswith("AIOPS_MIRROR_") for name in os.environ)
if "--setup-missing" not in args and not ("integrate" in args and "--apply" in args):
    assert "SRE_OPERATORS" not in os.environ
assert not {"SRE_CALLER_CLIENT_SECRET", "SRE_TRIGGER_URL", "SRE_TRIGGER_REVIEW_VERIFIED"}.intersection(os.environ)
with open(os.environ["COMMAND_LOG"], "a") as stream:
    stream.write(json.dumps([kind, *args]) + "\n")
if os.environ.get("EXPECT_OPS_PROFILE"):
    if "scripts/check-deployment-permissions.py" in args:
        assert os.environ["OPS_AGENT_PROFILE"] == os.environ["EXPECT_OPS_PROFILE"]
    expected = os.environ["EXPECT_OPS_PROFILE"] if "ops-agent" in args else "deployment-profile"
    assert os.environ.get("AZURE_CONFIG_DIR") == expected, (kind, args)
if kind in os.environ.get("FAIL_TOOLS", "").split():
    sys.exit(7)
if kind == "npx":
    assert os.environ.get("RAYFIN_ENCRYPTION_FALLBACK_ENABLED", "").lower() != "true"
    assert "--encryption-fallback-enabled" not in args
    if "scripts/check-rayfin-storage.mjs" in args and os.environ.get("FAIL_RAYFIN_STORAGE"):
        sys.exit("OS keychain is not available")
    if "up" in args:
        item = args[args.index("--item-name") + 1]
        error = json.loads(os.environ.get("FAKE_RAYFIN_ERRORS", "{}")).get(item)
        if error:
            print(error, file=sys.stderr)
            sys.exit(19)
        if item == os.environ.get("DECLINE_RAYFIN_REUSE"):
            print("Deployment cancelled - existing item was not reused.")
            sys.exit(0)
        entry = {"itemName": item, "fabricItemId": "00000000-0000-0000-0000-00000000000d",
                 "fabricWorkspaceId": args[args.index("--workspace-id") + 1],
                 "fabricTenantId": args[args.index("--tenant") + 1]}
        path = Path("rayfin/.deployments.json")
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"active": "demo", "deployments": {"demo": entry}}))
elif kind == "kubelogin" and args == ["convert-kubeconfig", "--help"]:
    print(os.environ.get("KUBELOGIN_HELP", "--login string: devicecode, azurecli, spn"))
elif kind == "kubelogin":
    config = Path(args[args.index("--kubeconfig") + 1])
    assert config.read_text() == "fresh AKS credentials"
    config.write_text("converted AKS credentials")
elif kind == "kubectl" and args[:2] == ["auth", "can-i"]:
    assert Path(os.environ["KUBECONFIG"]).read_text() == "converted AKS credentials"
    if os.environ.get("FAKE_AKS_CAN_I"):
        checks = json.loads(os.environ["FAKE_AKS_CAN_I"])
        attempt = sum(cmd[:3] == ["kubectl", "auth", "can-i"]
                      for cmd in map(json.loads, Path(os.environ["COMMAND_LOG"]).read_text().splitlines()))
        answer, diagnostic, status = checks[min(attempt, len(checks)) - 1]
        if diagnostic:
            print(diagnostic, file=sys.stderr)
        if answer:
            print(answer)
        sys.exit(status)
    print("yes")
elif (kind == "kubectl" and args[0] == "apply") or (kind == "helm" and args[0] == "upgrade"):
    assert Path(os.environ["KUBECONFIG"]).read_text() == "converted AKS credentials"
    if "rum.enabled=true" in args and os.environ.get("FAIL_RUM"):
        sys.exit("rum-simulator: Progress deadline exceeded")
elif kind == "az":
    if args[:2] in (["bicep", "install"], ["extension", "add"]):
        package = "bicep" if args[0] == "bicep" else args[args.index("--name") + 1]
        if os.environ.get("FAIL_AZ_INSTALL") == package:
            sys.exit("Download failed")
        if os.environ.get("BROKEN_AZ_INSTALL") != package:
            Path(__file__).with_name(package + ".installed").touch()
        sys.exit(0)
    if args[-1:] == ["--help"] or args == ["bicep", "version"]:
        assert os.environ.get("AZURE_EXTENSION_USE_DYNAMIC_INSTALL") == "no"
        if set(args).intersection(os.environ.get("MISSING_AZ_COMMANDS", "").split()):
            package = "amg" if args[0] == "grafana" else args[0]
            if not Path(__file__).with_name(package + ".installed").exists():
                sys.exit(2)
        sys.exit(0)
    if args[:2] == ["account", "show"]:
        print(os.environ["AZURE_TENANT_ID"])
    elif args[:2] == ["aks", "get-credentials"]:
        config = Path(args[args.index("--file") + 1])
        if config.exists():
            sys.exit("A different object named demo-aks-observability already exists in your kubeconfig file.")
        config.write_text("fresh AKS credentials")
        if os.environ.get("FAIL_AKS_CREDENTIALS"):
            sys.exit("AKS credential download failed")
    elif args[:2] == ["provider", "show"]:
        provider = args[args.index("--namespace") + 1]
        registered = os.environ.get("ALREADY_REGISTERED") or any(
            cmd[:3] == ["az", "provider", "register"] and provider in cmd
            for cmd in map(json.loads, Path(os.environ["COMMAND_LOG"]).read_text().splitlines()))
        print("Registered" if registered and not os.environ.get("FAIL_PROVIDER") else "Registering")
    elif args[:2] == ["group", "exists"]:
        name = args[args.index("--name") + 1]
        result = json.loads(os.environ.get("FAKE_GROUP_EXISTS", "{}")).get(name, "false")
        if result == "error":
            print("false")
            sys.exit(7)
        print(result)
    elif args[:3] == ["deployment", "group", "show"]:
        key = args[args.index("--query")+1].split(".")[-2]
        if key == os.environ.get("FAIL_OUTPUT"):
            mode = os.environ.get("FAIL_OUTPUT_MODE", "error")
            if mode == "error":
                print("Unusable output from a failed lookup")
                sys.exit(7)
            if mode == "null":
                print("null")
            sys.exit(0)
        print({
            "collectorIdentityClientId": "00000000-0000-0000-0000-000000000001",
            "tenantId": os.environ["AZURE_TENANT_ID"],
            "collectorIdentityPrincipalId": "00000000-0000-0000-0000-000000000003",
            "collectorIdentityResourceId": "/subscriptions/test/resourceGroups/monitoring/providers/Microsoft.ManagedIdentity/userAssignedIdentities/collector",
            "collectorAppName": "collector",
            "collectorEnvironmentId": "/subscriptions/test/resourceGroups/monitoring/providers/Microsoft.App/managedEnvironments/env",
            "collectorInternalEndpoint": "https://collector.internal.example",
            "demoJobName": "demo-job",
            "grafanaPrincipalId": "00000000-0000-0000-0000-000000000004",
            "grafanaResourceName": "grafana",
            "platformLogAnalyticsWorkspaceId": os.environ.get(
                "FAKE_LAW_ARM_ID", f"/subscriptions/{os.environ['AZURE_SUBSCRIPTION_ID']}/resourceGroups/monitoring"
                "/providers/Microsoft.OperationalInsights/workspaces/aiops-platform-generated"),
            "aksClusterName": "demo-aks-observability",
            "eventHubNamespaceName": "rum-test",
            "eventHubName": "browser-rum",
            "consumerGroupName": "fabric-rum",
            "applicationInsightsResourceName": "rum-insights",
        }[key])
    elif args[:3] == ["deployment", "group", "what-if"]:
        if "--no-pretty-print" not in args:
            print("Resource changes: 1 to create.")
        else:
            print(json.dumps({"status": "Succeeded", "changes": [{"changeType": "Delete" if os.environ.get("FAIL_AKS_PLAN") else "Create"}]}))
    elif "aiops-event-hubs" in args and os.environ.get("EDIT_SETUP_DURING_BROKER"):
        # Only the temporary copy beside this fake CLI is replaced.
        script = Path(__file__).with_name("setup.sh")
        script.write_bytes(b"\n" * script.stat().st_size + b"exit 97\n")
    elif args[:2] == ["containerapp", "show"]:
        print("Succeeded")
    elif args[:3] == ["grafana", "data-source", "create"]:
        source = json.loads(Path(args[args.index("--definition")+1]).read_text())
        assert source["jsonData"]["defaultDatabase"] == os.environ["KUSTO_DATABASE"]
    elif args[:3] == ["grafana", "dashboard", "import"]:
        dashboard = json.loads(Path(args[args.index("--definition")+1]).read_text())
        assert "${DS_FABRIC}" not in json.dumps(dashboard)
        assert "__inputs" not in dashboard
        selector, = [v for v in dashboard["templating"]["list"] if v["name"] == "database"]
        database = os.environ["KUSTO_DATABASE"]
        assert selector["query"] == selector["current"]["text"] == selector["current"]["value"] == database
    elif args[:3] == ["eventhubs", "eventhub", "show"]:
        print("/subscriptions/test/resourceGroups/monitoring/providers/Microsoft.EventHub/namespaces/rum-test/eventhubs/browser-rum")
    elif args[:2] == ["resource", "show"] and "--ids" in args:
        assert args[args.index("--query") + 1] == "location"
        print(os.environ.get("FAKE_LAW_LOCATION", "westus2"))
    elif args[:2] == ["resource", "show"]:
        assert args[args.index("--resource-type") + 1] == "Microsoft.Insights/components"
        assert args[args.index("--name") + 1] == "rum-insights"
        assert args[args.index("--query") + 1] == "properties.ConnectionString"
        print("InstrumentationKey=00000000-0000-0000-0000-000000000000;")
elif kind in ("python", "python3.15", "python3"):
    if args and args[0].endswith("check-deployment-permissions.py"):
        if os.environ.get("ENABLE_AKS") == "true":
            assert os.environ["AKS_CLUSTER"]
        if os.environ.get("ENABLE_SRE_AGENT") == "true":
            assert os.environ["SRE_AGENT_NAME"]
        if os.environ.get("FAIL_PERMISSIONS") == "cancel":
            print("Permission check cancelled.", file=sys.stderr)
            sys.exit(130)
        if os.environ.get("FAIL_PERMISSIONS"):
            print("Permission check: 1 blocker(s), 5 unverified. No resources changed.")
            print("BLOCKED: missing roleAssignments/write")
            sys.exit(1)
        if os.environ.get("LOG_ANALYTICS_WORKSPACE"):
            print("LOG_ANALYTICS_WORKSPACE_EXISTS=" + os.environ.get("FAKE_LAW_EXISTS", "true"))
        if os.environ.get("ENABLE_AZMON_CONNECTION") == "true":
            lookup = "deferred" if os.environ.get("FAKE_LAW_EXISTS") == "false" else "none"
            lookup = os.environ.get("FAKE_AZMON_LOOKUP", os.environ.get("AZMON_CONNECTION_ID") or lookup)
            print("AZMON_CONNECTION_LOOKUP=" + lookup)
        if os.environ.get("PLATFORM_DCR_NAME"):
            print("PLATFORM_DCR_EXISTS=" + os.environ.get("FAKE_DCR_EXISTS", "true"))
    elif args and args[0].endswith("provision-sre-agent.py"):
        stage = args[args.index("--stage") + 1]
        if stage == "plan":
            assert "--apply" not in args and "--live" not in args
            sys.exit(subprocess.run([sys.executable, *args]).returncode)
        if stage == "verify" and "--setup-values" in args:
            assert "--live" in args
            print("SRE_AGENT_IDENTITY_CLIENT_ID=" + os.environ["FAKE_SRE_CLIENT_ID"])
    elif args and args[0].endswith("setup-sre-ledger.py"):
        if "--mirror-operators" in args:
            assert os.environ.get("AIOPS_MIRROR_REFRESH_OPERATORS") or os.environ.get("AIOPS_MIRROR_SHORTCUT_OPERATORS")
            if "--apply" not in args:
                sys.exit(0)
        target = json.loads(Path("output/fabric.local.json").read_text())
        assert os.environ["FABRIC_WORKSPACE_ID"].lower() == target["workspaceId"].lower()
        assert os.environ["KUSTO_CLUSTER_URI"] == target["queryServiceUri"]
        assert os.environ["KUSTO_DATABASE"] == target["databaseName"]
    elif args and args[0].endswith("configure-aiops-agents.py"):
        assert os.environ["SRE_LEDGER_CLIENT_ID"] and os.environ["SRE_AGENT_IDENTITY_CLIENT_ID"]
        assert args[args.index("--item-id") + 1] == "00000000-0000-0000-0000-00000000000d"
        if "unattended" in args:
            assert os.environ["SRE_OPERATORS"] and not sys.stdin.read()
    elif args and args[0].endswith("setup-demo-access.py"):
        if "--prepare-aks" in args:
            assert os.environ["ENABLE_AKS"] == "true" and os.environ["AKS_CLUSTER"] and "--apply" in args
            if os.environ.get("FAIL_AKS_START"):
                assert os.environ["START_AKS_IF_STOPPED"] == "true"
                sys.exit("AKS start failed")
        if "--aks" in args:
            assert os.environ["AKS_CLUSTER"] and "--apply" in args
            if os.environ.get("FAIL_AKS_ACCESS"):
                sys.exit("AKS role assignment not confirmed")
        if os.environ.get("FAIL_DEMO_ACCESS"):
            sys.exit("Demo group Contributor not confirmed")
    elif args and args[0].endswith("bootstrap-fabric.py"):
        target = {"workspaceId": "00000000-0000-0000-0000-000000000005",
                  "queryServiceUri": "https://example.kusto.fabric.microsoft.com",
                  "databaseName": os.environ["KUSTO_DATABASE"]}
        if "--workspace-id" in args:
            target["workspaceId"] = args[args.index("--workspace-id") + 1]
        if "--event-hubs-receiver" in args:
            print(os.environ.get("FAKE_RECEIVER", "00000000-0000-0000-0000-00000000000a"))
            sys.exit(0)
        if "--workspace-only" in args:
            if os.environ.get("FAIL_WORKSPACE_ACCESS"):
                sys.exit("Fabric did not confirm workspace Admin")
            print(target["workspaceId"])
            sys.exit(0)
        if os.environ.get("MISSING_BOOTSTRAP_OUTPUT"):
            del target[os.environ["MISSING_BOOTSTRAP_OUTPUT"]]
        print(json.dumps(target))
    elif args and args[0].endswith("grant-collector-ingestion.py"):
        if os.environ.get("FAIL_GRANT"):
            sys.exit(7)
    elif args and args[0].endswith("deploy-fabric-dashboard.py"):
        print("[]")
    elif args and args[0].endswith("setup-key-vault.py"):
        for key in ("AZURE_KEY_VAULT_NAME", "AZURE_KEY_VAULT_SECRET_NAME", "KEY_VAULT_VNET_RESOURCE_GROUP",
                    "KEY_VAULT_VNET_NAME", "KEY_VAULT_SUBNET_NAME"):
            assert os.environ[key], key
        if os.environ.get("EXPECT_VAULT_INPUT"):
            assert sys.stdin.readline().strip() == "only-for-the-seed-helper"
    elif args and args[0].endswith("create-azmon-connection.py"):
        assert "--json" in args
        assert "--grant-setup-owners" in args
        assert args[args.index("--auth-mode") + 1] == os.environ["AZMON_AUTH_MODE"]
        keys = ["LOG_ANALYTICS_RESOURCE_GROUP", "LOG_ANALYTICS_WORKSPACE", "FABRIC_WORKSPACE_ID",
                "AZURE_DEPLOYMENT_APP_ID", "FABRIC_ADMIN_PRINCIPAL_ID", "FABRIC_ADMIN_PRINCIPAL_TYPE"]
        if os.environ["AZMON_AUTH_MODE"] == "ServicePrincipal":
            keys += ["FABRIC_SP_PROFILE", "KEY_VAULT_READER_PROFILE"]
        for key in keys:
            assert os.environ[key], key
        if os.environ.get("FAKE_AZMON_LOOKUP"):
            assert os.environ["AZMON_CONNECTION_ID"] == os.environ["FAKE_AZMON_LOOKUP"]
        print(json.dumps({"connectionId": "00000000-0000-0000-0000-000000000006",
                          "sourceWorkspaceId": "00000000-0000-0000-0000-000000000007"}))
    elif args and args[0].endswith("create-azmon-mirrored-catalog.py"):
        attempt = args[args.index("--setup-attempt") + 1] if "--setup-attempt" in args else "initial"
        sys.exit(int(os.environ.get("FAKE_CATALOG_" + attempt.upper(), "0")))
    elif args and args[0].endswith("setup-sre-agent.py"):
        stage = args[args.index("--stage") + 1]
        if stage == "data-agent":
            sys.exit(int(os.environ.get("FAKE_DATA_AGENT_STATUS", "0")))
        if stage == "integrate":
            assert args.count("--app") == 1 and args[args.index("--app") + 1].startswith("rti-aiops-app")
            assert args[args.index("--item-id") + 1] == "00000000-0000-0000-0000-00000000000d"
            assert ("--apply" in args) != ("--live" in args)
            if "--live" in args:
                assert not sys.stdin.read()
            sys.exit(int(os.environ.get("FAKE_SRE_STATUS", "3" if "--live" in args else "0")))
    elif args and args[0].endswith("deploy-aiops-monitoring.py") and "--preflight" in args:
        if os.environ.get("FAIL_PREFLIGHT"):
            sys.exit("Cannot read AppRequests")
        if os.environ.get("FAKE_OPTIONAL_INPUT_MISSING"):
            print("AppTraces: not registered; combined queries will report no-data for this source.")
    elif args and args[0].endswith("deploy-aiops-monitoring.py") and "--setup-oncall" in args:
        if os.environ.get("FAIL_ONCALL"):
            sys.exit("Fabric did not confirm OnCallRoster Table Ingestor")
    elif args and args[0].startswith("scripts/"):
        pass
    else:
        sys.exit(subprocess.run([sys.executable, *args]).returncode)
'''


# The fixture supplies the IDs and disables AKS, skipping its dependent switches.
DEFAULT_TARGETS = ("",) * 7
DEFAULT_STAGES = ("",) * 15
DEFAULT_CHOICES = DEFAULT_TARGETS + DEFAULT_STAGES
MIRROR_CHOICES = DEFAULT_TARGETS + (
    "n", "n", "n", "n",  # Grafana, dashboards, demo, schema
    "y", "y", "y", "n",  # Azure Monitor stages and AKS
    "", "", "", "", "", "", "",  # broker, apps, monitoring, agents and grants
)


@unittest.skipUnless(BASH and Path(BASH).is_file(), "Bash is required for offline setup tests")
class SetupTests(unittest.TestCase):
    def run_setup(self, mode="--apply", *, answers=(), rayfin_registries=None, **overrides):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            runner = folder / "runner.py"
            runner.write_text(FAKE_RUNNER)
            for name, kind in (("az", "az"), ("fake-python", "python"),
                               ("python3.15", "python3.15"), ("python3", "python3"),
                               ("helm", "helm"), ("kubectl", "kubectl"), ("kubelogin", "kubelogin"), ("sleep", "sleep"),
                               ("node", "node"), ("npm", "npm"), ("npx", "npx")):
                path = folder / name
                path.write_text(f'#!/usr/bin/env bash\nexec "{bash_path(sys.executable)}" "{bash_path(runner)}" {kind} "$@"\n')
                path.chmod(0o755)
            log = folder / "commands.jsonl"
            env = {key: val for key, val in os.environ.items()
                   if not key.startswith(("ENABLE_", "DEPLOY_", "PROVISION_AKS", "START_AKS_IF_STOPPED", "AZURE_", "FABRIC_",
                                          "RUN_DEMO", "UPDATE_SCHEMA",
                                          "AZMON_", "KEY_VAULT_", "LOG_ANALYTICS_", "WORKSPACE_", "EVENTHOUSE_", "KUSTO_", "ONCALL_",
                                          "OPS_AGENT_", "SRE_", "PLATFORM_DCR_", "RAYFIN_", "AIOPS_MIRROR_"))}
            env.update(AZURE_TENANT_ID=TENANT, AZURE_SUBSCRIPTION_ID=CLIENT,
                       AZURE_DEPLOYMENT_APP_ID=DEPLOYMENT_APP, FABRIC_ADMIN_PRINCIPAL_ID=FABRIC_ADMIN,
                       FABRIC_CAPACITY_ID=CLIENT, RESOURCE_GROUP="monitoring",
                       DEMO_RESOURCE_GROUP="rg-observability-demo-apps",
                       FOUNDATION_DEPLOYMENT="aiops-foundation", RUNTIME_DEPLOYMENT="aiops-runtime",
                       DEMO_DEPLOYMENT="aiops-demo",
                       OUTPUT_DIR=bash_path(folder / "output"), KUBECONFIG="", PYTHON="fake-python",
                       DEPLOY_GRAFANA="false", COMMAND_LOG=str(log), FAKE_SRE_CLIENT_ID=SRE_IDENTITY,
                       FAKE_BIN=bash_path(folder), SETUP_SCRIPT=bash_path(ROOT / "setup.sh"))
            for flag in ("ENABLE_AZMON_IDENTITY", "ENABLE_AZMON_CONNECTION", "ENABLE_AZMON_CATALOG",
                         "ENABLE_AKS", "ENABLE_RUM", "ENABLE_EVENT_HUBS", "ENABLE_APPS",
                         "ENABLE_MONITORING", "ENABLE_SRE_AGENT", "ENABLE_DATA_AGENT",
                         "ENABLE_OPS_AGENT", "ENABLE_SRE_GRANTS", "UPDATE_SCHEMA", "RUN_DEMO"):
                env[flag] = "false"
            env.update(overrides)
            if env["ENABLE_APPS"] == "true":
                # App deployment requires the default output folder. Keep the entire fake run isolated.
                script = folder / "setup.sh"
                shutil.copyfile(ROOT / "setup.sh", script)
                for app in ("rti-aiops", "rti-oncall"):
                    (folder / "apps" / app).mkdir(parents=True)
                for app, registry in (rayfin_registries or {}).items():
                    path = folder / "apps" / app / "rayfin/.deployments.json"
                    path.parent.mkdir()
                    path.write_text(json.dumps(registry), encoding="utf-8")
                env["SETUP_SCRIPT"] = bash_path(script)
                env.pop("OUTPUT_DIR")
            result = subprocess.run(
                [BASH, "-c", 'export PATH="$FAKE_BIN:$PATH"; exec bash "$SETUP_SCRIPT" "$1"', "test", mode],
                env=env, input="".join(f"{answer}\n" for answer in answers), capture_output=True, text=True, timeout=120,
            )
            commands = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            return result, commands

    def test_plan_is_offline(self):
        result, commands = self.run_setup("--plan", AZURE_DEPLOYMENT_APP_ID="", FABRIC_ADMIN_PRINCIPAL_ID="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Azure Contributor", result.stdout)
        self.assertIn("rg-observability-demo-apps", result.stdout)
        self.assertIn("Eventhouse / database: Observability / Observability", result.stdout)
        self.assertIn("ENABLE_AKS_CONTAINER_INSIGHTS=false", result.stdout)
        self.assertEqual(commands, [])

    def test_invalid_eventhouse_targets_stop_before_tools_or_plan_output(self):
        for mode, key, value in (("--plan", "EVENTHOUSE_NAME", "bad name"),
                                 ("--check-permissions", "KUSTO_DATABASE", "db\nother"),
                                 ("--apply", "KUSTO_DATABASE", "db;other")):
            with self.subTest(mode=mode):
                result, commands = self.run_setup(mode, **{key: value})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertNotIn(value, result.stdout + result.stderr)
                self.assertEqual(commands, [])

    def test_plan_checks_database_limits_for_selected_consumers(self):
        for limit, options in ((260, {"ENABLE_AKS": "true"}),
                               (128, {"ENABLE_APPS": "true", "ENABLE_SRE_GRANTS": "true", "ENABLE_AKS": "true"})):
            with self.subTest(limit=limit):
                result, _ = self.run_setup("--plan", KUSTO_DATABASE="a" * limit, **options)
                self.assertEqual(result.returncode, 0, result.stderr)
                for database in ("a" * (limit + 1), "_invalid"):
                    result, commands = self.run_setup("--plan", KUSTO_DATABASE=database, **options)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("KUSTO_DATABASE", result.stderr)
                    self.assertEqual(commands, [])

    def test_workspace_escape_sequences_never_reach_the_plan_or_deployment(self):
        arrows = "\x1b[C\x1b[D"
        for mode, name in (("--plan", arrows), ("--check-permissions", "   "), ("--apply", "Demo" + arrows)):
            with self.subTest(mode=mode):
                result, commands = self.run_setup(mode, WORKSPACE_NAME=name)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("WORKSPACE_NAME", result.stderr)
                self.assertNotIn("\x1b", result.stdout + result.stderr)
                self.assertEqual(commands, [])

        result, commands = self.run_setup(
            "--interactive", answers=DEFAULT_TARGETS[:4] + (arrows, "   ", "Chosen Workspace")
            + DEFAULT_TARGETS[5:] + DEFAULT_STAGES + ("", "no"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("WORKSPACE_NAME [WKS-Observability]"), 3)
        self.assertIn("Chosen Workspace", result.stdout)
        self.assertNotIn("\x1b", result.stdout + result.stderr)
        self.assertEqual(commands, [])

    def test_aks_container_insights_plan_tracks_provisioning_not_fabric_monitoring(self):
        result, commands = self.run_setup("--plan", ENABLE_AKS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ENABLE_AKS_CONTAINER_INSIGHTS=true", result.stdout)
        self.assertIn("START_AKS_IF_STOPPED=false", result.stdout)
        self.assertIn("ContainerLogV2", result.stdout)
        self.assertIn("ENABLE_MONITORING=false", result.stdout)
        self.assertIn("demo-aks-observability", result.stdout)
        self.assertIn("1 to 2", result.stdout)
        self.assertIn("RBAC Cluster Admin", result.stdout)
        self.assertEqual(commands, [])
        result, commands = self.run_setup("--plan", ENABLE_AKS="true", PROVISION_AKS="false", AKS_CLUSTER="existing",
                                          START_AKS_IF_STOPPED="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ENABLE_AKS_CONTAINER_INSIGHTS=false", result.stdout)
        self.assertIn("compute charges", result.stdout)
        self.assertNotIn("ContainerLogV2", result.stdout)
        self.assertNotIn("1 to 2", result.stdout)
        self.assertIn("existing", result.stdout)
        self.assertIn("RBAC Cluster Admin", result.stdout)
        self.assertEqual(commands, [])
        result, commands = self.run_setup("--plan", ENABLE_AKS="true", ENABLE_AKS_CONTAINER_INSIGHTS="yes")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ENABLE_AKS_CONTAINER_INSIGHTS must be true or false", result.stderr)
        self.assertEqual(commands, [])

    def test_log_workspace_plan_is_offline_and_inconclusive_lookup_stops_before_writes(self):
        settings = dict(LOG_ANALYTICS_RESOURCE_GROUP="source-logs", LOG_ANALYTICS_WORKSPACE="shared")
        result, commands = self.run_setup("--plan", **settings)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("source-logs / shared", result.stdout)
        self.assertEqual(commands, [])
        result, commands = self.run_setup(LOG_ANALYTICS_WORKSPACE="shared")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("LOG_ANALYTICS_RESOURCE_GROUP", result.stderr)
        self.assertEqual(commands, [])
        result, commands = self.run_setup(FAKE_LAW_EXISTS="", **settings)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Log Analytics", result.stderr)
        self.assert_read_only_preflight(commands)

    def test_named_platform_rule_plan_is_offline_and_requires_a_verified_lookup(self):
        settings = dict(PLATFORM_DCR_NAME="platform-rule", LOG_ANALYTICS_RESOURCE_GROUP="source-logs",
                        LOG_ANALYTICS_WORKSPACE="shared")
        result, commands = self.run_setup("--plan", **settings)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("source-logs / platform-rule", result.stdout)
        self.assertEqual(commands, [])
        result, commands = self.run_setup(FAKE_DCR_EXISTS="unknown", **settings)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DCR", result.stderr)
        self.assert_read_only_preflight(commands)

    def test_sre_plan_never_offers_a_placeholder_subscription_digest(self):
        result, commands = self.run_setup("--plan", ENABLE_SRE_AGENT="true", AZURE_SUBSCRIPTION_ID="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("AZURE_SUBSCRIPTION_ID", result.stdout)
        self.assertNotIn("SRE_REVIEWED_SHA256=", result.stdout)
        self.assertEqual(commands, [])

    def test_interactive_sre_uses_the_reviewed_plan_for_the_selected_targets(self):
        result, commands = self.run_setup(
            "--interactive", ENABLE_SRE_AGENT="true", SRE_AGENT_NAME="sre-custom",
            ENABLE_SRE_GRANTS="true", SRE_LEDGER_CLIENT_ID=CLIENT,
            answers=("", "rg-custom", "", "EastUS2", "", "", "") + DEFAULT_STAGES + ("", "yes", "yes"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Approve", result.stderr)
        self.assertNotIn("SRE_REVIEWED_SHA256 (", result.stderr)
        self.assertNotIn("SRE_APPROVED_REGION (", result.stderr)
        self.assertIn("SRE Agent sre-custom in rg-custom (eastus2)", result.stdout)
        self.assertIn("SRE Agent Administrator", result.stdout)
        self.assertIn("Cost:", result.stdout)
        self.assertRegex(result.stdout, r"SRE_REVIEWED_SHA256=[0-9a-f]{64}\b")
        digest = result.stdout.split("SRE_REVIEWED_SHA256=")[1].split()[0]
        plan, apply, verify = [cmd for cmd in commands if "scripts/provision-sre-agent.py" in cmd]
        self.assertEqual([cmd[cmd.index("--stage") + 1] for cmd in (plan, apply, verify)], ["plan", "apply", "verify"])
        for cmd in (plan, apply, verify):
            for key, value in (("--subscription-id", CLIENT), ("--tenant-id", TENANT),
                               ("--resource-group", "rg-custom"), ("--location", "EastUS2"), ("--sre-agent", "sre-custom")):
                self.assertEqual(cmd[cmd.index(key) + 1], value)
        self.assertEqual(apply[apply.index("--reviewed-sha256") + 1], digest)
        self.assertEqual(apply[apply.index("--approve-region") + 1], "eastus2")
        self.assertNotIn("SRE_AGENT_IDENTITY_CLIENT_ID", result.stderr)
        self.assertIn(f"SRE_AGENT_IDENTITY_CLIENT_ID={SRE_IDENTITY}", result.stdout)
        grants = next(cmd for cmd in commands if "--agent-identity-client-id" in cmd)
        self.assertLess(commands.index(verify), commands.index(grants))
        self.assertEqual(grants[grants.index("--agent-identity-client-id") + 1], SRE_IDENTITY)
        self.assertEqual(grants[grants.index("--ledger-client-id") + 1], CLIENT)
        self.assertFalse(any("scripts/setup-sre-ledger.py" in cmd for cmd in commands))
        self.assertIn("integration NOT VERIFIED", result.stdout)
        self.assertNotIn("Deployment stages completed", result.stdout)

    def test_ledger_seeding_is_offline_until_confirmed_and_follows_app_deployment_and_grants(self):
        options = dict(ENABLE_APPS="true", ENABLE_SRE_GRANTS="true", ONCALL_PRINCIPAL_ID=CLIENT,
                       SRE_AGENT_IDENTITY_CLIENT_ID=SRE_IDENTITY)
        plan, commands = self.run_setup("--plan", **options)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertIn("365-day", plan.stdout)
        self.assertIn("SRE_LEDGER_CLIENT_SECRET", plan.stdout)
        self.assertIn("AIOPS_KQL_QUERY_URI", plan.stdout)
        self.assertIn("AIOPS_KQL_DATABASE", plan.stdout)
        self.assertEqual(commands, [])

        result, commands = self.run_setup(
            "--interactive", answers=DEFAULT_CHOICES + ("", "", "", "", LEDGER_APP, "yes"), **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        grants = next(i for i, cmd in enumerate(commands) if "grants" in cmd)
        publish = max(i for i, cmd in enumerate(commands) if cmd[0] == "npx" and "rti-aiops-app" in cmd)
        self.assertEqual(commands[publish][commands[publish].index("--tenant") + 1], TENANT)
        seed, = [cmd for cmd in commands if "scripts/setup-sre-ledger.py" in cmd]
        self.assertLess(max(publish, grants), commands.index(seed))
        setup, = [cmd for cmd in commands if "integrate" in cmd]
        self.assertLess(commands.index(seed), commands.index(setup))
        self.assertNotIn("--live", setup)
        self.assertIn("--apply", setup)
        self.assertEqual(setup[setup.index("--ledger-client-id") + 1], LEDGER_APP)
        self.assertEqual(setup[setup.index("--agent-identity-client-id") + 1], SRE_IDENTITY)
        self.assertFalse(any("--setup-missing" in cmd for cmd in commands))
        self.assertIn("SRE Agent configuration checks passed", result.stdout)
        self.assertIn("Trigger execution was not tested", result.stdout)
        self.assertIn("Deployment stages completed", result.stdout)
        self.assertIn("--apply", seed)
        self.assertIn("--with-eventhouse", seed)
        self.assertNotIn("--mirror-operators", seed)
        self.assertNotIn("https://example.kusto.fabric.microsoft.com", seed)
        self.assertIn("setup-sre-agent.py --stage tools --sre-agent sre-aiops --database Observability", result.stdout)
        self.assertIn("setup-sre-agent.py --stage trigger-prompt", result.stdout)
        self.assertIn("setup-sre-agent.py --stage secrets", result.stdout)
        self.assertIn("SRE_TRIGGER_REVIEW_VERIFIED", result.stdout)
        self.assertEqual(seed[seed.index("--item-name") + 1], "rti-aiops-app")
        self.assertEqual(seed[seed.index("--ledger-client-id") + 1], LEDGER_APP)
        self.assertEqual(seed[seed.index("--workspace-id") + 1], "00000000-0000-0000-0000-000000000005")

    def test_unattended_agent_setup_only_receives_approved_operators_after_grants(self):
        options = dict(ENABLE_APPS="true", ENABLE_SRE_GRANTS="true", ONCALL_PRINCIPAL_ID=CLIENT,
                       SRE_AGENT_IDENTITY_CLIENT_ID=SRE_IDENTITY, SRE_LEDGER_CLIENT_ID=LEDGER_APP,
                       SRE_OPERATORS="secret@fixture.test", SRE_TRIGGER_URL="not-an-installer-input",
                       SRE_TRIGGER_REVIEW_VERIFIED="never-forwarded", SRE_CALLER_CLIENT_SECRET="not-used")
        plan, commands = self.run_setup("--plan", **options)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertIn("SRE_OPERATORS", plan.stdout)
        self.assertEqual(commands, [])
        result, commands = self.run_setup(**options)
        self.assertEqual(result.returncode, 3, result.stderr)
        setup, = [cmd for cmd in commands if "--setup-missing" in cmd]
        self.assertIn("unattended", setup)
        self.assertLess(next(i for i, cmd in enumerate(commands) if "grants" in cmd), commands.index(setup))
        check, = [cmd for cmd in commands if "integrate" in cmd]
        self.assertLess(commands.index(setup), commands.index(check))
        self.assertEqual(check[-1], "--live")
        self.assertIn("SRE Agent pending", result.stderr)
        self.assertNotIn("Deployment stages completed", result.stdout)
        retry, = [shlex.split(line) for line in result.stderr.splitlines() if "--stage integrate" in line]
        self.assertEqual(retry, ["fake-python", *check[1:-1], "--apply"])
        self.assertNotIn(options["SRE_OPERATORS"], plan.stdout + result.stdout + result.stderr + repr(commands))

    def test_integration_failure_or_unconfirmed_operator_never_reports_completion(self):
        for status in ("1", "3"):
            result, commands = self.run_setup(
                "--interactive", ENABLE_APPS="true", ENABLE_SRE_GRANTS="true", ONCALL_PRINCIPAL_ID=CLIENT,
                SRE_AGENT_IDENTITY_CLIENT_ID=SRE_IDENTITY, FAKE_SRE_STATUS=status,
                answers=DEFAULT_CHOICES + ("", "", "", "", LEDGER_APP, "yes"),
            )
            with self.subTest(status=status):
                self.assertEqual(result.returncode, int(status), result.stderr)
                self.assertIn("integrate", commands[-1])
                self.assertNotIn("Deployment stages completed", result.stdout)
                self.assertNotIn("configuration checks passed", result.stdout)
                self.assertIn("SRE Agent pending" if status == "3" else "verification failed", result.stderr)

    def test_mirror_operators_are_masked_and_seeded_only_after_app_publication_without_sre(self):
        settings = dict(ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT)
        operators = dict(AIOPS_MIRROR_REFRESH_OPERATORS="refresh@fixture.test",
                         AIOPS_MIRROR_SHORTCUT_OPERATORS="writer@fixture.test")
        plan, commands = self.run_setup("--plan", **settings, **operators)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertEqual(commands, [])
        result, commands = self.run_setup("--interactive", **settings,
                                          answers=DEFAULT_CHOICES + (*operators.values(), "", "", "yes"))
        self.assertEqual(result.returncode, 0, result.stderr)
        for key, value in operators.items():
            self.assertIn(key, plan.stdout)
            self.assertIn(key, result.stderr)
            self.assertNotIn(value, plan.stdout + plan.stderr + result.stdout + result.stderr + repr(commands))
        check, seed = [cmd for cmd in commands if "--mirror-operators" in cmd]
        self.assertNotIn("--apply", check)
        self.assertIn("--apply", seed)
        self.assertIn("--with-eventhouse", seed)
        self.assertNotIn("--ledger-client-id", seed)
        self.assertEqual(seed[seed.index("--item-name") + 1], "rti-aiops-app")
        self.assertLess(max(i for i, cmd in enumerate(commands) if "up" in cmd), commands.index(seed))

    def test_ledger_grants_reject_shared_identities_before_cloud_calls(self):
        for shared in (DEPLOYMENT_APP, SRE_IDENTITY, LEDGER_APP):
            with self.subTest(shared=shared):
                result, commands = self.run_setup(
                    ENABLE_APPS="true", ENABLE_SRE_GRANTS="true", ONCALL_PRINCIPAL_ID=CLIENT,
                    SRE_LEDGER_CLIENT_ID=shared.upper(), SRE_AGENT_IDENTITY_CLIENT_ID=SRE_IDENTITY,
                    SRE_CALLER_CLIENT_ID=LEDGER_APP)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("SRE_LEDGER_CLIENT_ID", result.stderr)
                self.assertFalse(any(cmd[0] in ("az", "npx") or "scripts/check-deployment-permissions.py" in cmd
                                     for cmd in commands))

    def test_invalid_existing_sre_identity_stops_before_deployment(self):
        result, commands = self.run_setup(ENABLE_SRE_GRANTS="true", SRE_LEDGER_CLIENT_ID=LEDGER_APP,
                                          SRE_AGENT_IDENTITY_CLIENT_ID="not-an-application-id")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SRE_AGENT_IDENTITY_CLIENT_ID must be a UUID", result.stderr)
        self.assertFalse(any(cmd[0] == "az" or "scripts/check-deployment-permissions.py" in cmd for cmd in commands))

    def test_declining_sre_review_or_final_confirmation_only_runs_the_offline_plan(self):
        for choices in (("",), ("yes", "no")):
            with self.subTest(choices=choices):
                result, commands = self.run_setup(
                    "--interactive", ENABLE_SRE_AGENT="true", answers=DEFAULT_CHOICES + ("",) + choices,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("cancelled", result.stderr)
                self.assertEqual([cmd[1] for cmd in commands], ["scripts/provision-sre-agent.py"])
                self.assertIn("plan", commands[0])

    def test_sre_apply_requires_approval_for_the_exact_offline_plan_before_any_cloud_calls(self):
        result, commands = self.run_setup("--plan", ENABLE_SRE_AGENT="true", LOCATION="swedencentral")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([cmd[1] for cmd in commands], ["scripts/provision-sre-agent.py"])
        self.assertIn("SRE_APPROVED_REGION=swedencentral", result.stdout)
        digest = result.stdout.split("SRE_REVIEWED_SHA256=")[1].split()[0]
        for changes, key in (({"SRE_REVIEWED_SHA256": ""}, "SRE_REVIEWED_SHA256"),
                             ({"RESOURCE_GROUP": "changed"}, "SRE_REVIEWED_SHA256"),
                             ({"SRE_APPROVED_REGION": "eastus2"}, "SRE_APPROVED_REGION")):
            with self.subTest(changes=changes):
                options = dict(ENABLE_SRE_AGENT="true", LOCATION="swedencentral",
                               SRE_REVIEWED_SHA256=digest, SRE_APPROVED_REGION="swedencentral")
                result, commands = self.run_setup(**{**options, **changes})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertFalse(any(cmd[0] == "az" or "scripts/check-deployment-permissions.py" in cmd
                                     for cmd in commands))

    def test_sre_identity_mismatch_stops_before_grants(self):
        result, commands = self.run_setup(
            "--interactive", ENABLE_SRE_AGENT="true", ENABLE_SRE_GRANTS="true",
            SRE_LEDGER_CLIENT_ID=CLIENT, SRE_AGENT_IDENTITY_CLIENT_ID=DEPLOYMENT_APP,
            answers=DEFAULT_CHOICES + ("", "yes", "yes"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SRE_AGENT_IDENTITY_CLIENT_ID", result.stderr)
        self.assertTrue(any("verify" in cmd for cmd in commands))
        self.assertFalse(any("--agent-identity-client-id" in cmd for cmd in commands))

    def test_grants_without_sre_provisioning_still_need_an_existing_identity(self):
        result, commands = self.run_setup(ENABLE_SRE_GRANTS="true", SRE_LEDGER_CLIENT_ID=CLIENT)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SRE_AGENT_IDENTITY_CLIENT_ID", result.stderr)
        self.assertFalse(any(cmd[0] == "az" for cmd in commands))

    def assert_read_only_preflight(self, commands, *optional_probes):
        self.assertEqual(commands[0][:2], ["python", "-c"])
        self.assertCountEqual(
            [cmd[:2] if cmd[0] == "node" else cmd for cmd in commands[1:-1]],
            [["az", "bicep", "version"], ["az", "containerapp", "show", "--help"], *optional_probes],
        )
        self.assertEqual(commands[-1][:2], ["python", "scripts/check-deployment-permissions.py"])

    def test_standalone_check_probes_selected_dependencies_before_permissions_without_deployment_inputs(self):
        result, commands = self.run_setup("--check-permissions", ENABLE_APPS="true", ENABLE_MONITORING="true",
                                          ENABLE_AKS="true", START_AKS_IF_STOPPED="true", ENABLE_RUM="true", ENABLE_EVENT_HUBS="true",
                                          DEPLOY_GRAFANA="true", ENABLE_SRE_AGENT="true", ENABLE_SRE_GRANTS="true",
                                          RUN_DEMO="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_read_only_preflight(
            commands, ["az", "containerapp", "job", "start", "--help"],
            ["az", "grafana", "data-source", "list", "--help"],
            ["az", "resource", "show", "--help"],
            ["kubectl", "version", "--client"], ["kubelogin", "convert-kubeconfig", "--help"],
            ["helm", "version", "--short"], ["node", "-e"], ["npm", "--version"], RAYFIN_PROBE,
        )
        self.assertIn("Microsoft.ContainerService", commands[-1])
        self.assertIn("Microsoft.EventHub", commands[-1])

    def test_rayfin_storage_failure_blocks_apps_before_cloud_access(self):
        result, commands = self.run_setup(
            ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, FAIL_RAYFIN_STORAGE="true",
            RAYFIN_ENCRYPTION_FALLBACK_ENABLED="true",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OS keychain is not available", result.stderr)
        self.assertIn("keytar", result.stderr)
        self.assertIn("No cloud resources changed", result.stderr)
        self.assertEqual([cmd for cmd in commands if cmd[0] == "npx"], [RAYFIN_PROBE])
        self.assertFalse(any("scripts/check-deployment-permissions.py" in cmd or "--apply" in cmd
                             or "ci" in cmd or cmd[:2] == ["az", "account"] for cmd in commands))

    def test_unusable_aks_tools_and_wrong_kubelogin_stop_all_modes_before_cloud_access(self):
        for mode in ("--check-permissions", "--apply", "--interactive"):
            with self.subTest(mode=mode):
                result, commands = self.run_setup(
                    mode, ENABLE_AKS="true", AKS_ADMIN_PRINCIPAL_ID=CLIENT,
                    answers=DEFAULT_TARGETS + ("",) * 19 + ("", "", "yes"),
                    FAIL_TOOLS="kubectl helm", KUBELOGIN_HELP="--login string: other",
                )
                self.assertNotEqual(result.returncode, 0)
                for tool in ("kubectl", "kubelogin", "azurecli", "helm"):
                    self.assertIn(tool, result.stderr)
                self.assertFalse(any("scripts/check-deployment-permissions.py" in cmd for cmd in commands))
                self.assertTrue(all(cmd == ["az", "bicep", "version"] or "--help" in cmd
                                    for cmd in commands if cmd[0] == "az"))

    def test_monitoring_needs_node_but_not_app_or_aks_tools(self):
        result, commands = self.run_setup("--check-permissions", ENABLE_OPS_AGENT="true",
                                          FAIL_TOOLS="node npm npx helm kubectl kubelogin")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Node.js 24+", result.stderr)
        self.assertFalse(any(cmd[0] in ("npm", "npx", "helm", "kubectl", "kubelogin")
                             or "scripts/check-deployment-permissions.py" in cmd for cmd in commands))

    def test_permission_check_installs_and_rechecks_missing_azure_tools_in_deployment_profile(self):
        result, commands = self.run_setup(
            "--check-permissions", DEPLOY_GRAFANA="true", ENABLE_AKS="true", ENABLE_RUM="true", RUN_DEMO="true",
            MISSING_AZ_COMMANDS="bicep containerapp grafana", AZURE_CONFIG_DIR="deployment-profile",
            OPS_AGENT_PROFILE="ops user", EXPECT_OPS_PROFILE="ops user",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(commands[-1][:2], ["python", "scripts/check-deployment-permissions.py"])
        self.assertFalse(any("application-insights" in cmd or "app-insights" in cmd for cmd in commands))
        for install, probe in (
            (["bicep", "install"], ["bicep", "version"]),
            (["extension", "add", "--name", "containerapp", "--yes"], ["containerapp", "show", "--help"]),
            (["extension", "add", "--name", "amg", "--yes"], ["grafana", "data-source", "list", "--help"]),
        ):
            self.assertEqual(commands.count(["az", *install]), 1)
            index = commands.index(["az", *install])
            self.assertEqual(commands[index - 1], ["az", *probe])
            self.assertEqual(commands[index + 1], ["az", *probe])

    def test_failed_or_ineffective_azure_install_blocks_before_cloud_access(self):
        for mode, command, failure in (
            ("--apply", "bicep", {"FAIL_AZ_INSTALL": "bicep"}),
            ("--interactive", "containerapp", {"BROKEN_AZ_INSTALL": "containerapp"}),
        ):
            with self.subTest(mode=mode):
                result, commands = self.run_setup(
                    mode, answers=DEFAULT_CHOICES + ("", "yes"), MISSING_AZ_COMMANDS=command, **failure,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("BLOCKED:", result.stderr)
                self.assertIn(command, result.stderr)
                self.assertTrue(any(cmd[1:3] in (["bicep", "install"], ["extension", "add"]) for cmd in commands))
                self.assertFalse(any("scripts/check-deployment-permissions.py" in cmd for cmd in commands))

    def test_permission_failure_precedes_profile_changes_workspace_and_all_writes(self):
        for mode in ("--apply", "--interactive", "--check-permissions"):
            with self.subTest(mode=mode):
                result, commands = self.run_setup(mode, answers=DEFAULT_CHOICES + ("", "yes"), FAIL_PERMISSIONS="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Permission check: 1 blocker(s), 5 unverified. No resources changed.\n"
                              "BLOCKED: missing roleAssignments/write", result.stderr)
                self.assertEqual((result.stdout + result.stderr).count("BLOCKED:"), 1)
                self.assert_read_only_preflight(commands)

    def test_permission_cancellation_stops_apply_without_reporting_a_failed_check(self):
        result, commands = self.run_setup("--apply", FAIL_PERMISSIONS="cancel")
        self.assertEqual(result.returncode, 130, result.stderr)
        self.assertEqual(result.stderr.count("Permission check cancelled."), 1)
        self.assertNotIn("Permission check failed", result.stderr)
        self.assert_read_only_preflight(commands)

    def test_interactive_stage_choices_need_explicit_confirmation_before_running_tools(self):
        answers = MIRROR_CHOICES + ("", "source-logs", "logs", "", "mirror", "catalog", "y", "y")
        for confirmation in (("",), ("no",), ()):
            with self.subTest(confirmation=confirmation):
                result, commands = self.run_setup(
                    "--interactive", answers=answers + confirmation,
                    LOCATION="", DEPLOY_GRAFANA="true", ENABLE_AKS="true",
                )
                self.assertEqual(commands, [])
                self.assertIn("LOCATION [australiaeast]", result.stderr)
                self.assertIn("WORKSPACE_NAME [WKS-Observability]", result.stderr)
                self.assertNotIn("Components [", result.stderr)
                self.assertIn("DEPLOY_GRAFANA [Y/n]", result.stderr)
                self.assertIn("DEPLOY_GRAFANA=false", result.stdout)
                self.assertIn("ENABLE_AKS=false", result.stdout)
                self.assertIn("ENABLE_OPS_AGENT=false", result.stdout)
                self.assertNotIn("OPS_AGENT_PROFILE", result.stderr)
                self.assertIn("LOG_ANALYTICS_WORKSPACE", result.stderr)
                self.assertIn("Mirror all current and future tables", result.stdout)
                self.assertIn("Apply this deployment?", result.stderr)
                self.assertIn("cancelled", result.stderr)
                self.assertEqual(result.returncode, 0 if confirmation else 1)

    def test_interactive_mirrors_with_workspace_identity_before_setting_up_ops_agent(self):
        result, commands = self.run_setup(
            "--interactive", answers=MIRROR_CHOICES + ("", "source-logs", "logs", "", "mirror", "catalog",
                                                       "ops user", "yes", "yes", "yes"),
            ENABLE_OPS_AGENT="", AZURE_CONFIG_DIR="deployment-profile", EXPECT_OPS_PROFILE="ops user",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ENABLE_OPS_AGENT [Y/n]", result.stderr)
        self.assertIn("ENABLE_OPS_AGENT=true", result.stdout)
        self.assertIn("AppRequests", result.stdout)
        self.assertIn("OPS_AGENT_PROFILE", result.stderr)
        self.assertIn("AZMON_AUTH_MODE=WorkspaceIdentity", result.stdout)
        self.assertNotIn("FABRIC_SP_PROFILE", result.stderr)
        self.assertNotIn("KEY_VAULT", result.stderr)
        mirror = [cmd for cmd in commands if "--auth-mode" in cmd]
        self.assertEqual([cmd[1] for cmd in mirror], ["scripts/setup-azmon-deployment-identity.py",
                         "scripts/create-azmon-connection.py", "scripts/create-azmon-mirrored-catalog.py",
                         "scripts/create-azmon-mirrored-catalog.py"])
        self.assertTrue(all("--all-tables" in cmd for cmd in mirror[2:]))
        preflight = next(i for i, cmd in enumerate(commands) if "--preflight" in cmd)
        self.assertLess(commands.index(mirror[2]), preflight)
        self.assertLess(preflight, next(i for i, cmd in enumerate(commands) if "--install-kql" in cmd))
        stages = [cmd[cmd.index("--stage") + 1] for cmd in commands if "--stage" in cmd]
        self.assertEqual(stages, ["kql", "ops-agent"])

    def test_interactive_validates_ids_and_passes_confirmed_settings_to_deployment(self):
        result, commands = self.run_setup(
            "--interactive", AZURE_TENANT_ID="", AZURE_SUBSCRIPTION_ID="", FABRIC_CAPACITY_ID="",
            AZURE_DEPLOYMENT_APP_ID="", FABRIC_ADMIN_PRINCIPAL_ID="", ENABLE_AZMON_CONNECTION="true",
            answers=("not-a-uuid", TENANT, CLIENT, CLIENT, DEPLOYMENT_APP, FABRIC_ADMIN,
                     "Group", "rg-platform", "rg-demo", "westus2", "Chosen Workspace", "", "MyDB")
                    + DEFAULT_STAGES + ("1", "n", "source-logs", "logs", "sp profile", "reader", CLIENT, "yes"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("AZURE_TENANT_ID must be a UUID", result.stderr)
        self.assertIn("AZMON_AUTH_MODE=ServicePrincipal", result.stdout)
        self.assertNotIn("AZURE_KEY_VAULT_SECRET_NAME", result.stderr)
        self.assertIn("Chosen Workspace", result.stdout)
        self.assertIn("MyDB", result.stdout)
        access = next(cmd for cmd in commands if "--workspace-only" in cmd)
        for option, value in (("--workspace-name", "Chosen Workspace"), ("--database-name", "MyDB"),
                              ("--deployment-app-id", DEPLOYMENT_APP), ("--admin-principal-id", FABRIC_ADMIN),
                              ("--admin-principal-type", "Group")):
            self.assertEqual(access[access.index(option) + 1], value)
        self.assertTrue(any("scripts/create-azmon-connection.py" in cmd for cmd in commands))
        self.assertTrue(any("rg-demo" in cmd and "location=westus2" in cmd for cmd in commands))

    def test_interactive_skips_aks_dependents_and_keeps_recipients_private(self):
        targets = ("",) * 5 + ("Telemetry", "")
        stages = ("n", "y", "y", "n",  # Grafana, dashboards, demo, schema
                  "n", "n", "n", "n",  # Azure Monitor stages and AKS
                  "n", "n", "y", "n", "n", "n", "n")  # broker, apps, monitoring, agents and grants
        recipients = ("email@example.org", "teams@example.org")
        result, commands = self.run_setup(
            "--interactive", answers=targets + stages + ("n",) + recipients + ("no",),
            ENABLE_AKS="true", ENABLE_RUM="true", AIOPS_EMAIL="", AIOPS_TEAMS="",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Eventhouse / database: Telemetry / Telemetry", result.stdout)
        self.assertEqual(commands, [])
        self.assertIn("ENABLE_RUM=false", result.stdout)
        self.assertNotIn("ENABLE_AKS_CONTAINER_INSIGHTS", result.stderr)
        self.assertNotIn("START_AKS_IF_STOPPED", result.stderr)
        self.assertIn("RUN_DEMO=true", result.stdout)
        self.assertIn("ENABLE_MONITORING=true", result.stdout)
        self.assertIn("AIOPS_EMAIL", result.stderr)
        for address in recipients:
            self.assertNotIn(address, result.stdout + result.stderr)

    def test_workspace_identities_required_without_azure_monitor_before_cloud_calls(self):
        for name, value in (("AZURE_DEPLOYMENT_APP_ID", ""), ("FABRIC_ADMIN_PRINCIPAL_ID", ""),
                            ("FABRIC_ADMIN_PRINCIPAL_ID", "not-a-uuid"), ("FABRIC_ADMIN_PRINCIPAL_TYPE", "ServicePrincipal")):
            with self.subTest(name=name, value=value):
                result, commands = self.run_setup(**{name: value})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                self.assertEqual(commands, [])

    def test_unverified_workspace_access_stops_before_preflight_or_provider_registration(self):
        result, commands = self.run_setup(ENABLE_DATA_AGENT="true", FAIL_WORKSPACE_ACCESS="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not confirm workspace Admin", result.stderr)
        self.assertFalse(any("--preflight" in cmd or cmd[:3] == ["az", "provider", "register"] for cmd in commands))

    def test_default_python_prefers_315_over_unversioned_python3(self):
        result, commands = self.run_setup("--check-permissions", PYTHON="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(commands[0][0], "python3.15")

    def test_baseline_registers_providers_and_separates_job_after_grant(self):
        result, commands = self.run_setup(RUN_DEMO="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        access, items = [cmd for cmd in commands if len(cmd) > 1 and cmd[1].endswith("bootstrap-fabric.py")]
        self.assertIn("--workspace-only", access)
        self.assertNotIn("--workspace-id", access)
        self.assertEqual(access[access.index("--deployment-app-id") + 1], DEPLOYMENT_APP)
        self.assertEqual(access[access.index("--admin-principal-id") + 1], FABRIC_ADMIN)
        self.assertEqual(access[access.index("--admin-principal-type") + 1], "User")
        self.assertEqual(items[items.index("--workspace-id") + 1], "00000000-0000-0000-0000-000000000005")
        self.assertEqual(items[items.index("--eventhouse-name") + 1], "Observability")
        self.assertEqual(items[items.index("--database-name") + 1], "Observability")
        registered = [cmd[cmd.index("--namespace") + 1] for cmd in commands
                      if cmd[:3] == ["az", "provider", "register"]]
        self.assertEqual(registered, ["Microsoft.ManagedIdentity", "Microsoft.Dashboard", "Microsoft.App",
                                      "Microsoft.OperationalInsights", "Microsoft.Insights", "Microsoft.Fabric"])
        grant_index = next(i for i, cmd in enumerate(commands) if len(cmd) > 1 and cmd[1].endswith("grant-collector-ingestion.py"))
        deployments = [(i, cmd) for i, cmd in enumerate(commands) if cmd[:4] == ["az", "deployment", "group", "create"]]
        runtime_index, runtime = next((i, cmd) for i, cmd in deployments if "aiops-runtime" in cmd)
        self.assertLess(grant_index, runtime_index)
        self.assertIn("deployDemoJob=false", runtime)
        self.assertFalse(any(arg.startswith("logAnalyticsWorkspaceName=") for arg in runtime))
        self.assertFalse(any(arg.startswith("platformDcrName=") for arg in runtime))
        self.assertIn("kustoDatabase=Observability", runtime)
        demo = next(cmd for _, cmd in deployments if "aiops-demo" in cmd)
        self.assertEqual(demo[demo.index("--resource-group") + 1], "rg-observability-demo-apps")
        self.assertIn("environmentId=/subscriptions/test/resourceGroups/monitoring/providers/Microsoft.App/managedEnvironments/env", demo)
        start = next(cmd for cmd in commands if cmd[:5] == ["az", "containerapp", "job", "start", "--name"])
        self.assertEqual(start[start.index("--resource-group") + 1], "rg-observability-demo-apps")
        self.assertFalse(any("provision-sre-agent.py" in " ".join(cmd) for cmd in commands))

    def test_provider_failure_stops_before_resource_creation(self):
        result, commands = self.run_setup(FAIL_PROVIDER="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not Registered", result.stderr)
        self.assertFalse(any(cmd[:3] == ["az", "group", "create"] for cmd in commands))

    def test_registered_providers_do_not_require_registration_rights_again(self):
        result, commands = self.run_setup(ALREADY_REGISTERED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(cmd[:3] == ["az", "provider", "register"] for cmd in commands))

    def test_only_missing_groups_are_created_before_bicep(self):
        groups = ("rg-platform", "rg-workloads")
        for existing in ((), ("rg-platform",), ("rg-workloads",), groups):
            with self.subTest(existing=existing):
                result, commands = self.run_setup(
                    RESOURCE_GROUP=groups[0], DEMO_RESOURCE_GROUP=groups[1], LOCATION="westus2",
                    FAKE_GROUP_EXISTS=json.dumps(dict.fromkeys(existing, "true")),
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                first_deploy = next(i for i, cmd in enumerate(commands)
                                    if cmd[:4] == ["az", "deployment", "group", "create"])
                grant, = [i for i, cmd in enumerate(commands) if cmd[1:] == ["scripts/setup-demo-access.py", "--apply"]]
                self.assertLess(grant, first_deploy)
                creates = [cmd for cmd in commands if cmd[:3] == ["az", "group", "create"]]
                self.assertCountEqual([cmd[cmd.index("--name") + 1] for cmd in creates],
                                      [name for name in groups if name not in existing])
                for cmd in creates:
                    self.assertEqual(cmd[cmd.index("--location") + 1], "westus2")
                    self.assertLess(commands.index(cmd), grant)

    def test_unconfirmed_demo_access_stops_before_bicep(self):
        result, commands = self.run_setup(FAIL_DEMO_ACCESS="true", ALREADY_REGISTERED="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Demo group Contributor not confirmed", result.stderr)
        self.assertFalse(any(cmd[:3] == ["az", "deployment", "group"] for cmd in commands))

    def test_failed_or_invalid_group_lookup_stops_before_creation(self):
        for response in ("error", "", "unknown"):
            with self.subTest(response=response):
                result, commands = self.run_setup(FAKE_GROUP_EXISTS=json.dumps({"monitoring": response}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("monitoring", result.stderr)
                self.assertFalse(any(cmd[:3] == ["az", "group", "create"] for cmd in commands))
                self.assertFalse(any(cmd[:3] == ["az", "deployment", "group"] for cmd in commands))

    def test_grant_failure_stops_before_collector_runtime(self):
        result, commands = self.run_setup(FAIL_GRANT="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("aiops-runtime" in cmd for cmd in commands))

    def test_failed_or_missing_foundation_outputs_stop_before_eventhouse_bootstrap(self):
        for mode in ("error", "empty", "null"):
            with self.subTest(mode=mode):
                result, commands = self.run_setup(FAIL_OUTPUT="collectorIdentityClientId", FAIL_OUTPUT_MODE=mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("collectorIdentityClientId", result.stderr)
                self.assertFalse(any(len(cmd) > 1 and cmd[1].endswith("bootstrap-fabric.py")
                                     and "--workspace-only" not in cmd for cmd in commands))

    def test_missing_fabric_output_stops_before_ingestion_grant_and_runtime(self):
        result, commands = self.run_setup(MISSING_BOOTSTRAP_OUTPUT="queryServiceUri")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("queryServiceUri", result.stderr)
        self.assertFalse(any(len(cmd) > 1 and cmd[1].endswith("grant-collector-ingestion.py") for cmd in commands))
        self.assertFalse(any("aiops-runtime" in cmd for cmd in commands))

    def test_optional_prerequisites_fail_before_cloud_calls(self):
        result, commands = self.run_setup(ENABLE_AKS="true", PROVISION_AKS="false", AKS_CLUSTER="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AKS_CLUSTER", result.stderr)
        self.assertFalse(any(cmd[0] == "az" for cmd in commands))

    def test_invalid_integration_ids_and_principal_types_stop_before_tool_calls(self):
        catalog = dict(ENABLE_AZMON_CATALOG="true", LOG_ANALYTICS_RESOURCE_GROUP="logs",
                       LOG_ANALYTICS_WORKSPACE="source", AZMON_CATALOG_NAME="mirror")
        for key, settings in (
            ("GRAFANA_ADMIN_PRINCIPAL_ID", dict(DEPLOY_GRAFANA="true")),
            ("GRAFANA_ADMIN_PRINCIPAL_TYPE", dict(DEPLOY_GRAFANA="true", GRAFANA_ADMIN_PRINCIPAL_ID=CLIENT)),
            ("AKS_ADMIN_PRINCIPAL_TYPE", dict(ENABLE_AKS="true", AKS_ADMIN_PRINCIPAL_ID=CLIENT)),
            ("AZMON_CONNECTION_ID", dict(catalog, LOG_ANALYTICS_WORKSPACE_ID=CLIENT)),
            ("LOG_ANALYTICS_WORKSPACE_ID", dict(catalog, AZMON_CONNECTION_ID=CLIENT)),
        ):
            with self.subTest(key=key):
                result, commands = self.run_setup(**settings, **{key: "invalid"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertEqual(commands, [])

    def test_app_grants_require_an_explicit_user_or_group_before_cloud_calls(self):
        for values in ({"ONCALL_ACCESS_CONFIRMED": "true"}, {"ONCALL_PRINCIPAL_ID": "bad-id"},
                       {"ONCALL_PRINCIPAL_ID": CLIENT, "ONCALL_PRINCIPAL_TYPE": "ServicePrincipal"}):
            with self.subTest(values=values):
                result, commands = self.run_setup(ENABLE_APPS="true", **values)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ONCALL_PRINCIPAL_", result.stderr)
                self.assertFalse(any(cmd[0] == "az" for cmd in commands))

        result, commands = self.run_setup(
            "--interactive", ENABLE_APPS="true",
            answers=DEFAULT_CHOICES + ("", "", "", "User", "bad-id", CLIENT, "no"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ONCALL_PRINCIPAL_ID must be a UUID", result.stderr)
        self.assertIn(f"User {CLIENT}", result.stdout)
        self.assertNotIn("Have you verified", result.stderr)
        self.assertEqual(commands, [])

    def test_failed_oncall_verification_stops_before_app_publication(self):
        result, commands = self.run_setup(ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT,
                                          ONCALL_PRINCIPAL_TYPE="User", FAIL_ONCALL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Table Ingestor", result.stderr)
        self.assertIn("On-call access setup failed", result.stderr)
        self.assertFalse(any("aiops-runtime" in cmd for cmd in commands))
        self.assertEqual([cmd for cmd in commands if cmd[0] in ("npm", "npx")],
                         [["npm", "--version"], RAYFIN_PROBE])

    def test_rayfin_restores_matching_functions_workers_before_publishing(self):
        result, commands = self.run_setup(ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        publish = next(i for i, cmd in enumerate(commands) if cmd[0] == "npx" and "up" in cmd)
        cli = next(arg for arg in commands[publish] if arg.startswith("@microsoft/rayfin-cli@"))
        version = cli.rsplit("@", 1)[1]
        worker = "@microsoft/fabric-user-data-functions"
        for app in ("rti-oncall", "rti-aiops"):
            with self.subTest(app=app):
                prefix = f"{app}/packages/functions"
                self.assertIn(["npm", "ci", "--ignore-scripts", "--prefix", prefix], commands[:publish])
                folder = ROOT / "apps" / prefix
                manifest = json.loads((folder / "package.json").read_text(encoding="utf-8"))
                lock = json.loads((folder / "package-lock.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["dependencies"][worker], version)
                self.assertEqual(lock["packages"][f"node_modules/{worker}"]["version"], version)
                self.assertTrue((folder / "host.json").is_file())

    def test_rayfin_conflicts_use_one_stable_alternate_per_app_for_live_deploy_and_ledger(self):
        workspace = "ABCDEF01-0000-0000-0000-000000000005"
        stale = {"fabricWorkspaceId": workspace.lower(), "fabricTenantId": TENANT,
                 "fabricItemId": CLIENT, "itemName": "rti-oncall"}
        errors = {name: RAYFIN_CONFLICT.format(name) for name in ("rti-oncall", "rti-aiops-app")}
        result, commands = self.run_setup(
            ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="true", WORKSPACE_ID=workspace,
            ENABLE_SRE_GRANTS="true", SRE_AGENT_IDENTITY_CLIENT_ID=SRE_IDENTITY, SRE_LEDGER_CLIENT_ID=LEDGER_APP,
            rayfin_registries={"rti-oncall": {"active": "demo", "deployments": {"demo": stale}}},
            FAKE_RAYFIN_ERRORS=json.dumps(errors),
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stderr.count("Retrying once"), 2)
        publish = [cmd for cmd in commands if cmd[0] == "npx" and "up" in cmd]
        oncall, aiops = "rti-oncall-abcdef01", "rti-aiops-app-abcdef01"
        self.assertEqual([cmd[cmd.index("--item-name") + 1] for cmd in publish],
                         ["rti-oncall", oncall, "rti-aiops-app", aiops, oncall, aiops])
        for cmd in publish:
            self.assertEqual(cmd[cmd.index("--workspace-id") + 1].lower(), workspace.lower())
            self.assertEqual(cmd[cmd.index("--tenant") + 1], TENANT)
            self.assertNotIn("--yes", cmd)
        seed, = [cmd for cmd in commands if "scripts/setup-sre-ledger.py" in cmd]
        self.assertEqual(seed[seed.index("--item-name") + 1], aiops)
        check, = [cmd for cmd in commands if "integrate" in cmd]
        self.assertEqual(check[check.index("--app") + 1], aiops)

    def test_rayfin_rerun_reuses_only_the_selected_workspaces_alternate(self):
        workspace = "00000000-0000-0000-0000-000000000005"
        other = {"fabricWorkspaceId": CLIENT, "fabricTenantId": TENANT,
                 "fabricItemId": RECEIVER, "itemName": "rti-oncall-00000000"}
        selected = dict(other, fabricWorkspaceId=workspace, fabricItemId=FABRIC_ADMIN)
        result, commands = self.run_setup(
            ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="true",
            rayfin_registries={
                "rti-oncall": {"active": "other", "deployments": {"other": other, "demo": selected}},
                "rti-aiops": {"active": "other", "deployments": {"other": dict(other, itemName="rti-aiops-app-00000000")}},
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Retrying", result.stderr)
        self.assertEqual([cmd[cmd.index("--item-name") + 1] for cmd in commands if cmd[0] == "npx" and "up" in cmd],
                         ["rti-oncall-00000000", "rti-aiops-app"] * 2)

    def test_rayfin_unverified_registry_stops_before_publication(self):
        entry = {"fabricWorkspaceId": "00000000-0000-0000-0000-000000000005", "fabricTenantId": TENANT,
                 "fabricItemId": CLIENT, "itemName": "rti-oncall-00000000"}
        for invalid in (dict(entry, fabricTenantId=CLIENT), dict(entry, itemName="rti-aiops-app-00000000")):
            with self.subTest(entry=invalid):
                result, commands = self.run_setup(
                    ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="true",
                    rayfin_registries={"rti-oncall": {"active": "demo", "deployments": {"demo": invalid}}},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Cannot verify the Rayfin deployment", result.stderr)
                self.assertFalse(any(cmd[0] == "npx" and "up" in cmd for cmd in commands))

    def test_rayfin_second_conflict_stops_before_live_configuration(self):
        names = ["rti-oncall", "rti-oncall-00000000"]
        result, commands = self.run_setup(
            ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="true",
            FAKE_RAYFIN_ERRORS=json.dumps({name: RAYFIN_CONFLICT.format(name) for name in names}),
        )
        self.assertEqual(result.returncode, 19, result.stderr)
        self.assertIn(RAYFIN_CONFLICT.format(names[1]), result.stderr)
        self.assertEqual(result.stderr.count("Setup failed at line"), 1, result.stderr)
        self.assertEqual([cmd[cmd.index("--item-name") + 1] for cmd in commands if cmd[0] == "npx" and "up" in cmd], names)
        self.assertFalse(any("scripts/configure-mock-live.py" in cmd for cmd in commands))

    def test_rayfin_declined_retry_does_not_configure_the_stale_deployment(self):
        stale = {"fabricWorkspaceId": "00000000-0000-0000-0000-000000000005", "fabricTenantId": TENANT,
                 "fabricItemId": CLIENT, "itemName": "rti-oncall"}
        result, commands = self.run_setup(
            ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="true",
            rayfin_registries={"rti-oncall": {"active": "demo", "deployments": {"demo": stale}}},
            FAKE_RAYFIN_ERRORS=json.dumps({"rti-oncall": RAYFIN_CONFLICT.format("rti-oncall")}),
            DECLINE_RAYFIN_REUSE="rti-oncall-00000000",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Deployment cancelled", result.stdout)
        self.assertFalse(any("scripts/configure-mock-live.py" in cmd for cmd in commands))

    def test_failed_rayfin_publication_reports_once_and_stops_before_configuration(self):
        conflict = RAYFIN_CONFLICT.format("rti-oncall")
        for message in ("Rayfin publication failed", conflict.replace("409", "403"),
                        conflict.replace("AppBackend", "Notebook"), RAYFIN_CONFLICT.format("other")):
            with self.subTest(message=message):
                result, commands = self.run_setup(
                    ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="true",
                    FAKE_RAYFIN_ERRORS=json.dumps({"rti-oncall": message}),
                )
                self.assertEqual(result.returncode, 19, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stderr.count("Setup failed at line"), 1, result.stderr)
                self.assertEqual(sum(cmd[0] == "npx" and "up" in cmd for cmd in commands), 1)
                self.assertFalse(any("scripts/configure-mock-live.py" in cmd for cmd in commands))

    def test_failed_monitoring_read_blocks_agent_after_database_bootstrap(self):
        result, commands = self.run_setup(ENABLE_DATA_AGENT="true", FAIL_PREFLIGHT="true",
                                          WORKSPACE_NAME="Custom Workspace", WORKSPACE_ID=CLIENT,
                                          FABRIC_ADMIN_PRINCIPAL_TYPE="Group", KUSTO_DATABASE="CustomDB")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot read AppRequests", result.stderr)
        access = next(cmd for cmd in commands if "--workspace-only" in cmd)
        database = next(cmd for cmd in commands if "scripts/bootstrap-fabric.py" in cmd and "--workspace-only" not in cmd)
        check = next(cmd for cmd in commands if "--preflight" in cmd)
        self.assertLess(commands.index(access), commands.index(database))
        self.assertLess(commands.index(database), commands.index(check))
        self.assertEqual(access[access.index("--workspace-id") + 1], CLIENT)
        self.assertEqual(access[access.index("--admin-principal-type") + 1], "Group")
        self.assertIn("monitoring", check)
        self.assertNotIn("apps", check)
        self.assertNotIn("--apply", check)
        self.assertEqual(check[check.index("--workspace") + 1], "Custom Workspace")
        self.assertEqual(check[check.index("--workspace-id") + 1], CLIENT)
        self.assertEqual(check[check.index("--database") + 1], "CustomDB")
        self.assertFalse(any("--install-kql" in cmd or "scripts/setup-sre-agent.py" in cmd for cmd in commands))

    def test_grafana_create_and_dashboard_bindings(self):
        result, commands = self.run_setup(DEPLOY_GRAFANA="true", GRAFANA_ADMIN_PRINCIPAL_ID=CLIENT,
                                          KUSTO_DATABASE="My-Other-Database")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(cmd[:4] == ["az", "grafana", "data-source", "create"] for cmd in commands))
        imports = [cmd for cmd in commands if cmd[:4] == ["az", "grafana", "dashboard", "import"]]
        self.assertEqual(len(imports), 3)

    def test_aks_start_failure_stops_before_what_if_grants_and_final_catalog_rescan(self):
        for options in (dict(AKS_ADMIN_PRINCIPAL_ID=CLIENT, ENABLE_AKS_CONTAINER_INSIGHTS="false"),
                        dict(PROVISION_AKS="false", AKS_CLUSTER="existing",
                             AKS_HELM_VALUES=bash_path(ROOT / "k8s/otel-demo/values.yaml"))):
            with self.subTest(options=options):
                result, commands = self.run_setup(
                    ENABLE_AKS="true", START_AKS_IF_STOPPED="true", FAIL_AKS_START="1", ALREADY_REGISTERED="1",
                    ENABLE_AZMON_CATALOG="true", FAKE_CATALOG_INITIAL="4", LOG_ANALYTICS_RESOURCE_GROUP="logs",
                    LOG_ANALYTICS_WORKSPACE="source", AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT,
                    AZMON_CATALOG_NAME="catalog", **options,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("AKS start failed", result.stderr)
                self.assertIn("Initial Azure Monitor sync incomplete", result.stderr)
                self.assertNotIn("Retrying Azure Monitor sync", result.stderr)
                self.assertNotIn("Rescanning all available", result.stdout)
                self.assertEqual([cmd[-1] for cmd in commands if "--setup-attempt" in cmd], ["initial"])
                self.assertFalse(any("infra/optional/aks-demo.bicep" in cmd or "--aks" in cmd
                                     or "get-credentials" in cmd for cmd in commands))

    def test_aks_provisions_only_demo_group_and_reuses_monitoring_identity(self):
        workspace = (f"/subscriptions/{CLIENT}/resourceGroups/source-logs"
                     "/providers/Microsoft.OperationalInsights/workspaces/shared")
        result, commands = self.run_setup(ENABLE_AKS="true", AKS_ADMIN_PRINCIPAL_ID=CLIENT, ENABLE_RUM="true",
                                          ENABLE_EVENT_HUBS="true", FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID=RECEIVER,
                                          LOG_ANALYTICS_RESOURCE_GROUP="source-logs", LOG_ANALYTICS_WORKSPACE="shared",
                                          PLATFORM_DCR_NAME="existing-rule", LOCATION="australiaeast",
                                          # Keep Git Bash from converting the fake CLI's ARM ID to a local path.
                                          MSYS2_ENV_CONV_EXCL="FAKE_LAW_ARM_ID", FAKE_LAW_ARM_ID=workspace,
                                          WORKSPACE_NAME="Custom Workspace", EVENTHOUSE_NAME="CustomTelemetry")
        self.assertEqual(result.returncode, 0, result.stderr)
        runtime = next(cmd for cmd in commands if "deployCollector=true" in cmd)
        self.assertIn("logAnalyticsResourceGroup=source-logs", runtime)
        self.assertIn("logAnalyticsWorkspaceName=shared", runtime)
        self.assertIn("reuseLogAnalyticsWorkspace=true", runtime)
        self.assertIn("platformDcrName=existing-rule", runtime)
        self.assertIn("reusePlatformDcr=true", runtime)
        insights = next(cmd for cmd in commands if "infra/optional/rum.bicep" in cmd)
        self.assertIn(f"logAnalyticsWorkspaceId={workspace}", insights)
        rum_helm = next(cmd for cmd in commands if "rum.enabled=true" in cmd)
        self.assertIn("rum.connectionString=InstrumentationKey=00000000-0000-0000-0000-000000000000;", rum_helm)
        plan = next(cmd for cmd in commands if cmd[:4] == ["az", "deployment", "group", "what-if"])
        self.assertIn("--no-pretty-print", plan)
        bootstrap, rum, receiver = [cmd for cmd in commands if len(cmd) > 1 and cmd[1].endswith("bootstrap-fabric.py")
                                    and "--workspace-only" not in cmd]
        self.assertIn("--event-hubs-receiver", receiver)
        for cmd in (bootstrap, rum, receiver):
            self.assertEqual(cmd[cmd.index("--workspace-name") + 1], "Custom Workspace")
            self.assertEqual(cmd[cmd.index("--workspace-id") + 1], "00000000-0000-0000-0000-000000000005")
            self.assertEqual(cmd[cmd.index("--workspace-identity-principal-id") + 1], RECEIVER)
        broker = next(cmd for cmd in commands if "infra/optional/event-hubs.bicep" in cmd)
        self.assertIn(f"fabricWorkspaceIdentityPrincipalId={RECEIVER}", broker)
        deployment = next(cmd for cmd in commands if cmd[:4] == ["az", "deployment", "group", "create"]
                          and "infra/optional/aks-demo.bicep" in cmd)
        lookup, = [cmd for cmd in commands if cmd[:4] == ["az", "resource", "show", "--ids"]]
        self.assertEqual(lookup[4], workspace)
        self.assertLess(commands.index(lookup), commands.index(plan))
        for cmd in (plan, deployment):
            self.assertIn("location=australiaeast", cmd)
            self.assertIn(f"logAnalyticsWorkspaceId={workspace}", cmd)
            self.assertIn("logAnalyticsWorkspaceLocation=westus2", cmd)
        self.assertEqual(deployment[deployment.index("--resource-group") + 1], "rg-observability-demo-apps")
        self.assertIn("collectorIdentityId=/subscriptions/test/resourceGroups/monitoring/providers/Microsoft.ManagedIdentity/userAssignedIdentities/collector", deployment)
        self.assertFalse(any(cmd[0] == "terraform" for cmd in commands))
        credentials = next(cmd for cmd in commands if cmd[:3] == ["az", "aks", "get-credentials"])
        self.assertEqual(credentials[credentials.index("--resource-group") + 1], "rg-observability-demo-apps")
        helm = next(cmd for cmd in commands if cmd[:2] == ["helm", "upgrade"])
        self.assertIn(f"workloadIdentity.clientId={CLIENT}", helm)
        self.assertIn("kusto.database=CustomTelemetry", helm)

    def test_aks_and_platform_rules_share_the_generated_workspace_without_mirroring_or_rum(self):
        result, commands = self.run_setup(ENABLE_AKS="true", AKS_ADMIN_PRINCIPAL_ID=CLIENT, ALREADY_REGISTERED="1",
                                          PLATFORM_DCR_NAME="platform", FAKE_DCR_EXISTS="false")
        self.assertEqual(result.returncode, 0, result.stderr)
        runtime = next(cmd for cmd in commands if "deployCollector=true" in cmd)
        self.assertIn("platformDcrName=platform", runtime)
        self.assertIn("reusePlatformDcr=false", runtime)
        self.assertFalse(any(arg.startswith("logAnalyticsWorkspaceName=") for arg in runtime))
        workspace = (f"/subscriptions/{CLIENT}/resourceGroups/monitoring"
                     "/providers/Microsoft.OperationalInsights/workspaces/aiops-platform-generated")
        plan, deployment = [cmd for cmd in commands if "infra/optional/aks-demo.bicep" in cmd]
        for cmd in (plan, deployment):
            self.assertIn(f"logAnalyticsWorkspaceId={workspace}", cmd)

    def test_aks_container_insights_rejects_a_different_workspace_or_unknown_region(self):
        for settings, message in (
            (dict(LOG_ANALYTICS_RESOURCE_GROUP="source-logs", LOG_ANALYTICS_WORKSPACE="shared"),
             "LOG_ANALYTICS_WORKSPACE"),
            (dict(FAKE_LAW_LOCATION="null"), "Log Analytics workspace location"),
        ):
            with self.subTest(settings=settings):
                result, commands = self.run_setup(ENABLE_AKS="true", AKS_ADMIN_PRINCIPAL_ID=CLIENT,
                                                  ALREADY_REGISTERED="1", **settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(any("infra/optional/aks-demo.bicep" in cmd for cmd in commands))

    def test_aks_opt_out_and_reuse_skip_container_insights_but_still_install_otel(self):
        for options in (dict(ENABLE_AKS_CONTAINER_INSIGHTS="false", AKS_ADMIN_PRINCIPAL_ID=CLIENT),
                        dict(PROVISION_AKS="false", AKS_CLUSTER="existing",
                             AKS_HELM_VALUES=bash_path(ROOT / "k8s/otel-demo/values.yaml"))):
            with self.subTest(options=options):
                result, commands = self.run_setup(ENABLE_AKS="true", ALREADY_REGISTERED="1",
                                                  FAIL_OUTPUT="platformLogAnalyticsWorkspaceId", **options)
                self.assertEqual(result.returncode, 0, result.stderr)
                aks = [cmd for cmd in commands if "infra/optional/aks-demo.bicep" in cmd]
                self.assertEqual(len(aks), 0 if "AKS_CLUSTER" in options else 2)
                self.assertFalse(any(arg.startswith("logAnalyticsWorkspace") for cmd in aks for arg in cmd))
                self.assertEqual([cmd[2] for cmd in commands if cmd[:2] == ["az", "aks"]], ["get-credentials"])
                grant, = [i for i, cmd in enumerate(commands) if "scripts/setup-demo-access.py" in cmd and "--aks" in cmd]
                if aks:
                    self.assertLess(commands.index(aks[-1]), grant)
                credentials = next(i for i, cmd in enumerate(commands) if "get-credentials" in cmd)
                authorize = next(i for i, cmd in enumerate(commands) if cmd[:3] == ["kubectl", "auth", "can-i"])
                namespace = next(i for i, cmd in enumerate(commands) if cmd[:2] == ["kubectl", "apply"])
                self.assertLess(grant, credentials)
                self.assertLess(credentials, authorize)
                self.assertLess(authorize, namespace)
                self.assertTrue(any(cmd[:4] == ["helm", "upgrade", "--install", "otel-demo"] for cmd in commands))

    def test_aks_access_retries_discovery_timeout_then_waits_for_cluster_permission(self):
        checks = [("", AKS_TIMEOUT, 1), ("no - not yet allowed", f"memcache.go: {AKS_TIMEOUT}", 1), ("yes", "", 0)]
        result, commands = self.run_setup(ENABLE_AKS="true", AKS_ADMIN_PRINCIPAL_ID=CLIENT,
                                          ALREADY_REGISTERED="1", FAKE_AKS_CAN_I=json.dumps(checks))
        self.assertEqual(result.returncode, 0, result.stderr)
        probes = [cmd for cmd in commands if cmd[:3] == ["kubectl", "auth", "can-i"]]
        self.assertEqual(len(probes), 3)
        for probe in probes:
            self.assertEqual(probe[3:5], ["create", "namespaces"])
            self.assertIn("--all-namespaces", probe)
        self.assertIn("AKS API request timed out", result.stdout)
        self.assertIn("Waiting for AKS RBAC", result.stdout)
        self.assertEqual(sum(cmd[:2] == ["kubectl", "apply"] for cmd in commands), 1)
        self.assertEqual(sum(cmd[:2] == ["helm", "upgrade"] for cmd in commands), 1)

    def test_aks_access_stops_before_workloads_and_distinguishes_timeout_denial_and_login_error(self):
        for check, attempts, message in (
            (("", AKS_TIMEOUT, 1), 3, "authorized IP ranges"),
            (("no", "", 1), 9, "still denies namespace creation"),
            (("", "error: You must be logged in to the server (Unauthorized)", 1), 1, "Unauthorized"),
        ):
            with self.subTest(check=check):
                result, commands = self.run_setup(
                    ENABLE_AKS="true", PROVISION_AKS="false", AKS_CLUSTER="existing", ALREADY_REGISTERED="1",
                    AKS_HELM_VALUES=bash_path(ROOT / "k8s/otel-demo/values.yaml"), FAKE_AKS_CAN_I=json.dumps([check]))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(sum(cmd[:3] == ["kubectl", "auth", "can-i"] for cmd in commands), attempts)
                self.assertFalse(any(cmd[:2] in (["kubectl", "apply"], ["helm", "upgrade"]) for cmd in commands))

    def test_reused_aks_stops_on_unconfirmed_access_and_explains_rum_capacity(self):
        options = dict(ENABLE_AKS="true", PROVISION_AKS="false", AKS_CLUSTER="existing",
                       AKS_HELM_VALUES=bash_path(ROOT / "k8s/otel-demo/values.yaml"),
                       ENABLE_RUM="true", ALREADY_REGISTERED="1")
        result, commands = self.run_setup(**options, FAIL_AKS_ACCESS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AKS role assignment not confirmed", result.stderr)
        self.assertFalse(any("get-credentials" in cmd or "upgrade" in cmd for cmd in commands))
        result, commands = self.run_setup(**options, FAIL_RUM="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Progress deadline exceeded", result.stderr)
        self.assertIn("Insufficient cpu", result.stderr)
        self.assertFalse(any("nodepool" in cmd or "infra/optional/aks-demo.bicep" in cmd for cmd in commands))

    def test_event_hubs_reads_the_receiver_after_identity_setup_and_never_uses_a_missing_id(self):
        options = dict(ENABLE_EVENT_HUBS="true", ENABLE_AZMON_IDENTITY="true", ALREADY_REGISTERED="1",
                       LOG_ANALYTICS_RESOURCE_GROUP="source-logs", LOG_ANALYTICS_WORKSPACE="logs")
        result, commands = self.run_setup(**options)
        self.assertEqual(result.returncode, 0, result.stderr)
        provision = next(cmd for cmd in commands if "scripts/setup-azmon-deployment-identity.py" in cmd)
        receiver = next(cmd for cmd in commands if "--event-hubs-receiver" in cmd)
        self.assertEqual(provision[provision.index("--fabric-workspace-id") + 1],
                         receiver[receiver.index("--workspace-id") + 1])
        self.assertNotIn("--workspace-identity-principal-id", receiver)
        broker = next(cmd for cmd in commands if "infra/optional/event-hubs.bicep" in cmd)
        self.assertLess(commands.index(provision), commands.index(receiver))
        self.assertLess(commands.index(receiver), commands.index(broker))
        self.assertIn(f"fabricWorkspaceIdentityPrincipalId={RECEIVER}", broker)
        result, commands = self.run_setup(FAKE_RECEIVER="", **options)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("infra/optional/event-hubs.bicep" in cmd for cmd in commands))

    def test_edit_during_broker_deployment_does_not_change_the_running_script(self):
        result, commands = self.run_setup(
            ENABLE_EVENT_HUBS="true", EDIT_SETUP_DURING_BROKER="true", ALREADY_REGISTERED="1",
            ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Broker foundation deployed", result.stdout)
        self.assertEqual(sum("--install-kql" in cmd for cmd in commands), 1)
        self.assertIn("Deployment stages completed", result.stdout)

    def test_aks_rerun_preserves_existing_kubeconfig_and_cleans_up_run_credentials(self):
        for custom, fail in ((False, False), (True, False), (True, True)):
            with self.subTest(custom=custom, fail=fail), tempfile.TemporaryDirectory(prefix="aks output ") as directory:
                output = Path(directory)
                original = output / ("shared config" if custom else "aks-demo.config")
                original.write_text("previous cluster")
                result, commands = self.run_setup(
                    ENABLE_AKS="true", PROVISION_AKS="false", AKS_CLUSTER="demo-aks-observability",
                    AKS_HELM_VALUES=bash_path(ROOT / "k8s/otel-demo/values.yaml"), ENABLE_RUM="true",
                    ALREADY_REGISTERED="1", OUTPUT_DIR=bash_path(output),
                    KUBECONFIG=bash_path(original) if custom else "", FAIL_AKS_CREDENTIALS="1" if fail else "",
                )
                self.assertEqual(original.read_text(), "previous cluster")
                credentials, = [cmd for cmd in commands if cmd[:3] == ["az", "aks", "get-credentials"]]
                run_config = Path(credentials[credentials.index("--file") + 1])
                self.assertNotEqual(run_config, original)
                self.assertFalse(run_config.exists())
                self.assertFalse(run_config.parent.exists())
                upgrades = [cmd for cmd in commands if cmd[:2] == ["helm", "upgrade"]]
                if fail:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("AKS credential download failed", result.stderr)
                    self.assertFalse(upgrades)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(len(upgrades), 2)

    def test_aks_deletion_what_if_is_not_deployed(self):
        result, commands = self.run_setup(ENABLE_AKS="true", AKS_ADMIN_PRINCIPAL_ID=CLIENT,
                                         FAIL_AKS_PLAN="true", PYTHONOPTIMIZE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("contains deletion", result.stderr)
        self.assertFalse(any(cmd[:4] == ["az", "deployment", "group", "create"]
                             and "infra/optional/aks-demo.bicep" in cmd for cmd in commands))

    def test_preflight_connection_is_pinned_without_creation_name_or_secret_settings(self):
        options = dict(ENABLE_AZMON_CONNECTION="true", LOG_ANALYTICS_RESOURCE_GROUP="logs",
                       LOG_ANALYTICS_WORKSPACE="source", AZMON_AUTH_MODE="ServicePrincipal",
                       FABRIC_SP_PROFILE="sp", KEY_VAULT_READER_PROFILE="reader")
        result, commands = self.run_setup(FAKE_AZMON_LOOKUP="00000000-0000-0000-0000-000000000006", **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any("scripts/create-azmon-connection.py" in cmd for cmd in commands))
        self.assertFalse(any("scripts/setup-key-vault.py" in cmd for cmd in commands))
        result, commands = self.run_setup(**options)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AZMON_CONNECTION_NAME", result.stderr)
        self.assert_read_only_preflight(commands)
        result, commands = self.run_setup(FAKE_AZMON_LOOKUP="", AZMON_CONNECTION_NAME="mirror",
                                          AZURE_KEY_VAULT_NAME="vault", AZURE_KEY_VAULT_SECRET_NAME="secret", **options)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("connection lookup", result.stderr)
        self.assert_read_only_preflight(commands)

    def test_new_connection_supplies_both_ids_to_root_catalog(self):
        result, commands = self.run_setup(
            ENABLE_AZMON_IDENTITY="true", ENABLE_AZMON_CONNECTION="true", ENABLE_AZMON_CATALOG="true",
            LOG_ANALYTICS_RESOURCE_GROUP="source-logs", LOG_ANALYTICS_WORKSPACE="logs", FAKE_LAW_EXISTS="false",
            PLATFORM_DCR_NAME="new-rule", FAKE_DCR_EXISTS="false",
            AZMON_CONNECTION_NAME="connection", AZMON_CATALOG_NAME="catalog", WORKSPACE_NAME="Custom Workspace",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        runtime = next(cmd for cmd in commands if "deployCollector=true" in cmd)
        self.assertIn("logAnalyticsResourceGroup=source-logs", runtime)
        self.assertIn("logAnalyticsWorkspaceName=logs", runtime)
        self.assertIn("reuseLogAnalyticsWorkspace=false", runtime)
        self.assertIn("platformDcrName=new-rule", runtime)
        self.assertIn("reusePlatformDcr=false", runtime)
        self.assertLess(commands.index(runtime), next(i for i, cmd in enumerate(commands) if "--auth-mode" in cmd))
        for cmd in (cmd for cmd in commands if "--auth-mode" in cmd):
            self.assertEqual(cmd[cmd.index("--auth-mode") + 1], "WorkspaceIdentity")
            self.assertNotIn("--app-id", cmd)
        catalog, final = [cmd for cmd in commands if "--eventhouse-target" in cmd]
        self.assertEqual(final, [*catalog[:-1], "final"])
        self.assertFalse(any("--preflight" in cmd for cmd in commands))
        self.assertIn("--all-tables", catalog)
        self.assertNotIn("--scope", catalog)
        self.assertEqual(catalog[catalog.index("--connection-id") + 1], "00000000-0000-0000-0000-000000000006")
        self.assertEqual(catalog[catalog.index("--source-workspace-id") + 1], "00000000-0000-0000-0000-000000000007")
        self.assertEqual(catalog[catalog.index("--workspace-name") + 1], "Custom Workspace")
        self.assertEqual(catalog[catalog.index("--capacity-id") + 1], CLIENT)
        self.assertEqual(Path(catalog[catalog.index("--eventhouse-target") + 1]).name, "fabric.local.json")

    def test_interactive_workspace_identity_requires_no_sp_profiles_or_vault(self):
        answers = DEFAULT_CHOICES + ("bad-choice", "2", "source-logs", "logs", "", "mirror", "catalog")
        options = dict(ENABLE_AZMON_IDENTITY="true", ENABLE_AZMON_CONNECTION="true", ENABLE_AZMON_CATALOG="true",
                       AZMON_AUTH_MODE="ServicePrincipal")
        result, commands = self.run_setup("--interactive", answers=answers + ("yes", "no"), **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Reader for table discovery", result.stdout)
        self.assertIn("Reader for table discovery", result.stderr)
        self.assertIn("cancelled", result.stderr)
        self.assertEqual(commands, [])
        result, commands = self.run_setup("--interactive", answers=answers + ("yes", "yes", "yes"), **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Service Principal", result.stderr)
        self.assertIn("Fabric Workspace Identity", result.stderr)
        self.assertIn("AZMON_AUTH_MODE=WorkspaceIdentity", result.stdout)
        for name in ("FABRIC_SP_PROFILE", "KEY_VAULT_READER_PROFILE", "AZURE_KEY_VAULT"):
            self.assertNotIn(name, result.stderr)
        self.assertFalse(any("scripts/setup-key-vault.py" in cmd for cmd in commands))
        access = next(cmd for cmd in commands if "--workspace-only" in cmd)
        self.assertIn(DEPLOYMENT_APP, access)
        self.assertIn(FABRIC_ADMIN, access)
        stages = [cmd for cmd in commands if "--auth-mode" in cmd]
        self.assertEqual([cmd[1] for cmd in stages], ["scripts/setup-azmon-deployment-identity.py",
                         "scripts/create-azmon-connection.py", "scripts/create-azmon-mirrored-catalog.py",
                         "scripts/create-azmon-mirrored-catalog.py"])
        for cmd in stages:
            self.assertEqual(cmd[cmd.index("--auth-mode") + 1], "WorkspaceIdentity")
            self.assertNotIn("--app-id", cmd)
        self.assertEqual(stages[2][stages[2].index("--connection-id") + 1], "00000000-0000-0000-0000-000000000006")

    def test_mirror_mode_is_validated_offline_and_respected_by_preflight(self):
        for mode in ("--plan", "--apply", "--check-permissions"):
            result, commands = self.run_setup(mode, ENABLE_AZMON_CONNECTION="true", AZMON_AUTH_MODE="invalid")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("AZMON_AUTH_MODE", result.stderr)
            self.assertEqual(commands, [])
        options = dict(ENABLE_AZMON_CONNECTION="true", LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source")
        result, commands = self.run_setup("--plan", **options)
        self.assertIn("AZMON_AUTH_MODE=WorkspaceIdentity", result.stdout)
        self.assertIn("connection Owner for AZURE_DEPLOYMENT_APP_ID and FABRIC_ADMIN_PRINCIPAL_ID", result.stdout)
        self.assertEqual(commands, [])
        result, commands = self.run_setup("--check-permissions", **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_read_only_preflight(commands)
        result, commands = self.run_setup(DEPLOY_KEY_VAULT="true", **options)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DEPLOY_KEY_VAULT=false", result.stderr)
        self.assertEqual(commands, [])

    def test_optional_private_vault_prompts_before_confirmation_and_only_seeds_afterwards(self):
        answers = MIRROR_CHOICES + ("1", "y", "source-logs", "logs", "sp", "reader", "", "connection",
                                    "vault-test", "sp-credential", "network-group", "existing-vnet",
                                    "private-subnet", "dns-group", "catalog")
        result, commands = self.run_setup("--interactive", answers=answers + ("no",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(commands, [])
        self.assertIn("existing-vnet / private-subnet", result.stdout)
        self.assertIn("Private DNS: dns-group", result.stdout)
        self.assertIn("AZMON_AUTH_MODE=ServicePrincipal", result.stdout)
        result, commands = self.run_setup("--interactive", answers=answers + ("yes",))
        self.assertEqual(result.returncode, 0, result.stderr)
        deploy = next(cmd for cmd in commands if "scripts/setup-key-vault.py" in cmd)
        self.assertIn("--interactive", deploy)
        self.assertIn("--apply", deploy)
        check = next(cmd for cmd in commands if "scripts/check-deployment-permissions.py" in cmd)
        self.assertIn("Microsoft.KeyVault", check)
        self.assertIn("Microsoft.Network", check)
        self.assertTrue(all(i < commands.index(deploy) for i, cmd in enumerate(commands)
                            if cmd[:3] == ["az", "group", "create"]))

    def test_private_vault_protected_stdin_and_new_sp_connection(self):
        result, commands = self.run_setup(
            answers=("only-for-the-seed-helper",), DEPLOY_KEY_VAULT="true", EXPECT_VAULT_INPUT="1",
            AZMON_AUTH_MODE="ServicePrincipal",
            KEY_VAULT_VNET_RESOURCE_GROUP="network", KEY_VAULT_VNET_NAME="vnet", KEY_VAULT_SUBNET_NAME="private",
            ENABLE_AZMON_CONNECTION="true", LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
            FABRIC_SP_PROFILE="sp", KEY_VAULT_READER_PROFILE="user", AZURE_KEY_VAULT_NAME="vault",
            AZURE_KEY_VAULT_SECRET_NAME="sp-credential", AZMON_CONNECTION_NAME="connection")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("only-for-the-seed-helper", result.stdout + result.stderr + repr(commands))
        seed = next(cmd for cmd in commands if "scripts/setup-key-vault.py" in cmd)
        connection = next(cmd for cmd in commands if "scripts/create-azmon-connection.py" in cmd)
        self.assertIn("--grant-private-secret", connection)
        self.assertLess(commands.index(seed), commands.index(connection))

    def test_monitoring_preflight_runs_after_root_registration_and_blocks_install_on_failure(self):
        result, commands = self.run_setup(
            ENABLE_AZMON_CATALOG="true", ENABLE_DATA_AGENT="true", FAIL_PREFLIGHT="true",
            LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
            AZURE_DEPLOYMENT_APP_ID=CLIENT, FABRIC_SP_PROFILE="isolated-profile",
            AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="catalog",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot read AppRequests", result.stderr)
        registration = next(i for i, cmd in enumerate(commands) if "--eventhouse-target" in cmd)
        preflight = next(i for i, cmd in enumerate(commands) if "--preflight" in cmd)
        self.assertLess(registration, preflight)
        self.assertIn("monitoring", commands[preflight])
        self.assertFalse(any("--install-kql" in cmd for cmd in commands))

    def test_pending_data_agent_continues_independent_stages_and_prints_targeted_retry(self):
        result, commands = self.run_setup(
            ENABLE_DATA_AGENT="true", FAKE_DATA_AGENT_STATUS="3", WORKSPACE_NAME="My $Workspace",
            ENABLE_OPS_AGENT="true", RUN_DEMO="true", ENABLE_AZMON_CATALOG="true",
            LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
            AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="catalog",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        agent, = [cmd for cmd in commands if "data-agent" in cmd]
        for token in ("ops-agent", "demo-job", "final"):
            self.assertTrue(any(token in cmd for cmd in commands[commands.index(agent) + 1:]), token)
        self.assertIn("Data Agent pending", result.stderr)
        self.assertNotIn("Deployment stages completed", result.stdout)
        retry, = [shlex.split(line) for line in result.stderr.splitlines() if "scripts/setup-sre-agent.py" in line]
        self.assertEqual(retry, ["fake-python", *agent[1:]])

    def test_data_agent_failure_stops_before_independent_stages(self):
        result, commands = self.run_setup(
            ENABLE_DATA_AGENT="true", FAKE_DATA_AGENT_STATUS="1", ENABLE_OPS_AGENT="true", RUN_DEMO="true",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("data-agent", commands[-1])
        self.assertNotIn("Data Agent pending", result.stderr)

    def test_empty_catalog_retries_after_agents_and_checks_new_inputs_without_redeploying(self):
        result, commands = self.run_setup(
            "--interactive", answers=DEFAULT_CHOICES + ("", "yes", "yes"),
            ENABLE_AZMON_CATALOG="true", ENABLE_AZMON_CONNECTION="true", AZMON_CONNECTION_NAME="connection",
            AZMON_CONNECTION_ID=CLIENT, AZMON_CATALOG_NAME="catalog", FAKE_CATALOG_INITIAL="3",
            LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
            ENABLE_EVENT_HUBS="true", ENABLE_SRE_AGENT="true", RUN_DEMO="true", ENABLE_DATA_AGENT="true",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        first, final = [i for i, cmd in enumerate(commands) if "--eventhouse-target" in cmd]
        self.assertEqual(commands[first][:-1], commands[final][:-1])
        self.assertEqual([commands[first][-1], commands[final][-1]], ["initial", "final"])
        self.assertEqual(sum("scripts/create-azmon-connection.py" in cmd for cmd in commands), 1)
        for token in ("--event-hubs-receiver", "verify", "demo-job"):
            index, = [i for i, cmd in enumerate(commands) if token in cmd]
            self.assertLess(first, index)
            self.assertLess(index, final)
        check, recheck = [i for i, cmd in enumerate(commands) if "--preflight" in cmd]
        install, = [i for i, cmd in enumerate(commands) if "--install-kql" in cmd]
        agent, = [i for i, cmd in enumerate(commands) if "data-agent" in cmd]
        self.assertLess(first, check)
        self.assertLess(check, install)
        self.assertLess(install, agent)
        self.assertLess(agent, final)
        self.assertLess(final, recheck)
        self.assertEqual(commands[check], commands[recheck])
        self.assertNotIn("Setup failed", result.stderr)
        self.assertNotIn("scripts/create-azmon-mirrored-catalog.py", result.stderr)

    def test_nonempty_catalog_rescans_all_tables_after_agents_independently_of_monitoring_inputs(self):
        for initial, final in (("0", "0"), ("4", "4")):
            with self.subTest(initial=initial, final=final):
                result, commands = self.run_setup(
                    ENABLE_AZMON_CATALOG="true", ENABLE_DATA_AGENT="true",
                    LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
                    AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="catalog",
                    FAKE_CATALOG_INITIAL=initial, FAKE_CATALOG_FINAL=final, FAKE_OPTIONAL_INPUT_MISSING="true",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                first, retry = [i for i, cmd in enumerate(commands) if "--setup-attempt" in cmd]
                self.assertEqual([commands[first][-1], commands[retry][-1]], ["initial", "final"])
                self.assertIn("--all-tables", commands[first])
                self.assertEqual(commands[first][:-1], commands[retry][:-1])
                agent, = [i for i, cmd in enumerate(commands) if "data-agent" in cmd]
                check, recheck = [i for i, cmd in enumerate(commands) if "--preflight" in cmd]
                self.assertLess(check, agent)
                self.assertLess(agent, retry)
                self.assertLess(retry, recheck)
                self.assertNotIn("--setup-values", commands[check])
                self.assertEqual(commands[check], commands[recheck])
                self.assertIn("AppTraces: not registered", result.stdout)
                self.assertEqual(sum("--install-kql" in cmd for cmd in commands), 1)
                if final == "0":
                    self.assertIn("Deployment stages completed", result.stdout)
                    self.assertNotIn("sync pending", result.stderr)
                    self.assertNotIn("scripts/create-azmon-mirrored-catalog.py", result.stderr)
                else:
                    self.assertNotIn("Deployment stages completed", result.stdout)
                    self.assertIn("sync pending", result.stderr)
                    self.assertIn("materializing", result.stderr)
                    self.assertNotIn("No Log Analytics tables were discovered", result.stderr)
                    self.assertIn("scripts/create-azmon-mirrored-catalog.py", result.stderr)
                    self.assertIn("--preflight monitoring", result.stderr)

    def test_still_empty_catalog_publishes_combined_app_and_agents_and_prints_reusable_sync_command(self):
        result, commands = self.run_setup(
            ENABLE_AZMON_CATALOG="true", FAKE_CATALOG_INITIAL="3", FAKE_CATALOG_FINAL="3",
            AZMON_AUTH_MODE="ServicePrincipal", FABRIC_SP_PROFILE="isolated profile",
            LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
            AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="mirror $logs",
            WORKSPACE_NAME="My Workspace", RUN_DEMO="true", ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT,
            ENABLE_MONITORING="true", AIOPS_EMAIL="hidden@example.org", AIOPS_TEAMS="hidden@example.org",
            ENABLE_DATA_AGENT="true", FAKE_DATA_AGENT_STATUS="3", ENABLE_OPS_AGENT="true",
            ENABLE_SRE_GRANTS="true", SRE_LEDGER_CLIENT_ID=LEDGER_APP,
            SRE_AGENT_IDENTITY_CLIENT_ID=SRE_IDENTITY,
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(sum("--eventhouse-target" in cmd for cmd in commands), 2)
        self.assertIn("--eventhouse-target", commands[-2])
        self.assertIn("integrate", commands[-1])
        self.assertIn("Data Agent pending", result.stderr)
        self.assertIn("SRE Agent pending", result.stderr)
        self.assertNotIn("Deployment stages completed", result.stdout)
        check, = [i for i, cmd in enumerate(commands) if "--preflight" in cmd]
        install, = [i for i, cmd in enumerate(commands) if "--install-kql" in cmd]
        publish = [i for i, cmd in enumerate(commands) if cmd[0] == "npx" and "up" in cmd]
        self.assertEqual([commands[i][commands[i].index("--item-name") + 1] for i in publish],
                         ["rti-oncall", "rti-aiops-app"] * 2)
        self.assertLess(check, install)
        self.assertLess(install, publish[0])
        configure, = [cmd for cmd in commands if "--aiops-sources" in cmd]
        self.assertLess(publish[1], commands.index(configure))
        self.assertLess(commands.index(configure), publish[2])
        self.assertEqual(configure[configure.index("--aiops-sources") + 1], "combined")
        self.assertEqual([cmd[cmd.index("--stage") + 1] for cmd in commands if "scripts/setup-sre-agent.py" in cmd],
                         ["kql", "grants", "data-agent", "ops-agent", "integrate"])
        self.assertEqual(sum("scripts/setup-sre-ledger.py" in cmd for cmd in commands), 1)
        self.assertIn("Monitoring rules deployed STOPPED", result.stdout)
        self.assertNotIn("Setup failed", result.stderr)
        self.assertNotIn("hidden@example.org", result.stderr + result.stdout)
        self.assertIn("sync pending", result.stderr)
        self.assertIn("Reader access for the ServicePrincipal connection identity", result.stderr)
        self.assertIn("OpenTelemetry", result.stderr)
        self.assertNotIn("rerun setup", result.stderr)
        self.assertIn("FABRIC_SP_PROFILE", result.stderr)
        retry = shlex.split(next(line for line in result.stderr.splitlines()
                                 if "scripts/create-azmon-mirrored-catalog.py" in line))
        self.assertEqual(retry[0], "fake-python")
        self.assertNotIn("--setup-attempt", retry)
        self.assertIn("--apply", retry)
        self.assertEqual([bash_path(arg) for arg in retry[1:]], [bash_path(arg) for arg in commands[-2][1:-2]])

    def test_nonempty_catalog_errors_are_fatal_even_on_final_attempt(self):
        for initial, final, attempts in (("1", "0", 1), ("3", "1", 2)):
            with self.subTest(attempts=attempts):
                result, commands = self.run_setup(
                    ENABLE_AZMON_CATALOG="true", FAKE_CATALOG_INITIAL=initial, FAKE_CATALOG_FINAL=final,
                    LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
                    AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="catalog",
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(sum("--eventhouse-target" in cmd for cmd in commands), attempts)
                self.assertNotIn("scripts/create-azmon-mirrored-catalog.py", result.stderr)

    def test_apps_install_combined_inputs_before_publishing_with_or_without_catalog_sync(self):
        for enabled in ("true", "false"):
            with self.subTest(catalog=enabled):
                result, commands = self.run_setup(
                    ENABLE_APPS="true", ONCALL_PRINCIPAL_ID=CLIENT, ENABLE_AZMON_CATALOG=enabled,
                    LOG_ANALYTICS_RESOURCE_GROUP="logs", LOG_ANALYTICS_WORKSPACE="source",
                    AZURE_DEPLOYMENT_APP_ID=CLIENT, FABRIC_SP_PROFILE="isolated-profile",
                    AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="catalog",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any("scripts/setup-sre-ledger.py" in cmd for cmd in commands))
                configure = next(cmd for cmd in commands if "scripts/configure-mock-live.py" in cmd)
                self.assertEqual(configure[configure.index("--aiops-sources") + 1], "combined")
                bootstrap = next(i for i, cmd in enumerate(commands)
                                 if "scripts/bootstrap-fabric.py" in cmd and "--workspace-only" not in cmd)
                access = next(cmd for cmd in commands if "--setup-oncall" in cmd)
                self.assertIn("--apply", access)
                for option, expected in (("--setup-oncall", CLIENT), ("--oncall-principal-type", "Group"),
                                         ("--tenant-id", TENANT), ("--database", "Observability"),
                                         ("--workspace-id", "00000000-0000-0000-0000-000000000005")):
                    self.assertEqual(access[access.index(option) + 1], expected)
                publish = next(i for i, cmd in enumerate(commands) if cmd[0] == "npx" and "up" in cmd)
                self.assertLess(bootstrap, commands.index(access))
                self.assertLess(commands.index(access), publish)
                checks = [cmd[cmd.index("--preflight") + 1:] for cmd in commands if "--preflight" in cmd]
                self.assertEqual(checks, [["monitoring"]] * (2 if enabled == "true" else 1))
                install = next(i for i, cmd in enumerate(commands) if "--install-kql" in cmd)
                self.assertLess(install, publish)
                self.assertEqual(any("--eventhouse-target" in cmd for cmd in commands), enabled == "true")

    def test_catalog_without_connection_stage_still_requires_an_id_before_cloud_calls(self):
        result, commands = self.run_setup(
            ENABLE_AZMON_CATALOG="true", LOG_ANALYTICS_RESOURCE_GROUP="source-logs",
            LOG_ANALYTICS_WORKSPACE="logs", AZURE_DEPLOYMENT_APP_ID=CLIENT,
            FABRIC_SP_PROFILE="isolated-profile", LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="catalog",
        )
        self.assertIn("AZMON_CONNECTION_ID", result.stderr)
        self.assertFalse(any(cmd[0] == "az" for cmd in commands))

    def test_optional_python_integrations_receive_selected_targets(self):
        plan, _ = self.run_setup("--plan", ENABLE_SRE_AGENT="true", LOCATION="australiaeast")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        digest = plan.stdout.split("SRE_REVIEWED_SHA256=")[1].split()[0]
        result, commands = self.run_setup(
            ENABLE_AZMON_CATALOG="true", ENABLE_DATA_AGENT="true", ENABLE_OPS_AGENT="true",
            AZMON_AUTH_MODE="ServicePrincipal",
            OPS_AGENT_PROFILE="user profile", EXPECT_OPS_PROFILE="user profile", AZURE_CONFIG_DIR="deployment-profile",
            RUN_DEMO="true",
            ENABLE_SRE_AGENT="true", ENABLE_SRE_GRANTS="true",
            LOG_ANALYTICS_RESOURCE_GROUP="source-logs", LOG_ANALYTICS_WORKSPACE="logs",
            AZURE_DEPLOYMENT_APP_ID=CLIENT, FABRIC_SP_PROFILE="isolated-profile",
            AZMON_CONNECTION_ID=CLIENT, LOG_ANALYTICS_WORKSPACE_ID=CLIENT, AZMON_CATALOG_NAME="catalog",
            LOCATION="australiaeast", SRE_REVIEWED_SHA256=digest, SRE_APPROVED_REGION="australiaeast",
            SRE_LEDGER_CLIENT_ID=LEDGER_APP,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        catalog = next(cmd for cmd in commands if len(cmd) > 1 and cmd[1].endswith("create-azmon-mirrored-catalog.py"))
        self.assertIn("--aiops", catalog)
        self.assertIn("--all-tables", catalog)
        self.assertEqual(catalog[catalog.index("--workspace-name") + 1], "WKS-Observability")
        self.assertEqual(catalog[catalog.index("--name") + 1], "catalog")
        preflight = next(cmd for cmd in commands if "--preflight" in cmd)
        install = next(cmd for cmd in commands if "--install-kql" in cmd)
        self.assertLess(commands.index(catalog), commands.index(preflight))
        self.assertLess(commands.index(preflight), commands.index(install))
        sre = [cmd for cmd in commands if len(cmd) > 1 and cmd[1].endswith("setup-sre-agent.py")]
        self.assertEqual([cmd[cmd.index("--stage") + 1] for cmd in sre],
                         ["kql", "grants", "data-agent", "ops-agent"])
        grants = sre[1]
        self.assertEqual(grants[grants.index("--ledger-client-id") + 1], LEDGER_APP)
        self.assertEqual(grants[grants.index("--agent-identity-client-id") + 1], SRE_IDENTITY)
        job, = [i for i, cmd in enumerate(commands) if cmd[:5] == ["az", "containerapp", "job", "start", "--name"]]
        self.assertGreater(next(i for i, cmd in enumerate(commands) if "--setup-attempt" in cmd and "final" in cmd), job)
        for cmd in sre:
            self.assertEqual(cmd[cmd.index("--database") + 1], "Observability")
            self.assertEqual(cmd[cmd.index("--workspace-id") + 1], "00000000-0000-0000-0000-000000000005")


if __name__ == "__main__":
    unittest.main()
