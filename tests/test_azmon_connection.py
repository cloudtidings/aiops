"""Offline tests for the Azure Monitor connection script."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import unittest
import urllib.error
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "create-azmon-connection.py"
APP = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"
USER = "33333333-3333-4333-8333-333333333333"
CONNECTION = "44444444-4444-4444-8444-444444444444"
WORKSPACE = "55555555-5555-4555-8555-555555555555"


class ConnectionTests(unittest.TestCase):
    def run_script(self, *, reuse=False, mismatch=False, grant_failure=False,
                   existing_role="Owner", caller_role="Owner", grant_role="Owner", as_json=False,
                   expected_source=WORKSPACE):
        requests = []
        commands = []
        env = {
            "AZURE_CONFIG_DIR": "sp-profile",
            "KEY_VAULT_READER_PROFILE": "reader-profile",
            "AZURE_DEPLOYMENT_APP_ID": APP,
            "AZURE_TENANT_ID": TENANT,
            "LOG_ANALYTICS_WORKSPACE_ID": expected_source,
        }
        if reuse or mismatch or grant_failure:
            env["AZMON_CONNECTION_ID"] = CONNECTION

        def fake_az(args, **kwargs):
            profile = kwargs["env"]["AZURE_CONFIG_DIR"]
            commands.append((args, profile))
            if args[1:3] == ["account", "show"]:
                account = ({"user": {"type": "servicePrincipal", "name": APP}, "tenantId": TENANT}
                           if profile == "sp-profile" else {"user": {"type": "user", "name": "admin"}})
                output = json.dumps(account)
            elif args[1:4] == ["monitor", "log-analytics", "workspace"]:
                output = WORKSPACE
            elif args[1:4] == ["ad", "signed-in-user", "show"]:
                output = USER
            elif args[1:4] == ["keyvault", "secret", "show"]:
                output = "test-secret"
            elif args[1:3] == ["account", "get-access-token"]:
                output = "test-token"
            else:
                raise AssertionError(args)
            return subprocess.CompletedProcess(args, 0, output, "")

        def fake_fabric(request, timeout):
            path = request.full_url.split("/v1/", 1)[1]
            requests.append((request.method, path))
            self.assertEqual(request.get_header("X-ms-fabric-skill"), "azmon-mirroredcatalogs-operations-cli")
            if request.method == "POST" and path == "connections":
                body = json.loads(request.data)
                self.assertEqual(body["credentialDetails"]["credentials"]["servicePrincipalSecret"], "test-secret")
                response = {"id": CONNECTION, "displayName": "example"}
            elif request.method == "GET" and path == f"connections/{CONNECTION}":
                source = "different-workspace" if mismatch else WORKSPACE
                response = {
                    "displayName": "example",
                    "connectionDetails": {"type": "AzureMonitorMirroredCatalog", "path": source + ";endpoint"},
                    "credentialDetails": {"credentialType": "ServicePrincipal"},
                    "myRole": caller_role,
                }
            elif request.method == "GET" and path == f"connections/{CONNECTION}/roleAssignments":
                response = ({"value": [{"id": USER, "principal": {"id": USER, "type": "User"},
                                        "role": existing_role}]}
                            if reuse else {"value": [], "continuationToken": "next"})
            elif request.method == "GET" and path.endswith("?continuationToken=next"):
                response = {"value": []}
            elif request.method == "POST" and path == f"connections/{CONNECTION}/roleAssignments":
                if grant_failure:
                    raise urllib.error.HTTPError(
                        request.full_url, 403, "Forbidden", {}, io.BytesIO(b'{"errorCode":"Denied"}')
                    )
                self.assertEqual(json.loads(request.data), {
                    "principal": {"id": USER, "type": "User"}, "role": "Owner",
                })
                response = {"principal": {"id": USER, "type": "User"}, "role": grant_role}
            elif request.method == "PATCH" and path == f"connections/{CONNECTION}/roleAssignments/{USER}":
                if grant_failure:
                    raise urllib.error.HTTPError(
                        request.full_url, 403, "Forbidden", {}, io.BytesIO(b'{"errorCode":"Denied"}')
                    )
                self.assertEqual(json.loads(request.data), {"role": "Owner"})
                response = {"principal": {"id": USER, "type": "User"}, "role": grant_role}
            else:
                raise AssertionError((request.method, path))
            return io.BytesIO(json.dumps(response).encode())

        with patch("sys.argv", [str(SCRIPT)] + (["--json"] if as_json else [])), \
                patch.dict(os.environ, env, clear=True), patch("shutil.which", return_value="az"), \
                patch("subprocess.run", side_effect=fake_az), \
                patch("urllib.request.urlopen", side_effect=fake_fabric), \
                contextlib.redirect_stderr(io.StringIO()) as messages, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            try:
                runpy.run_path(str(SCRIPT), run_name="__main__")
            except SystemExit as error:
                failure = str(error)
            else:
                failure = None
        self.assertNotIn("test-secret", output.getvalue() + messages.getvalue())
        self.assertFalse(any("test-secret" in argument for args, _ in commands for argument in args))
        return requests, commands, failure, output.getvalue()

    def test_creates_and_shares_connection(self):
        requests, commands, failure, output = self.run_script()
        self.assertIsNone(failure)
        self.assertIn(f"Connection setup succeeded: example ({CONNECTION})", output)
        self.assertIn("Connection Owner access granted to admin.", output)
        self.assertIn(("POST", f"connections/{CONNECTION}/roleAssignments"), requests)
        self.assertEqual(next(profile for args, profile in commands if args[1:4] == [
            "keyvault", "secret", "show",
        ]), "reader-profile")

    def test_reuses_existing_connection_and_grant(self):
        requests, commands, failure, output = self.run_script(reuse=True)
        self.assertIsNone(failure)
        self.assertIn(f"Connection setup succeeded: example ({CONNECTION})", output)
        self.assertFalse(any(method == "POST" for method, _ in requests))
        self.assertFalse(any(args[1:4] == ["keyvault", "secret", "show"] for args, _ in commands))

    def test_json_returns_only_verified_ids_and_never_reports_partial_success(self):
        for reuse in (False, True):
            with self.subTest(reuse=reuse):
                _, _, failure, output = self.run_script(as_json=True, reuse=reuse)
                self.assertIsNone(failure)
                self.assertEqual(json.loads(output), {"connectionId": CONNECTION, "sourceWorkspaceId": WORKSPACE})
        _, _, failure, output = self.run_script(as_json=True, grant_failure=True)
        self.assertIn("Denied", failure)
        self.assertEqual(output, "")

    def test_wrong_source_id_stops_before_reading_secret_or_creating_connection(self):
        requests, commands, failure, _ = self.run_script(expected_source=TENANT)
        self.assertIn("LOG_ANALYTICS_WORKSPACE_ID", failure)
        self.assertEqual(requests, [])
        self.assertFalse(any("keyvault" in args for args, _ in commands))

    def test_upgrades_existing_lower_role_to_owner(self):
        for role in ("User", "UserWithReshare"):
            with self.subTest(role=role):
                requests, _, failure, output = self.run_script(reuse=True, existing_role=role)
                self.assertIsNone(failure)
                self.assertIn(("PATCH", f"connections/{CONNECTION}/roleAssignments/{USER}"), requests)
                self.assertIn("Connection Owner access granted to admin.", output)

    def test_rejects_pending_owner_without_success(self):
        for options in ({"reuse": True, "existing_role": "PendingOwner"}, {"grant_role": "PendingOwner"}):
            with self.subTest(options=options):
                _, _, failure, output = self.run_script(**options)
                self.assertIn("ownership is pending", failure)
                self.assertNotIn("Connection setup succeeded:", output)

    def test_caller_must_be_owner_to_upgrade_role(self):
        requests, _, failure, output = self.run_script(
            reuse=True, existing_role="User", caller_role="UserWithReshare"
        )
        self.assertIn("service principal must be a connection Owner", failure)
        self.assertNotIn("Connection setup succeeded:", output)
        self.assertFalse(any(method == "PATCH" for method, _ in requests))

    def test_rejects_mismatched_existing_connection(self):
        requests, _, failure, output = self.run_script(mismatch=True)
        self.assertIn("does not match", failure)
        self.assertNotIn("Connection setup succeeded:", output)
        self.assertFalse(any(method == "POST" for method, _ in requests))

    def test_grant_failure_reports_connection_for_safe_retry(self):
        _, _, failure, output = self.run_script(grant_failure=True)
        self.assertIn("Denied", failure)
        self.assertIn(f"AZMON_CONNECTION_ID={CONNECTION}", failure)
        self.assertNotIn("Connection setup succeeded:", output)


if __name__ == "__main__":
    unittest.main()
