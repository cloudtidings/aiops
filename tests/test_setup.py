"""Offline orchestration tests: no Azure commands or credentials are used."""

import importlib.util
import io
import json
import os
from pathlib import Path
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
TARGET = {"databaseName": "DB-Observability", "queryServiceUri": "https://example.kusto.fabric.microsoft.com"}


class GrantTests(unittest.TestCase):
    def test_preview_does_not_request_tokens_or_write(self):
        client = Mock()
        with patch("sys.stdout", new=io.StringIO()):
            grant.grant(client, TARGET, CLIENT, TENANT)
        self.assertEqual(client.mock_calls, [])

    def test_grant_is_verified_by_role_and_exact_application_principal(self):
        client = Mock()
        payload = {"Tables": [{"Columns": [{"ColumnName": "Count", "ColumnType": "long"}], "Rows": [[1]]}]}
        client.opener.open.return_value.__enter__ = Mock(return_value=io.StringIO(json.dumps(payload)))
        client.opener.open.return_value.__exit__ = Mock(return_value=False)
        client.kusto_token_provider.return_value = "test-token"
        with patch("sys.stdout", new=io.StringIO()):
            grant.grant(client, TARGET, CLIENT, TENANT, apply=True)
        command = client.execute_schema_commands.call_args.args[2][0]
        self.assertIn(f"('aadapp={CLIENT};{TENANT}')", command)
        request = client.opener.open.call_args.args[0]
        query = json.loads(request.data)["csl"]
        self.assertIn('Role == "Database Ingestor"', query)
        self.assertIn(f'PrincipalFQN =~ "aadapp={CLIENT};{TENANT}"', query)

    def test_missing_or_malformed_verification_is_not_success(self):
        for payload in ({}, {"Tables": [{"Columns": [], "Rows": [[1]]}]},
                        {"Tables": [{"Columns": [{"ColumnName": "Count", "ColumnType": "long"}], "Rows": [[0]]}]}):
            with self.subTest(payload=payload):
                client = Mock()
                client.opener.open.return_value.__enter__ = Mock(return_value=io.StringIO(json.dumps(payload)))
                client.opener.open.return_value.__exit__ = Mock(return_value=False)
                client.kusto_token_provider.return_value = "test-token"
                with self.assertRaisesRegex(grant.bootstrap.FabricError, "did not confirm"):
                    grant.grant(client, TARGET, CLIENT, TENANT, apply=True)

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
with open(os.environ["COMMAND_LOG"], "a") as stream:
    stream.write(json.dumps([kind, *args]) + "\n")
if kind == "az":
    if args[:2] == ["account", "show"]:
        print(os.environ["AZURE_TENANT_ID"])
    elif args[:2] == ["provider", "show"]:
        print("Registering" if os.environ.get("FAIL_PROVIDER") else "Registered")
    elif args[:3] == ["deployment", "group", "show"]:
        key = args[args.index("--query")+1].split(".")[-2]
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
        }[key])
    elif args[:2] == ["containerapp", "show"]:
        print("Succeeded")
    elif args[:3] == ["grafana", "dashboard", "import"]:
        dashboard = json.loads(Path(args[args.index("--definition")+1]).read_text())
        assert "${DS_FABRIC}" not in json.dumps(dashboard)
        assert "__inputs" not in dashboard
elif kind == "python":
    if args and args[0].endswith("bootstrap-fabric.py"):
        print(json.dumps({"workspaceId": "00000000-0000-0000-0000-000000000005",
                          "queryServiceUri": "https://example.kusto.fabric.microsoft.com",
                          "databaseName": "DB-Observability"}))
    elif args and args[0].endswith("grant-collector-ingestion.py"):
        if os.environ.get("FAIL_GRANT"):
            sys.exit(7)
    elif args and args[0].endswith("deploy-fabric-dashboard.py"):
        print("[]")
    elif args and args[0].startswith("scripts/"):
        pass
    else:
        sys.exit(subprocess.run([sys.executable, *args]).returncode)
'''


@unittest.skipUnless(BASH and Path(BASH).is_file(), "Bash is required for offline setup tests")
class SetupTests(unittest.TestCase):
    def run_setup(self, mode="--apply", **overrides):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            runner = folder / "runner.py"
            runner.write_text(FAKE_RUNNER)
            for name, kind in (("az", "az"), ("fake-python", "python")):
                path = folder / name
                path.write_text(f'#!/usr/bin/env bash\nexec "{bash_path(sys.executable)}" "{bash_path(runner)}" {kind} "$@"\n')
                path.chmod(0o755)
            log = folder / "commands.jsonl"
            env = {key: val for key, val in os.environ.items()
                   if not key.startswith(("ENABLE_", "DEPLOY_", "AZURE_", "FABRIC_", "RUN_DEMO", "UPDATE_SCHEMA"))}
            env.update(AZURE_TENANT_ID=TENANT, AZURE_SUBSCRIPTION_ID=CLIENT,
                       FABRIC_CAPACITY_ID=CLIENT, RESOURCE_GROUP="monitoring",
                       DEMO_RESOURCE_GROUP="rg-observability-demo-apps",
                       OUTPUT_DIR=bash_path(folder / "output"), PYTHON="fake-python",
                       DEPLOY_GRAFANA="false", COMMAND_LOG=str(log),
                       FAKE_BIN=bash_path(folder), SETUP_SCRIPT=bash_path(ROOT / "setup.sh"))
            env.update(overrides)
            result = subprocess.run(
                [BASH, "-c", 'export PATH="$FAKE_BIN:$PATH"; exec bash "$SETUP_SCRIPT" "$1"', "test", mode],
                env=env, capture_output=True, text=True, timeout=120,
            )
            commands = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            return result, commands

    def test_plan_is_offline(self):
        result, commands = self.run_setup("--plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(commands, [])

    def test_baseline_registers_providers_and_separates_job_after_grant(self):
        result, commands = self.run_setup(RUN_DEMO="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        registered = [cmd[cmd.index("--namespace") + 1] for cmd in commands
                      if cmd[:3] == ["az", "provider", "register"]]
        self.assertEqual(registered, ["Microsoft.ManagedIdentity", "Microsoft.Dashboard", "Microsoft.App",
                                      "Microsoft.OperationalInsights", "Microsoft.Insights", "Microsoft.Fabric"])
        grant_index = next(i for i, cmd in enumerate(commands) if len(cmd) > 1 and cmd[1].endswith("grant-collector-ingestion.py"))
        deployments = [(i, cmd) for i, cmd in enumerate(commands) if cmd[:4] == ["az", "deployment", "group", "create"]]
        runtime_index, runtime = next((i, cmd) for i, cmd in deployments if "aiops-runtime" in cmd)
        self.assertLess(grant_index, runtime_index)
        self.assertIn("deployDemoJob=false", runtime)
        demo = next(cmd for _, cmd in deployments if "aiops-demo" in cmd)
        self.assertEqual(demo[demo.index("--resource-group") + 1], "rg-observability-demo-apps")
        start = next(cmd for cmd in commands if cmd[:4] == ["az", "containerapp", "job", "start"])
        self.assertEqual(start[start.index("--resource-group") + 1], "rg-observability-demo-apps")
        self.assertFalse(any("provision-sre-agent.py" in " ".join(cmd) for cmd in commands))

    def test_provider_failure_stops_before_resource_creation(self):
        result, commands = self.run_setup(FAIL_PROVIDER="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not Registered", result.stderr)
        self.assertFalse(any(cmd[:3] == ["az", "group", "create"] for cmd in commands))

    def test_grant_failure_stops_before_collector_runtime(self):
        result, commands = self.run_setup(FAIL_GRANT="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("aiops-runtime" in cmd for cmd in commands))

    def test_optional_prerequisites_fail_before_cloud_calls(self):
        result, commands = self.run_setup(ENABLE_AKS="true", PROVISION_AKS="false", AKS_CLUSTER="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AKS_CLUSTER", result.stderr)
        self.assertFalse(any(cmd[0] == "az" for cmd in commands))

    def test_grafana_create_and_dashboard_bindings(self):
        result, commands = self.run_setup(DEPLOY_GRAFANA="true", GRAFANA_ADMIN_PRINCIPAL_ID=CLIENT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(cmd[:4] == ["az", "grafana", "data-source", "create"] for cmd in commands))
        imports = [cmd for cmd in commands if cmd[:4] == ["az", "grafana", "dashboard", "import"]]
        self.assertEqual(len(imports), 3)


if __name__ == "__main__":
    unittest.main()
