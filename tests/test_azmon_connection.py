"""Offline tests for the Azure Monitor connection script."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
import urllib.error
from unittest.mock import Mock, patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "create-azmon-connection.py"
APP = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"
USER = "33333333-3333-4333-8333-333333333333"
CONNECTION = "44444444-4444-4444-8444-444444444444"
WORKSPACE = "55555555-5555-4555-8555-555555555555"
FABRIC = "66666666-6666-4666-8666-666666666666"


class ConnectionTests(unittest.TestCase):
    def run_script(self, *, reuse=False, mismatch=False, grant_failure=False,
                   existing_role="Owner", caller_role="Owner", grant_role="Owner", as_json=False,
                   expected_source=WORKSPACE, mode="ServicePrincipal", credential=None, supported=None,
                   discover=False, user_type="user", required_extra=False):
        requests = []
        commands = []
        env = {
            "AZURE_CONFIG_DIR": "user-profile" if mode == "WorkspaceIdentity" else "sp-profile",
            "AZURE_SUBSCRIPTION_ID": FABRIC,
            "KEY_VAULT_READER_PROFILE": "reader-profile",
            "AZURE_DEPLOYMENT_APP_ID": APP,
            "AZURE_TENANT_ID": TENANT,
            "LOG_ANALYTICS_WORKSPACE_ID": expected_source,
            "LOG_ANALYTICS_WORKSPACE": "logs", "LOG_ANALYTICS_RESOURCE_GROUP": "source",
            "AZMON_CONNECTION_NAME": "example", "FABRIC_WORKSPACE_ID": FABRIC, "AZMON_AUTH_MODE": mode,
        }
        if mode == "WorkspaceIdentity":
            env["FABRIC_SP_PROFILE"] = "unused-sp"
            del env["KEY_VAULT_READER_PROFILE"], env["AZURE_DEPLOYMENT_APP_ID"]
        if reuse or mismatch or grant_failure:
            env["AZMON_CONNECTION_ID"] = CONNECTION

        def fake_az(args, **kwargs):
            profile = (kwargs.get("env") or os.environ)["AZURE_CONFIG_DIR"]
            commands.append((args, profile))
            if args[1:3] == ["account", "show"]:
                user = ({"type": "servicePrincipal", "name": APP}
                        if profile == "sp-profile" else {"type": user_type, "name": "admin"})
                account = {"user": user, "tenantId": TENANT, "id": FABRIC, "environmentName": "AzureCloud"}
                output = json.dumps(account)
            elif args[1:4] == ["monitor", "log-analytics", "workspace"]:
                output = json.dumps(WORKSPACE)
            elif args[1:4] == ["ad", "signed-in-user", "show"]:
                output = json.dumps(USER)
            elif args[1:4] == ["keyvault", "secret", "show"]:
                output = "test-secret"
            elif args[1:3] == ["account", "get-access-token"]:
                output = "test-token"
            else:
                raise AssertionError(args)
            return subprocess.CompletedProcess(args, 0, output, "")

        def fake_fabric(request, timeout):
            self.assertGreater(timeout, 0)
            path = request.full_url.split("/v1/", 1)[1]
            requests.append((request.method, path))
            self.assertEqual(request.get_header("X-ms-fabric-skill"), "azmon-mirroredcatalogs-operations-cli")
            source = "different-workspace" if mismatch else WORKSPACE
            item = {
                "id": CONNECTION, "displayName": "example",
                "connectionDetails": {"type": "AzureMonitorMirroredCatalog", "path": source + ";endpoint"},
                "credentialDetails": {"credentialType": credential or mode}, "myRole": caller_role,
            }
            if request.method == "GET" and path == f"workspaces/{FABRIC}":
                response = {"id": FABRIC, "workspaceIdentity": {"applicationId": APP, "servicePrincipalId": USER}}
            elif request.method == "GET" and path == "connections":
                response = {"value": [item] if discover else []}
            elif request.method == "GET" and path == "connections/supportedConnectionTypes?showAllCreationMethods=true":
                parameters = [{"name": "workspaceId", "dataType": "Text", "required": True}]
                if required_extra:
                    parameters.append({"name": "other", "dataType": "Text", "required": True})
                response = {"value": [{"type": "AzureMonitorMirroredCatalog",
                                       "supportedCredentialTypes": supported if supported is not None else [mode],
                                       "creationMethods": [{"name": "Advertised", "parameters": parameters}]}]}
            elif request.method == "POST" and path == "connections":
                body = json.loads(request.data)
                credentials = body["credentialDetails"]["credentials"]
                self.assertFalse(body["credentialDetails"]["skipTestConnection"])
                self.assertEqual(body["connectionDetails"], {"type": "AzureMonitorMirroredCatalog",
                                 "creationMethod": "Advertised",
                                 "parameters": [{"name": "workspaceId", "dataType": "Text", "value": WORKSPACE}]})
                if mode == "WorkspaceIdentity":
                    self.assertEqual(credentials, {"credentialType": "WorkspaceIdentity"})
                else:
                    self.assertEqual(credentials, {"credentialType": "ServicePrincipal", "tenantId": TENANT,
                                                   "servicePrincipalClientId": APP, "servicePrincipalSecret": "test-secret"})
                response = {"id": CONNECTION, "displayName": "example"}
            elif request.method == "GET" and path == f"connections/{CONNECTION}":
                response = item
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
            result = io.BytesIO(json.dumps(response).encode())
            result.status, result.headers = 200, {}
            return result

        with patch("sys.argv", [str(SCRIPT)] + (["--json"] if as_json else [])), \
                patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]), \
                patch.dict(os.environ, env, clear=True), patch("shutil.which", return_value="az"), \
                patch("subprocess.run", side_effect=fake_az), \
                patch("urllib.request.build_opener", return_value=Mock(open=fake_fabric)), \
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

    def test_workspace_identity_uses_only_the_user_profile_without_secrets_or_sharing(self):
        for options in ({}, {"reuse": True}, {"discover": True}):
            with self.subTest(options=options):
                requests, commands, failure, output = self.run_script(
                    mode="WorkspaceIdentity", caller_role="User", as_json=True, **options)
                self.assertIsNone(failure)
                self.assertEqual(json.loads(output), {"connectionId": CONNECTION, "sourceWorkspaceId": WORKSPACE})
                self.assertEqual({profile for _, profile in commands}, {"user-profile"})
                self.assertFalse(any("keyvault" in args or "ad" in args for args, _ in commands))
                self.assertFalse(any("roleAssignments" in path for _, path in requests))
                self.assertEqual(requests.count(("POST", "connections")), 0 if options else 1)
                self.assertEqual(requests[-1], ("GET", f"connections/{CONNECTION}"))

    def test_unsupported_or_mismatched_authentication_never_falls_back_or_reads_secrets(self):
        for options in ({"supported": ["ServicePrincipal"]}, {"required_extra": True},
                        {"reuse": True, "credential": "ServicePrincipal"}, {"user_type": "servicePrincipal"}):
            with self.subTest(options=options):
                requests, commands, failure, output = self.run_script(mode="WorkspaceIdentity", as_json=True, **options)
                self.assertIsNotNone(failure)
                self.assertEqual(output, "")
                self.assertFalse(any(method != "GET" for method, _ in requests))
                self.assertFalse(any("keyvault" in args for args, _ in commands))
        requests, commands, failure, _ = self.run_script(reuse=True, credential="WorkspaceIdentity")
        self.assertIn("ServicePrincipal", failure)
        self.assertFalse(any(method != "GET" for method, _ in requests))
        self.assertFalse(any("keyvault" in args for args, _ in commands))

    def test_new_workspace_connection_must_pass_readback_before_returning_ids(self):
        requests, _, failure, output = self.run_script(mode="WorkspaceIdentity", as_json=True, credential="OAuth2")
        self.assertIn(("POST", "connections"), requests)
        self.assertIn("does not match", failure)
        self.assertEqual(output, "")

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
