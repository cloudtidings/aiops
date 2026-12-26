"""Exercise the installer's Entra-to-Rayfin handoff without credentials or live services."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    azure = importlib.import_module("azure_deployment")
    ledger = azure.load_script("setup-sre-ledger")

TENANT, SUB, WORKSPACE, ITEM, CLIENT, OBJECT, DEPLOYER, KEY = (
    f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 9))
VALUE = b"dummy-only-for-stdin~!$&="


class LedgerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Path(folder.name) / "rti-aiops"
        (self.app / "rayfin").mkdir(parents=True)
        self.target = {"fabricWorkspaceId": WORKSPACE, "fabricTenantId": TENANT,
                       "fabricItemId": ITEM, "itemName": "rti-aiops-app"}
        self.registration = {"appId": CLIENT, "id": OBJECT, "signInAudience": "AzureADMyOrg"}
        self.eventhouse = {"FABRIC_WORKSPACE_ID": WORKSPACE, "KUSTO_CLUSTER_URI": "https://test.kusto.fabric.microsoft.com/",
                           "KUSTO_DATABASE": "Deployed-Observability"}
        self.names = {"SRE_OPERATORS"}
        self.writes = []
        self.requests = []
        self.fail_on = None
        self.output = io.StringIO()

    def run_seed(self, item_name="rti-aiops-app", *, with_eventhouse=False, client_id=CLIENT, operators=None):
        (self.app / "rayfin/.deployments.json").write_text(json.dumps({
            "active": "demo", "deployments": {"demo": self.target},
        }))
        env = dict(AZURE_TENANT_ID=TENANT, AZURE_SUBSCRIPTION_ID=SUB, AZURE_DEPLOYMENT_APP_ID=DEPLOYER)
        if with_eventhouse:
            env.update(self.eventhouse)
        if operators:
            env.update(operators)
        with patch.dict(os.environ, env, clear=True), patch.object(ledger, "APP", self.app), \
                patch.object(ledger, "account"), patch.object(azure.bootstrap, "azure_json", self.azure_cli), \
                patch.object(azure.bootstrap, "azure_cli_token", return_value="fake-token"), \
                patch("urllib.request.build_opener") as opener, patch("shutil.which", return_value="npx"), \
                patch("subprocess.run", self.rayfin), redirect_stdout(self.output), redirect_stderr(self.output):
            opener.return_value.open.side_effect = self.graph
            ledger.seed(WORKSPACE, client_id, item_name, with_eventhouse=with_eventhouse,
                        with_mirror_operators=operators is not None)

    def azure_cli(self, *args):
        self.assertEqual(args[:5], ("ad", "app", "show", "--id", CLIENT))
        self.assertNotIn("--subscription", args)
        return self.registration

    def graph(self, request, **_):
        self.assertEqual(request.get_method(), "POST")
        base = f"https://graph.microsoft.com/v1.0/applications/{OBJECT}/"
        self.assertTrue(request.full_url.startswith(base))
        action = request.full_url[len(base):]
        self.requests.append((action, json.loads(request.data)))
        if action == "addPassword":
            response = io.BytesIO(json.dumps({"keyId": KEY, "secretText": VALUE.decode()}).encode())
            response.status = 200
        else:
            self.assertEqual(action, "removePassword")
            response = io.BytesIO()
            response.status = 204
        return response

    def rayfin(self, command, **options):
        self.assertEqual(options["cwd"], self.app)
        self.assertTrue(options["capture_output"])
        self.assertNotIn(VALUE.decode(), repr((command, options["env"])))
        self.assertNotIn("AIOPS_MIRROR_REFRESH_OPERATORS", options["env"])
        self.assertNotIn("AIOPS_MIRROR_SHORTCUT_OPERATORS", options["env"])
        self.assertIn("@microsoft/rayfin-cli@2.1.0", command)
        self.assertIn("--json", command)
        args = command[command.index("secret") + 1:]
        if args == ["list"]:
            result = {"count": len(self.names), "secrets": [{"name": n} for n in self.names]}
            if self.fail_on == "list":
                result["secrets"] = None
        else:
            action, name, source = args
            self.assertEqual((action, source), ("set", "--stdin"))
            self.assertNotIn(name, self.names)
            if self.fail_on == name:
                return subprocess.CompletedProcess(command, 1, VALUE, VALUE)
            self.writes.append((name, options["input"]))
            if name != "SRE_LEDGER_CLIENT_SECRET" or self.fail_on != "readback":
                self.names.add(name)
            result = {"name": name}
        return subprocess.CompletedProcess(command, 0, json.dumps({"status": "success", **result}).encode())

    def test_initial_seeding_then_rerun_does_not_rotate_or_overwrite(self):
        self.run_seed()
        self.run_seed()
        self.assertEqual(self.writes, [
            ("SRE_TENANT_ID", TENANT.encode()), ("SRE_LEDGER_CLIENT_ID", CLIENT.encode()),
            ("SRE_LEDGER_CLIENT_SECRET", VALUE),
        ])
        (action, payload), = self.requests
        self.assertEqual(action, "addPassword")
        credential = payload["passwordCredential"]
        self.assertEqual(credential["displayName"], "SRE_LEDGER_RAYFIN")
        start, end = (datetime.strptime(credential[k], "%Y-%m-%dT%H:%M:%SZ")
                      for k in ("startDateTime", "endDateTime"))
        self.assertEqual(end - start, timedelta(days=365))
        self.assertNotIn(VALUE.decode(), self.output.getvalue())

    def test_only_fills_missing_id_when_rayfin_already_has_the_credential(self):
        self.names.update(("SRE_LEDGER_CLIENT_SECRET", "SRE_TENANT_ID"))
        self.run_seed()
        self.assertEqual(self.writes, [("SRE_LEDGER_CLIENT_ID", CLIENT.encode())])
        self.assertEqual(self.requests, [])

    def test_mirror_lists_are_independent_create_only_and_do_not_require_a_ledger(self):
        refresh = "AIOPS_MIRROR_REFRESH_OPERATORS"
        shortcuts = "AIOPS_MIRROR_SHORTCUT_OPERATORS"
        self.run_seed(client_id=None, operators={refresh: "One@fixture.test, one@fixture.test, two@fixture.test"})
        self.assertEqual(self.writes, [(refresh, b"one@fixture.test,two@fixture.test")])
        self.writes.clear()
        operators = {refresh: "replacement@fixture.test", shortcuts: "writer@fixture.test"}
        self.run_seed(client_id=None, operators=operators, with_eventhouse=True)
        self.run_seed(client_id=None, operators=operators, with_eventhouse=True)
        self.assertCountEqual(self.writes, [
            (shortcuts, b"writer@fixture.test"), ("AIOPS_KQL_QUERY_URI", b"https://test.kusto.fabric.microsoft.com"),
            ("AIOPS_KQL_DATABASE", b"Deployed-Observability"),
        ])
        self.assertNotIn("@fixture.test", self.output.getvalue())
        self.assertEqual(self.requests, [])

    def test_invalid_or_empty_operator_input_cannot_create_credentials_or_grant_domain_access(self):
        for value in ("", "*", "@fixture.test", "one @fixture.test", "one@fixture.test,,two@fixture.test",
                      "one@fixture.test\n@fixture.test", ",".join(f"{i}@fixture.test" for i in range(201))):
            with self.subTest(value=value), self.assertRaises(azure.Error) as failure:
                self.run_seed(operators={"AIOPS_MIRROR_REFRESH_OPERATORS": value})
            self.assertNotIn("@fixture.test", str(failure.exception))
        self.assertEqual(self.writes, [])
        self.assertEqual(self.requests, [])

    def test_authenticated_policy_is_exclusive_to_metadata_refresh_and_create_only(self):
        name = "AIOPS_MIRROR_REFRESH_OPERATORS"
        for operators in ({"AIOPS_MIRROR_SHORTCUT_OPERATORS": "authenticated"},
                          {name: "authenticated,one@fixture.test"}):
            with self.assertRaises(azure.Error):
                self.run_seed(client_id=None, operators=operators)
        self.run_seed(client_id=None, operators={name: "authenticated"})
        self.run_seed(client_id=None, operators={name: "other@fixture.test"})
        self.assertEqual(self.writes, [(name, b"authenticated")])
        self.assertEqual(self.requests, [])

    def test_agent_identity_cannot_be_seeded_as_the_ledger_writer(self):
        with patch.dict(self.eventhouse, {"SRE_AGENT_IDENTITY_CLIENT_ID": CLIENT}), \
                self.assertRaisesRegex(azure.Error, "dedicated ledger"):
            self.run_seed(with_eventhouse=True)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.requests, [])

    def test_installer_fills_only_missing_eventhouse_settings_without_rotating_or_attesting(self):
        self.names = {"SRE_TENANT_ID", "SRE_LEDGER_CLIENT_ID", "SRE_LEDGER_CLIENT_SECRET"}
        self.run_seed(with_eventhouse=True)
        self.run_seed(with_eventhouse=True)
        self.assertEqual(self.writes, [
            ("AIOPS_KQL_QUERY_URI", b"https://test.kusto.fabric.microsoft.com"),
            ("AIOPS_KQL_DATABASE", b"Deployed-Observability"),
        ])
        self.names.remove("AIOPS_KQL_DATABASE")
        self.writes.clear()
        self.run_seed(with_eventhouse=True)
        self.assertEqual(self.writes, [("AIOPS_KQL_DATABASE", b"Deployed-Observability")])
        self.assertEqual(self.requests, [])
        self.assertNotIn("Deployed-Observability", self.output.getvalue())
        self.assertNotIn("test.kusto", self.output.getvalue())

    def test_installer_rejects_invalid_eventhouse_targets_before_writes(self):
        for change in ({"FABRIC_WORKSPACE_ID": SUB}, {"KUSTO_DATABASE": ""}, {"KUSTO_DATABASE": "bad;name"},
                       {"KUSTO_CLUSTER_URI": "https://example.test"}, {"KUSTO_CLUSTER_URI": "https://ingest-test.kusto.fabric.microsoft.com"},
                       {"KUSTO_CLUSTER_URI": "https://test.kusto.fabric.microsoft.com/path?hidden=value"}):
            with self.subTest(change=change), patch.dict(self.eventhouse, change), self.assertRaises(azure.Error) as error:
                self.run_seed(with_eventhouse=True)
            self.assertNotIn("hidden=value", str(error.exception))
        self.assertEqual(self.writes, [])
        self.assertEqual(self.requests, [])

    def test_only_the_expected_workspace_alternate_can_receive_ledger_settings(self):
        self.target["itemName"] = "rti-aiops-app-deadbeef"
        with self.assertRaises(azure.Error):
            self.run_seed(self.target["itemName"])
        self.target["itemName"] = "rti-aiops-app-00000000"
        with self.assertRaises(azure.Error):
            self.run_seed()
        self.assertEqual(self.requests, [])
        self.assertEqual(self.writes, [])
        self.run_seed(self.target["itemName"])
        self.assertIn(("SRE_LEDGER_CLIENT_SECRET", VALUE), self.writes)
        self.assertIn(self.target["itemName"], self.output.getvalue())

    def test_wrong_item_workspace_tenant_or_app_stops_before_any_writes(self):
        for target, changes in ((self.target, {"itemName": "rti-oncall"}), (self.target, {"fabricWorkspaceId": SUB}),
                                (self.target, {"fabricTenantId": SUB}), (self.registration, {"appId": DEPLOYER}),
                                (self.registration, {"signInAudience": "AzureADMultipleOrgs"})):
            with self.subTest(change=changes), patch.dict(target, changes), self.assertRaises(azure.Error):
                self.run_seed()
        self.assertEqual(self.writes, [])
        self.assertEqual(self.requests, [])

    def test_invalid_list_or_failed_id_upload_never_issues_a_password(self):
        for failure in ("list", "SRE_TENANT_ID"):
            self.fail_on = failure
            with self.subTest(failure=failure), self.assertRaises(azure.Error):
                self.run_seed()
        self.assertEqual(self.requests, [])

    def test_secret_write_failure_revokes_only_the_new_key_and_redacts_command_output(self):
        for cause in ("SRE_LEDGER_CLIENT_SECRET", "readback"):
            self.fail_on = cause
            self.requests.clear()
            with self.subTest(cause=cause):
                with self.assertRaisesRegex(azure.Error, "revoked") as failure:
                    self.run_seed()
                self.assertEqual([action for action, _ in self.requests], ["addPassword", "removePassword"])
                self.assertEqual(self.requests[1][1], {"keyId": KEY})
                self.assertNotIn(VALUE.decode(), str(failure.exception) + self.output.getvalue())
