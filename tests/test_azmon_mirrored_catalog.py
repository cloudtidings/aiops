"""Offline tests for Azure Monitor mirrored catalog automation."""

import argparse
import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
import urllib.parse
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "azmon_catalog", Path(__file__).resolve().parents[1] / "scripts" / "create-azmon-mirrored-catalog.py"
)
catalog = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(catalog)

WORKSPACE = "11111111-1111-4111-8111-111111111111"
CONNECTION = "22222222-2222-4222-8222-222222222222"
SOURCE = "33333333-3333-4333-8333-333333333333"
ITEM = "44444444-4444-4444-8444-444444444444"


def arguments(apply=False):
    return argparse.Namespace(
        workspace_id=WORKSPACE, connection_id=CONNECTION, source_workspace_id=SOURCE,
        name="mirror", apply=apply,
    )


class Client:
    def __init__(self, existing=None, source=SOURCE, tables=True):
        self.item = existing
        self.source = source
        self.tables = tables
        self.creates = []
        self.definitions = {}
        self.requests = []

    def request(self, method, path, body=None):
        path = path.replace(catalog.bootstrap.API_ROOT, "")
        self.requests.append((method, path))
        if path == f"/workspaces/{WORKSPACE}":
            payload = {"displayName": "Fabric", "capacityId": "capacity"}
        elif path == f"/connections/{CONNECTION}":
            payload = {
                "displayName": "connection", "myRole": "Owner",
                "connectionDetails": {"type": catalog.SOURCE_TYPE, "path": self.source + ";endpoint"},
                "credentialDetails": {"credentialType": "ServicePrincipal"},
            }
        elif path == f"/workspaces/{WORKSPACE}/mirroredCatalogs":
            payload = {"value": [self.item] if self.item else []}
        elif path == f"/workspaces/{WORKSPACE}/mirroredCatalogs/{ITEM}":
            payload = self.item
        elif "/catalogmirroring/scopes?" in path:
            payload = {"value": [{"fullyQualifiedScope": [], "isSelectable": "Selectable"}]}
        elif "/catalogmirroring/tables?" in path:
            payload = {"value": [{"name": "ContainerAppSystemLogs"}] if self.tables else []}
        else:
            raise AssertionError((method, path))
        return 200, {}, payload

    def mutate(self, method, path, body, result=False):
        if path.endswith("/getDefinition"):
            self.assert_result_requested(result)
            return {"definition": self.definitions[ITEM]}
        self.assert_result_requested(result)
        self.creates.append(body)
        self.item = {"id": ITEM, "displayName": body["displayName"], "properties": {"connectionId": CONNECTION}}
        self.definitions[ITEM] = body["definition"]
        return self.item

    @staticmethod
    def assert_result_requested(result):
        if not result:
            raise AssertionError("Long-running operation result must be requested.")


class CatalogTests(unittest.TestCase):
    def deploy(self, args, client):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            catalog.deploy(args, client)
        return output.getvalue()

    def test_preview_discovers_tables_without_creating(self):
        client = Client()
        output = self.deploy(arguments(), client)
        self.assertIn("ContainerAppSystemLogs", output)
        self.assertIn("Preview complete: mirror was not created. Rerun with --apply", output)
        self.assertNotIn("Success:", output)
        self.assertFalse(client.creates)

    def test_progress_is_printed_before_fabric_request_fails(self):
        class FailingClient(Client):
            def request(self, method, path, body=None):
                raise catalog.bootstrap.FabricError("Fabric unavailable")

        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Fabric unavailable"):
                catalog.deploy(arguments(), FailingClient())
        self.assertIn("Checking Fabric workspace...", output.getvalue())
        self.assertNotIn("Success:", output.getvalue())

    def test_apply_creates_and_verifies_full_root_scope(self):
        client = Client()
        output = self.deploy(arguments(apply=True), client)
        self.assertIn(f"Success: mirrored catalog created and verified: mirror ({ITEM})", output)
        self.assertEqual(len(client.creates), 1)
        part = client.creates[0]["definition"]["parts"][0]
        definition = json.loads(base64.b64decode(part["payload"]))
        self.assertEqual(definition["properties"]["source"]["typeProperties"], {
            "connectionId": CONNECTION, "scope": [],
        })
        self.assertNotIn("mountedTables", definition["properties"])
        self.assertIn(("GET", f"/workspaces/{WORKSPACE}/mirroredCatalogs/{ITEM}"), client.requests)

    def test_matching_catalog_is_verified_and_reused(self):
        client = Client({"id": ITEM, "displayName": "mirror", "properties": {"connectionId": CONNECTION}})
        client.definitions[ITEM] = catalog.catalog_definition(CONNECTION)
        output = self.deploy(arguments(apply=True), client)
        self.assertIn(f"Success: existing mirrored catalog verified: mirror ({ITEM})", output)
        self.assertFalse(client.creates)

    def test_created_catalog_must_have_expected_definition(self):
        class WrongDefinitionClient(Client):
            def mutate(self, method, path, body, result=False):
                result_body = super().mutate(method, path, body, result)
                if path.endswith("/getDefinition"):
                    return {"definition": catalog.catalog_definition(
                        "55555555-5555-4555-8555-555555555555"
                    )}
                return result_body

        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "could not be verified"):
                catalog.deploy(arguments(apply=True), WrongDefinitionClient())
        self.assertNotIn("Success:", output.getvalue())

    def test_existing_name_with_different_scope_is_rejected(self):
        client = Client({"id": ITEM, "displayName": "mirror", "properties": {"connectionId": CONNECTION}})
        client.definitions[ITEM] = catalog.catalog_definition("55555555-5555-4555-8555-555555555555")
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "different source or scope"):
            self.deploy(arguments(apply=True), client)
        self.assertFalse(client.creates)

    def test_wrong_source_or_empty_discovery_does_not_create(self):
        for client in (Client(source="different"), Client(tables=False)):
            with self.subTest(source=client.source, tables=client.tables):
                with self.assertRaises(catalog.bootstrap.FabricError):
                    self.deploy(arguments(apply=True), client)
                self.assertFalse(client.creates)

    def test_pagination_without_continuation_uri_is_followed(self):
        class Pages:
            def request(self, method, path):
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
                if query.get("continuationToken") == ["next"]:
                    return 200, {}, {"value": ["second"]}
                return 200, {}, {"value": ["first"], "continuationToken": "next"}

        self.assertEqual(catalog.list_pages(Pages(), "/connections?filter=x"), ["first", "second"])

    def test_identity_validation_rejects_another_service_principal(self):
        account = {
            "user": {"type": "servicePrincipal", "name": "other-app"},
            "tenantId": "tenant",
        }
        response = subprocess.CompletedProcess([], 0, stdout=json.dumps(account))
        with patch.object(catalog.shutil, "which", return_value="az"), \
                patch.object(catalog.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "expected service principal"):
                catalog.verify_identity("expected-app", "tenant")

    def test_signin_progress_is_printed_before_identity_check(self):
        with patch.object(sys, "argv", ["create-azmon-mirrored-catalog.py"]), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(catalog, "verify_identity", side_effect=catalog.bootstrap.FabricError("Sign-in failed")), \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(catalog.main(), 1)
        self.assertIn("Checking Azure CLI service principal sign-in...", output.getvalue())
        self.assertIn("Sign-in failed", error.getvalue())
        self.assertNotIn("Success:", output.getvalue())


if __name__ == "__main__":
    unittest.main()
