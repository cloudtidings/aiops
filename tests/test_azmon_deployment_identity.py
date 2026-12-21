"""Offline tests for scoped Azure Monitor deployment identity setup."""

import argparse
import importlib.util
import io
from pathlib import Path
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "azmon_identity", Path(__file__).resolve().parents[1] / "scripts" / "setup-azmon-deployment-identity.py"
)
identity = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(identity)

SUBSCRIPTION = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"
APP = "33333333-3333-4333-8333-333333333333"
PRINCIPAL = "44444444-4444-4444-8444-444444444444"
WORKSPACE = "55555555-5555-4555-8555-555555555555"
GROUP = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/demo"
SOURCE = GROUP + "/providers/Microsoft.OperationalInsights/workspaces/logs"
ROLE_ID = GROUP + "/providers/Microsoft.Authorization/roleDefinitions/66666666-6666-4666-8666-666666666666"


def existing_role():
    return {
        "id": ROLE_ID, "roleType": "CustomRole", "assignableScopes": [GROUP],
        "permissions": [{"actions": list(identity.ACTIONS), "notActions": [], "dataActions": [], "notDataActions": []}],
    }


class Client:
    def __init__(self, roles=()):
        self.roles = list(roles)
        self.mutations = []

    def request(self, method, path):
        return 200, {}, {"displayName": "Fabric demo"}

    def list_all(self, path):
        return self.roles

    def mutate(self, method, path, body):
        self.mutations.append((method, path, body))
        return body


class Azure:
    def __init__(self, existing_app=False, assignment=False, role=True):
        self.existing_app = existing_app
        self.assignment = assignment
        self.role = role
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("account", "show"):
            return {"id": SUBSCRIPTION, "tenantId": TENANT}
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
        if args[:3] == ("role", "assignment", "list"):
            return [self.grant()] if self.assignment else []
        if args[:3] == ("role", "assignment", "create"):
            return self.grant()
        raise AssertionError(args)

    @staticmethod
    def grant():
        return {"principalId": PRINCIPAL, "scope": SOURCE, "roleDefinitionId": ROLE_ID}


def arguments(**overrides):
    values = {
        "subscription": SUBSCRIPTION, "resource_group": "demo",
        "log_analytics_workspace": "logs", "fabric_workspace_id": WORKSPACE,
        "app_id": None, "name": "deployment", "apply": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class DeploymentIdentityTests(unittest.TestCase):
    def run_setup(self, args, azure, client):
        with patch.object(identity, "azure", azure), redirect_stdout(io.StringIO()):
            identity.configure(args, client)

    def test_preview_makes_no_changes(self):
        az = Azure()
        client = Client()
        self.run_setup(arguments(), az, client)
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
        assignment = next(call for call in az.calls if call[:3] == ("role", "assignment", "create"))
        self.assertEqual(assignment[assignment.index("--scope") + 1], SOURCE)
        listing = next(call for call in az.calls if call[:3] == ("role", "assignment", "list"))
        self.assertEqual(listing[listing.index("--scope") + 1], SOURCE)
        self.assertNotIn("--all", listing)
        self.assertFalse(any("credential" in call for call in az.calls))

    def test_reuses_explicit_identity_and_existing_grants(self):
        az = Azure(existing_app=True, assignment=True)
        client = Client([{"principal": {"id": PRINCIPAL}, "role": "Contributor"}])
        self.run_setup(arguments(app_id=APP, apply=True), az, client)
        self.assertFalse(client.mutations)
        self.assertFalse(any("create" in call for call in az.calls))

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
