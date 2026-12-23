"""Offline tests for scoped Azure Monitor deployment identity setup."""

import argparse
import importlib.util
import io
import os
from pathlib import Path
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "azmon_identity", Path(__file__).resolve().parents[1] / "scripts" / "setup-azmon-deployment-identity.py"
)
identity = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    SPEC.loader.exec_module(identity)

SUBSCRIPTION = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"
APP = "33333333-3333-4333-8333-333333333333"
PRINCIPAL = "44444444-4444-4444-8444-444444444444"
WORKSPACE = "55555555-5555-4555-8555-555555555555"
GROUP = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/demo"
SOURCE = GROUP + "/providers/Microsoft.OperationalInsights/workspaces/logs"
ROLE_ID = GROUP + "/providers/Microsoft.Authorization/roleDefinitions/66666666-6666-4666-8666-666666666666"
READER = "acdd72a7-3385-48ef-bd42-f606fba81ae7"


def existing_role():
    return {
        "id": ROLE_ID, "roleType": "CustomRole", "assignableScopes": [GROUP],
        "permissions": [{"actions": [
            "Microsoft.Authorization/roleAssignments/write",
            "Microsoft.OperationalInsights/workspaces/query/read",
            "Microsoft.OperationalInsights/workspaces/read",
        ], "notActions": [], "dataActions": [], "notDataActions": []}],
    }


class Client:
    def __init__(self, roles=(), workspace_identity=None, admin=True):
        self.roles = list(roles)
        self.workspace_identity = workspace_identity
        self.admin = admin
        self.mutations = []

    def request(self, method, path):
        return 200, {}, {"id": WORKSPACE, "displayName": "Fabric demo", "workspaceIdentity": self.workspace_identity}

    def list_all(self, path):
        if path == "/workspaces?roles=Admin":
            return [{"id": WORKSPACE}] if self.admin else []
        return self.roles

    def mutate(self, method, path, body):
        self.mutations.append((method, path, body))
        if path == f"/workspaces/{WORKSPACE}/provisionIdentity":
            self.workspace_identity = {"servicePrincipalId": PRINCIPAL, "applicationId": APP}
            return self.workspace_identity
        return body


class Azure:
    def __init__(self, existing_app=False, assignments=(), role=True):
        self.existing_app = existing_app
        self.assignments = set(assignments)
        self.role = role
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("account", "show"):
            return {"id": SUBSCRIPTION, "tenantId": TENANT, "user": {"type": "user"}}
        if args[:3] == ("monitor", "log-analytics", "workspace"):
            return {"id": SOURCE, "resourceGroup": "demo"}
        if args[:3] == ("role", "definition", "list"):
            return [existing_role()] if self.role else []
        if args[:3] == ("ad", "app", "list"):
            return []
        if args[:3] in (("ad", "app", "show"), ("ad", "app", "create")):
            return {"appId": APP, "signInAudience": "AzureADMyOrg"}
        if args[:3] == ("ad", "sp", "list"):
            return [{"id": PRINCIPAL, "appId": APP}] if self.existing_app else []
        if args[:3] == ("ad", "sp", "create"):
            return {"id": PRINCIPAL}
        if args[:2] == ("role", "assignment"):
            role = args[args.index("--role") + 1]
            definition = role
            if role == READER:
                definition = f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.Authorization/roleDefinitions/{role}"
            grant = {"principalId": PRINCIPAL, "scope": SOURCE, "roleDefinitionId": definition}
            if args[2] == "list":
                return [grant] if role in self.assignments else []
            if args[2] == "create":
                self.assignments.add(role)
                return grant
        raise AssertionError(args)


def arguments(**overrides):
    values = {
        "subscription": SUBSCRIPTION, "resource_group": "demo",
        "log_analytics_workspace": "logs", "fabric_workspace_id": WORKSPACE,
        "app_id": None, "name": "deployment", "apply": False, "auth_mode": "ServicePrincipal",
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class DeploymentIdentityTests(unittest.TestCase):
    def run_setup(self, args, azure, client):
        with patch.object(identity, "azure", azure), patch.dict(os.environ, AZURE_TENANT_ID=TENANT), \
                redirect_stdout(io.StringIO()) as output:
            identity.configure(args, client)
        return output.getvalue()

    def test_preview_makes_no_changes(self):
        az = Azure()
        client = Client()
        output = self.run_setup(arguments(), az, client)
        self.assertIn("Reader", output)
        self.assertFalse(client.mutations)
        self.assertFalse(any("create" in call for call in az.calls))

    def test_create_grants_only_the_target_workspace(self):
        az = Azure(role=False)
        client = Client()
        with patch.object(identity, "create_role", return_value=existing_role()) as create:
            self.run_setup(arguments(apply=True), az, client)
        self.assertEqual(create.call_args.args[0]["AssignableScopes"], [GROUP])
        self.assertEqual(len(client.mutations), 1)
        self.assertEqual(client.mutations[0][2]["role"], "Contributor")
        self.assertEqual(az.assignments, {ROLE_ID, READER})
        for call in az.calls:
            if call[:2] == ("role", "assignment"):
                self.assertEqual(call[call.index("--subscription") + 1], SUBSCRIPTION)
                self.assertEqual(call[call.index("--scope") + 1], SOURCE)
                self.assertEqual(call[call.index("--assignee-object-id") + 1], PRINCIPAL)
                self.assertNotIn("--all", call)
        self.assertFalse(any("credential" in call for call in az.calls))

    def test_reuses_explicit_identity_and_existing_grants(self):
        az = Azure(existing_app=True, assignments=(ROLE_ID, READER))
        client = Client([{"principal": {"id": PRINCIPAL}, "role": "Contributor"}])
        self.run_setup(arguments(app_id=APP, apply=True), az, client)
        self.assertFalse(client.mutations)
        self.assertFalse(any("create" in call for call in az.calls))

    def test_workspace_identity_is_provisioned_once_and_verified_at_the_exact_source(self):
        azure = Azure()
        client = Client()
        args = arguments(auth_mode="WorkspaceIdentity")
        self.run_setup(args, azure, client)
        self.assertFalse(client.mutations)
        self.assertFalse(any("create" in call for call in azure.calls))
        args.apply = True
        self.run_setup(args, azure, client)
        self.run_setup(args, azure, client)
        self.assertEqual(client.mutations, [("POST", f"/workspaces/{WORKSPACE}/provisionIdentity", None)])
        self.assertFalse(any(call[0] == "ad" for call in azure.calls))
        grants = [call for call in azure.calls if call[:3] == ("role", "assignment", "create")]
        self.assertCountEqual([call[call.index("--role") + 1] for call in grants], [ROLE_ID, READER])
        for grant in grants:
            for flag, expected in (("--assignee-object-id", PRINCIPAL), ("--assignee-principal-type", "ServicePrincipal"),
                                   ("--scope", SOURCE)):
                self.assertEqual(grant[grant.index(flag) + 1], expected)
            readback = azure.calls[azure.calls.index(grant) + 1]
            self.assertEqual(readback[:3], ("role", "assignment", "list"))
            self.assertEqual(readback[readback.index("--role") + 1], grant[grant.index("--role") + 1])

    def test_existing_creator_gets_only_reader_once_without_changing_the_custom_role(self):
        az = Azure(assignments=(ROLE_ID,))
        client = Client(workspace_identity={"applicationId": APP, "servicePrincipalId": PRINCIPAL})
        args = arguments(auth_mode="WorkspaceIdentity", apply=True)
        self.run_setup(args, az, client)
        self.run_setup(args, az, client)
        grant, = [call for call in az.calls if "create" in call or "update" in call]
        self.assertEqual(grant[:3], ("role", "assignment", "create"))
        self.assertEqual(grant[grant.index("--role") + 1], READER)
        self.assertEqual(grant[grant.index("--scope") + 1], SOURCE)
        self.assertFalse(client.mutations)

    def test_workspace_identity_provisioning_requires_admin_and_a_confirmed_principal(self):
        args = arguments(auth_mode="WorkspaceIdentity", apply=True)
        for client in (Client(admin=False), Client(workspace_identity={}), Client()):
            azure = Azure()
            with self.subTest(client=client), patch.object(client, "mutate", return_value={}), \
                    self.assertRaises(identity.bootstrap.FabricError):
                self.run_setup(args, azure, client)
            self.assertFalse(any("create" in call for call in azure.calls))

    def test_malformed_existing_workspace_stops_before_identity_or_role_writes(self):
        azure, client = Azure(), Client()
        workspace = {"id": WORKSPACE, "displayName": "\x1b[C\x1b[D"}
        with patch.object(client, "request", return_value=(200, {}, workspace)), \
                self.assertRaisesRegex(identity.bootstrap.FabricError, "WORKSPACE_NAME") as error:
            self.run_setup(arguments(auth_mode="WorkspaceIdentity", apply=True), azure, client)
        self.assertNotIn("\x1b", str(error.exception))
        self.assertEqual(client.mutations, [])
        self.assertFalse(any("create" in call for call in azure.calls))

    def test_failed_identity_operation_preserves_the_code_and_never_repeats_the_write(self):
        azure, client = Azure(), Client()
        with patch.object(client, "mutate", side_effect=identity.bootstrap.FabricError(
                "Fabric operation Failed (InternalError).")) as mutate, \
                self.assertRaisesRegex(identity.bootstrap.FabricError, "workspace identity.*InternalError"):
            self.run_setup(arguments(auth_mode="WorkspaceIdentity", apply=True), azure, client)
        mutate.assert_called_once()
        self.assertFalse(any("create" in call for call in azure.calls))

    def test_long_running_identity_provisioning_uses_verified_workspace_readback(self):
        azure = Azure(assignments=(ROLE_ID, READER))
        headers = {"x-ms-operation-id": APP}
        workspace = {"id": WORKSPACE, "displayName": "Fabric demo"}
        assigned = {**workspace, "workspaceIdentity": {"applicationId": APP, "servicePrincipalId": PRINCIPAL}}
        client = identity.bootstrap.FabricClient(sleep=lambda delay: None)
        with patch.object(client, "request", side_effect=[
                (200, {}, workspace), (200, {}, {"value": [workspace]}), (202, headers, {}),
                (200, {}, {"status": "Running"}), (200, {}, {"status": "Succeeded"}), (200, {}, assigned),
        ]) as requests:
            self.run_setup(arguments(auth_mode="WorkspaceIdentity", apply=True), azure, client)
        self.assertEqual(requests.call_args_list[2].args, ("POST", f"/workspaces/{WORKSPACE}/provisionIdentity", None))
        self.assertEqual(requests.call_args_list[3].args, ("GET", identity.bootstrap.API_ROOT + "/operations/" + APP))
        self.assertEqual(requests.call_args.args, ("GET", f"/workspaces/{WORKSPACE}"))
        self.assertFalse(any("create" in call for call in azure.calls))

    def test_missing_source_role_readback_is_not_success(self):
        client = Client(workspace_identity={"applicationId": APP, "servicePrincipalId": PRINCIPAL})
        with patch.object(identity.bootstrap, "has_assignment", return_value=False), \
                patch.object(client, "sleep", create=True), self.assertRaisesRegex(identity.bootstrap.FabricError, "not confirmed"):
            self.run_setup(arguments(auth_mode="WorkspaceIdentity", apply=True), Azure(), client)

    def test_reader_readback_at_the_wrong_scope_is_not_success(self):
        az = Azure(assignments=(ROLE_ID,))
        client = Client(workspace_identity={"applicationId": APP, "servicePrincipalId": PRINCIPAL})

        def wrong_scope(*args):
            result = az(*args)
            if args[:3] == ("role", "assignment", "list") and READER in args:
                return [dict(item, scope=GROUP) for item in result]
            return result

        with patch.object(client, "sleep", create=True), \
                self.assertRaisesRegex(identity.bootstrap.FabricError, "Reader.*not confirmed"):
            self.run_setup(arguments(auth_mode="WorkspaceIdentity", apply=True), wrong_scope, client)
        self.assertEqual(sum("create" in call for call in az.calls), 1)

    def test_rejects_broader_existing_custom_role(self):
        role = existing_role()
        role["permissions"][0]["actions"].append("*")
        with self.assertRaisesRegex(identity.bootstrap.FabricError, "differs"):
            identity.verify_role(role, identity.role_definition(GROUP))

    def test_refuses_to_guess_an_existing_app_by_name(self):
        az = Azure()
        base = az.__call__

        def duplicate(*args):
            if args[:3] == ("ad", "app", "list"):
                return [{"displayName": "deployment"}]
            return base(*args)

        with patch.object(identity, "azure", duplicate), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(identity.bootstrap.FabricError, "--app-id"):
                identity.configure(arguments(apply=True), Client())


if __name__ == "__main__":
    unittest.main()
