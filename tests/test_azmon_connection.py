"""Offline tests for the Azure Monitor connection script."""

import contextlib
from functools import partial
import importlib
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
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    bootstrap = importlib.import_module("azure_deployment").bootstrap

APP = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"
USER = "33333333-3333-4333-8333-333333333333"
CONNECTION = "44444444-4444-4444-8444-444444444444"
WORKSPACE = "55555555-5555-4555-8555-555555555555"
FABRIC = "66666666-6666-4666-8666-666666666666"
SP = "77777777-7777-4777-8777-777777777777"
ADMIN = "88888888-8888-4888-8888-888888888888"
ASSIGNMENT = "99999999-9999-4999-8999-999999999999"
ROLES = f"connections/{CONNECTION}/roleAssignments"


def assignment(principal_id, kind="User", role="Owner", assignment_id=None):
    return {"id": assignment_id or principal_id, "principal": {"id": principal_id, "type": kind}, "role": role}


class ConnectionTests(unittest.TestCase):
    def run_script(self, *, reuse=False, mismatch=False, grant_failure=False,
                   existing_role="Owner", caller_role="Owner", grant_role="Owner", as_json=False,
                   expected_source=WORKSPACE, mode="ServicePrincipal", credential=None, supported=None,
                   discover=False, user_type="user", required_extra=False, setup=False,
                   admin_id=ADMIN, admin_type="User", roles=None, persist=True,
                   partial_grant=False, stale_readback=False, unset=()):
        requests = []
        commands = []
        self.sleep = Mock()
        if roles is None:
            roles = [assignment(USER, role=existing_role)] if reuse else []
        self.roles = {entry["id"]: entry for entry in roles}
        argv = [str(SCRIPT)] + (["--json"] if as_json else [])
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
        else:
            env.update(AZURE_KEY_VAULT_NAME="test-vault", AZURE_KEY_VAULT_SECRET_NAME="deployment-credential")
        if setup:
            argv.append("--grant-setup-owners")
            env.update(AZURE_CONFIG_DIR="user-profile", AZURE_DEPLOYMENT_APP_ID=APP,
                       FABRIC_ADMIN_PRINCIPAL_ID=admin_id, FABRIC_ADMIN_PRINCIPAL_TYPE=admin_type)
            if mode == "ServicePrincipal":
                env["FABRIC_SP_PROFILE"] = "sp-profile"
        if reuse or mismatch or grant_failure:
            env["AZMON_CONNECTION_ID"] = CONNECTION
        for key in unset:
            del env[key]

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
            elif args[1:4] == ["ad", "sp", "list"]:
                self.assertEqual(profile, "user-profile")
                self.assertEqual(args[4:6], ["--filter", f"appId eq '{APP}'"])
                output = json.dumps([{"appId": APP, "id": SP}])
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
                response = {"value": [], "continuationToken": "next"} if discover else {"value": []}
            elif request.method == "GET" and path == "connections?continuationToken=next":
                response = {"value": [item]}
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
            elif request.method == "GET" and path == ROLES:
                response = {"value": [], "continuationToken": "next"}
            elif request.method == "GET" and path == ROLES + "?continuationToken=next":
                stale = stale_readback and requests.count(("GET", ROLES)) == 2
                response = {"value": list(roles) if stale else list(self.roles.values())}
            elif request.method == "GET" and path.startswith(ROLES + "/"):
                response = self.roles[path.rsplit("/", 1)[1]]
            elif ((request.method == "POST" and path == ROLES)
                  or (request.method == "PATCH" and path.startswith(ROLES + "/"))):
                if grant_failure:
                    raise urllib.error.HTTPError(
                        request.full_url, 403, "Forbidden", {}, io.BytesIO(b'{"errorCode":"Denied"}')
                    )
                body = json.loads(request.data)
                if request.method == "POST":
                    principal = body.pop("principal")
                    role_id = principal["id"]
                    self.assertNotIn(role_id, self.roles)
                else:
                    role_id = path.rsplit("/", 1)[1]
                    principal = self.roles[role_id]["principal"]
                self.assertEqual(body, {"role": "Owner"})
                response = {"id": role_id, "principal": principal, "role": grant_role}
                if persist:
                    self.roles[role_id] = response
                if partial_grant:
                    response = {"id": role_id, "role": grant_role}
            else:
                raise AssertionError((request.method, path))
            result = io.BytesIO(json.dumps(response).encode())
            result.status, result.headers = 200, {}
            return result

        with patch("sys.argv", argv), \
                patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]), \
                patch.dict(os.environ, env, clear=True), patch("shutil.which", return_value="az"), \
                patch("subprocess.run", side_effect=fake_az), \
                patch.object(bootstrap, "FabricClient", partial(bootstrap.FabricClient, sleep=self.sleep)), \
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
        self.assertEqual(self.roles, {USER: assignment(USER)})
        self.assertEqual(next(profile for args, profile in commands if args[1:4] == [
            "keyvault", "secret", "show",
        ]), "reader-profile")

    def test_reuses_existing_connection_and_grant(self):
        requests, commands, failure, output = self.run_script(reuse=True)
        self.assertIsNone(failure)
        self.assertIn(f"Connection setup succeeded: example ({CONNECTION})", output)
        self.assertFalse(any(method == "POST" for method, _ in requests))
        self.assertFalse(any(args[1:4] == ["keyvault", "secret", "show"] for args, _ in commands))

    def test_missing_name_allows_reuse_but_never_creation(self):
        for mode in ("ServicePrincipal", "WorkspaceIdentity"):
            unset = ("AZMON_CONNECTION_NAME",)
            if mode == "ServicePrincipal":
                unset += ("AZURE_KEY_VAULT_NAME", "AZURE_KEY_VAULT_SECRET_NAME")
            for discover in (False, True):
                with self.subTest(mode=mode, discover=discover):
                    requests, commands, failure, output = self.run_script(
                        mode=mode, discover=discover, roles=[assignment(USER)], unset=unset, as_json=True)
                    if discover:
                        self.assertIsNone(failure)
                        self.assertEqual(json.loads(output), {"connectionId": CONNECTION, "sourceWorkspaceId": WORKSPACE})
                    else:
                        self.assertIn("AZMON_CONNECTION_NAME", failure or "")
                        self.assertEqual(output, "")
                    self.assertTrue(all(method == "GET" for method, _ in requests))
                    self.assertFalse(any("keyvault" in args for args, _ in commands))

    def test_standalone_sp_never_guesses_deployment_or_vault_settings(self):
        for key in ("AZURE_TENANT_ID", "AZURE_SUBSCRIPTION_ID", "AZURE_DEPLOYMENT_APP_ID",
                    "LOG_ANALYTICS_RESOURCE_GROUP", "LOG_ANALYTICS_WORKSPACE", "KEY_VAULT_READER_PROFILE",
                    "AZURE_KEY_VAULT_NAME", "AZURE_KEY_VAULT_SECRET_NAME"):
            with self.subTest(key=key):
                requests, commands, failure, output = self.run_script(unset=(key,), as_json=True)
                self.assertIn(key, failure or "")
                self.assertEqual(output, "")
                self.assertTrue(all(method == "GET" for method, _ in requests))
                self.assertFalse(any("keyvault" in args for args, _ in commands))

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

    def test_setup_verifies_deployment_and_admin_owners_after_creation_in_both_modes(self):
        for mode, kind in (("WorkspaceIdentity", "Group"), ("ServicePrincipal", "User")):
            with self.subTest(mode=mode):
                deployment = assignment(SP, "ServicePrincipal")
                requests, commands, failure, output = self.run_script(
                    mode=mode, setup=True, admin_type=kind, as_json=True,
                    roles=[deployment] if mode == "ServicePrincipal" else [])
                self.assertIsNone(failure)
                self.assertEqual(json.loads(output), {"connectionId": CONNECTION, "sourceWorkspaceId": WORKSPACE})
                expected = [deployment, assignment(ADMIN, kind)]
                if mode == "ServicePrincipal":
                    expected.append(assignment(USER))
                else:
                    self.assertEqual({profile for _, profile in commands}, {"user-profile"})
                    self.assertFalse(any("keyvault" in args for args, _ in commands))
                self.assertCountEqual(self.roles.values(), expected)
                self.assertEqual(requests.count(("POST", ROLES)), 2)
                self.assertEqual(requests.count(("GET", ROLES)), 2)

    def test_setup_upgrades_by_assignment_id_and_retains_owners_on_rerun(self):
        unrelated = assignment(USER, role="User")
        roles = [unrelated, assignment(SP, "ServicePrincipal", "User", ASSIGNMENT),
                 assignment(ADMIN, role="UserWithReshare")]
        requests, _, failure, _ = self.run_script(mode="WorkspaceIdentity", setup=True, discover=True, roles=roles)
        self.assertIsNone(failure)
        self.assertCountEqual([path for method, path in requests if method == "PATCH"],
                              [f"{ROLES}/{ASSIGNMENT}", f"{ROLES}/{ADMIN}"])
        self.assertCountEqual(self.roles.values(), [unrelated, assignment(SP, "ServicePrincipal", "Owner", ASSIGNMENT),
                                                   assignment(ADMIN)])
        requests, _, failure, _ = self.run_script(
            mode="WorkspaceIdentity", setup=True, reuse=True, caller_role="User", roles=self.roles.values())
        self.assertIsNone(failure)
        self.assertTrue(all(method == "GET" for method, _ in requests))

    def test_setup_shares_once_when_admin_is_also_the_reader(self):
        requests, commands, failure, _ = self.run_script(
            setup=True, reuse=True, admin_id=USER, roles=[assignment(SP, "ServicePrincipal")])
        self.assertIsNone(failure)
        self.assertEqual(requests.count(("POST", ROLES)), 1)
        self.assertEqual(self.roles[USER], assignment(USER))
        self.assertFalse(any("keyvault" in args for args, _ in commands))

    def test_retry_discovers_partially_shared_connection_and_only_adds_missing_owner(self):
        deployment = assignment(SP, "ServicePrincipal")
        requests, commands, failure, output = self.run_script(
            setup=True, mode="WorkspaceIdentity", discover=True, roles=[deployment], as_json=True, partial_grant=True)
        self.assertIsNone(failure)
        self.assertEqual(json.loads(output), {"connectionId": CONNECTION, "sourceWorkspaceId": WORKSPACE})
        self.assertEqual([(method, path) for method, path in requests if method != "GET"], [("POST", ROLES)])
        self.assertEqual(self.roles, {SP: deployment, ADMIN: assignment(ADMIN)})
        self.assertFalse(any("keyvault" in args for args, _ in commands))

    def test_same_name_with_wrong_credential_or_pending_access_never_creates_a_duplicate(self):
        for credential, role in (("OAuth2", "Owner"), ("ServicePrincipal", "PendingOwner")):
            with self.subTest(credential=credential, role=role):
                requests, commands, failure, output = self.run_script(
                    discover=True, as_json=True, credential=credential, caller_role=role)
                self.assertIsNotNone(failure)
                self.assertIn(("GET", f"connections/{CONNECTION}"), requests)
                self.assertTrue(all(method == "GET" for method, _ in requests))
                self.assertFalse(any("keyvault" in args for args, _ in commands))
                self.assertEqual(output, "")

    def test_incomplete_grant_response_and_delayed_owner_list_retry_only_reads(self):
        requests, _, failure, output = self.run_script(
            setup=True, mode="WorkspaceIdentity", as_json=True, partial_grant=True, stale_readback=True)
        self.assertIsNone(failure)
        self.assertEqual(json.loads(output), {"connectionId": CONNECTION, "sourceWorkspaceId": WORKSPACE})
        self.assertEqual(requests.count(("POST", "connections")), 1)
        self.assertEqual(requests.count(("POST", ROLES)), 2)
        self.assertEqual(requests.count(("GET", ROLES)), 3)
        self.sleep.assert_called_once()

    def test_setup_rechecks_unclear_deployment_owner_by_assignment_id_without_regranting(self):
        for kind in ("User", None, "servicePrincipal"):
            with self.subTest(kind=kind):
                owner = assignment(SP, kind, assignment_id=ASSIGNMENT)
                if kind is None:
                    del owner["principal"]["type"]
                requests, _, failure, output = self.run_script(
                    setup=True, mode="WorkspaceIdentity", reuse=True, caller_role="User",
                    roles=[owner, assignment(ADMIN)], as_json=True)
                self.assertIsNone(failure)
                self.assertIn(("GET", f"{ROLES}/{ASSIGNMENT}"), requests)
                self.assertTrue(all(method == "GET" for method, _ in requests))
                self.assertEqual(json.loads(output), {"connectionId": CONNECTION, "sourceWorkspaceId": WORKSPACE})

    def test_setup_rejects_wrong_or_pending_owner_before_any_grants(self):
        wrong_app = assignment(SP, "ServicePrincipal", "User")
        wrong_app["principal"]["servicePrincipalDetails"] = {"aadAppId": ADMIN}
        for role, error in ((assignment(SP, "User", "User"), "expected ServicePrincipal"),
                            (assignment(SP, "Group"), "expected ServicePrincipal"),
                            (assignment(SP, "ServicePrincipal", "PendingOwner"), "ownership is pending"),
                            (assignment(SP, "User", assignment_id="invalid"), "assignment ID"),
                            (wrong_app, "does not match AZURE_DEPLOYMENT_APP_ID"),
                            (assignment(ADMIN, "Group"), "FABRIC_ADMIN_PRINCIPAL_ID"),
                            (assignment(ADMIN, role="PendingOwner"), "ownership is pending")):
            with self.subTest(role=role):
                requests, _, failure, output = self.run_script(
                    setup=True, mode="WorkspaceIdentity", reuse=True, roles=[role], as_json=True)
                self.assertIn(error, failure)
                self.assertTrue(all(method == "GET" for method, _ in requests))
                self.assertEqual(output, "")

    def test_setup_does_not_return_ids_when_owner_readback_is_missing(self):
        requests, _, failure, output = self.run_script(
            setup=True, mode="WorkspaceIdentity", reuse=True, roles=[], persist=False, as_json=True)
        self.assertEqual(requests.count(("POST", ROLES)), 2)
        self.assertEqual(requests.count(("GET", ROLES)), 5)
        self.assertIn("did not confirm", failure)
        self.assertIn(f"AZMON_CONNECTION_ID={CONNECTION}", failure)
        self.assertEqual(output, "")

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
        self.assertEqual(requests.count(("POST", "connections")), 1)
        self.assertIn("does not match", failure)
        self.assertIn(f"AZMON_CONNECTION_ID={CONNECTION}", failure)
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
