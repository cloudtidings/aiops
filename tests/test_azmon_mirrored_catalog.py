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
CAPACITY = "55555555-5555-4555-8555-555555555555"


def arguments(apply=False):
    return argparse.Namespace(
        workspace_id=WORKSPACE, connection_id=CONNECTION, source_workspace_id=SOURCE,
        name="mirror", apply=apply,
    )


class Client:
    def __init__(self, existing=None, source=SOURCE, tables=True, connections=None):
        self.item = existing
        self.source = source
        self.tables = tables
        self.workspace = {"id": WORKSPACE, "displayName": "AIops Workspace", "capacityId": CAPACITY}
        self.connection = connection(source=source)
        self.scopes = [{"fullyQualifiedScope": [], "isSelectable": "Selectable"}]
        self.discovery = [{"name": "ContainerAppSystemLogs"}] if tables else []
        self.connections = connections if connections is not None else [connection()]
        self.creates = []
        self.definitions = {}
        self.requests = []

    def request(self, method, path, body=None):
        path = path.replace(catalog.bootstrap.API_ROOT, "")
        self.requests.append((method, path))
        if path == f"/workspaces/{WORKSPACE}":
            payload = self.workspace
        elif path == f"/connections/{CONNECTION}":
            payload = self.connection
        elif path == "/connections":
            payload = {"value": self.connections}
        elif path == f"/workspaces/{WORKSPACE}/mirroredCatalogs":
            payload = {"value": [self.item] if self.item else []}
        elif path == f"/workspaces/{WORKSPACE}/mirroredCatalogs/{ITEM}":
            payload = self.item
        elif "/catalogmirroring/scopes?" in path:
            payload = {"value": self.scopes}
        elif "/catalogmirroring/tables?" in path:
            payload = {"value": self.discovery}
        else:
            raise AssertionError((method, path))
        return 200, {}, payload

    def mutate(self, method, path, body, result=False):
        if path.endswith("/getDefinition"):
            self.assert_result_requested(result)
            return {"definition": self.definitions[ITEM]}
        self.assert_result_requested(result)
        self.creates.append(body)
        source = json.loads(base64.b64decode(body["definition"]["parts"][0]["payload"]))["properties"]["source"]
        self.item = {"id": ITEM, "displayName": body["displayName"], "type": "MirroredCatalog",
                     "workspaceId": WORKSPACE, "properties": {"sourceType": source["type"], **source["typeProperties"]}}
        self.definitions[ITEM] = body["definition"]
        return self.item

    @staticmethod
    def assert_result_requested(result):
        if not result:
            raise AssertionError("Long-running operation result must be requested.")


def connection(connection_id=CONNECTION, source=SOURCE, credential="ServicePrincipal", role="Owner"):
    return {
        "id": connection_id, "displayName": "source-connection", "myRole": role,
        "connectionDetails": {"type": catalog.SOURCE_TYPE, "path": source + ";endpoint"},
        "credentialDetails": {"credentialType": credential},
    }


class CatalogTests(unittest.TestCase):
    def deploy(self, args, client):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            catalog.deploy(args, client)
        return output.getvalue()

    def aiops(self):
        args = arguments(apply=True)
        args.aiops, args.capacity_id, args.scope = True, CAPACITY, []
        client = Client()
        client.discovery = [
            {"name": "AppRequests", "fullyQualifiedScope": ["applications"]},
            {"name": "AppTraces", "fullyQualifiedScope": ["applications", "traces"]},
            {"name": "ContainerLogV2", "fullyQualifiedScope": ["containers"]},
            {"name": "OtherTable", "fullyQualifiedScope": ["containers"]},
        ]
        return args, client

    def test_aiops_cli_requires_explicit_targets_before_auth_and_previews_only_three_tables(self):
        _, client = self.aiops()
        argv = ["catalog", "--aiops", "--workspace-id", WORKSPACE, "--capacity-id", CAPACITY,
                "--tenant-id", WORKSPACE, "--app-id", ITEM, "--connection-id", CONNECTION,
                "--source-workspace-id", SOURCE, "--name", "mirror"]
        with patch.dict(os.environ, {"FABRIC_WORKSPACE_ID": SOURCE, "AZMON_CONNECTION_ID": ITEM,
                                     "AZURE_TENANT_ID": "invalid", "AZMON_CATALOG_NAME": "unapproved"}, clear=True), \
                patch.object(catalog, "verify_identity") as auth, \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                patch.object(catalog, "resolve_target", side_effect=AssertionError("legacy fallback")), \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as output:
            for index in range(2, len(argv), 2):
                with self.subTest(missing=argv[index]), patch.object(sys, "argv", argv[:index] + argv[index+2:]), \
                        self.assertRaises(SystemExit):
                    catalog.main()
            auth.assert_not_called()
            with patch.object(sys, "argv", argv):
                self.assertEqual(catalog.main(), 0)
            auth.assert_called_once_with(ITEM, WORKSPACE)
        self.assertIn("Preview complete", output.getvalue())
        self.assertEqual(output.getvalue().count('"tableName"'), 3)
        self.assertNotIn("OtherTable", output.getvalue())
        self.assertFalse(client.creates)

    def test_aiops_uses_discovered_namespaces_and_reuses_exact_binding(self):
        args, client = self.aiops()
        args.scope = ["selected", "logs"]
        client.scopes[0]["children"] = [{"fullyQualifiedScope": args.scope, "isSelectable": "Selectable"}]
        for row in client.discovery:
            row["fullyQualifiedScope"] = args.scope + row["fullyQualifiedScope"]
        self.deploy(args, client)
        self.assertTrue(any("scope=selected&scope=logs" in path for _, path in client.requests))
        part = client.creates[0]["definition"]["parts"][0]
        properties = json.loads(base64.b64decode(part["payload"]))["properties"]
        self.assertEqual(properties["source"]["typeProperties"], {"connectionId": CONNECTION, "scope": args.scope})
        self.assertEqual(properties["mountedTables"], [
            {"source": {"typeProperties": {"tableName": row["name"], "fullyQualifiedScope": row["fullyQualifiedScope"]}}}
            for row in client.discovery[:3]
        ])
        client.discovery.reverse()
        self.assertIn("existing mirrored catalog verified", self.deploy(args, client))
        self.assertEqual(len(client.creates), 1)

    def test_aiops_all_tables_uses_configured_workspace_and_reuses_root_binding(self):
        args, client = self.aiops()
        args.workspace_name, args.all_tables = "WKS-Observability", True
        client.workspace["displayName"] = args.workspace_name
        client.discovery = [{"name": "OtherTable"}]
        output = self.deploy(args, client)
        self.assertIn("root (all current and future tables)", output)
        properties = json.loads(base64.b64decode(client.creates[0]["definition"]["parts"][0]["payload"]))["properties"]
        self.assertEqual(properties["source"]["typeProperties"], {"connectionId": CONNECTION, "scope": []})
        self.assertNotIn("mountedTables", properties)
        client.discovery.append({"name": "FutureTable"})
        self.assertIn("existing mirrored catalog verified", self.deploy(args, client))
        self.assertEqual(len(client.creates), 1)
        client.definitions[ITEM] = catalog.catalog_definition(CONNECTION, [], [])
        with self.assertRaises(catalog.bootstrap.FabricError):
            self.deploy(args, client)
        self.assertEqual(len(client.creates), 1)

    def test_aiops_all_tables_rejects_wrong_workspace_name_id_and_capacity(self):
        args, client = self.aiops()
        args.workspace_name, args.all_tables = "WKS-Observability", True
        client.workspace["displayName"] = args.workspace_name
        for key, wrong in (("displayName", "Other Workspace"), ("id", ITEM), ("capacityId", ITEM)):
            with self.subTest(key=key), patch.dict(client.workspace, {key: wrong}), \
                    self.assertRaises(catalog.bootstrap.FabricError):
                self.deploy(args, client)
        self.assertFalse(client.creates)
        self.assertTrue(all(path == f"/workspaces/{WORKSPACE}" for _, path in client.requests))

    def test_aiops_all_tables_cli_previews_without_restricted_discovery(self):
        _, client = self.aiops()
        client.workspace["displayName"] = "WKS-Observability"
        client.discovery = [{"name": "OtherTable"}]
        argv = ["catalog", "--aiops", "--all-tables", "--workspace-name", "WKS-Observability",
                "--workspace-id", WORKSPACE, "--capacity-id", CAPACITY, "--tenant-id", WORKSPACE,
                "--app-id", ITEM, "--connection-id", CONNECTION, "--source-workspace-id", SOURCE,
                "--name", "mirror"]
        with patch.object(sys, "argv", argv), patch.dict(os.environ, {}, clear=True), \
                patch.object(catalog, "verify_identity"), \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                patch.object(catalog, "discover_aiops", side_effect=AssertionError("restricted discovery")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(catalog.main(), 0)
        self.assertIn("OtherTable", output.getvalue())
        self.assertIn("root (all current and future tables)", output.getvalue())
        self.assertIn("Preview complete", output.getvalue())
        self.assertFalse(client.creates)
        for extra in (["--scope", "selected"], ["--workspace-name", " "]):
            with self.subTest(extra=extra), patch.object(sys, "argv", argv + extra), \
                    patch.object(catalog, "verify_identity") as auth, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                catalog.main()
            auth.assert_not_called()

    def test_aiops_missing_ambiguous_or_invalid_discovery_never_creates(self):
        args, client = self.aiops()
        rows = client.discovery
        for discovery in (rows[1:], rows + [dict(rows[0], fullyQualifiedScope=["another"])],
                          rows + [dict(rows[0], name="apprequests")], [{"name": "AppRequests"}] + rows[1:],
                          [dict(rows[0], fullyQualifiedScope=[])] + rows[1:]):
            client.discovery = discovery
            with self.subTest(discovery=discovery), self.assertRaises(catalog.bootstrap.FabricError):
                self.deploy(args, client)
        client.discovery = rows
        for scopes in ([], client.scopes * 2, [dict(client.scopes[0], isSelectable="NotSelectable")]):
            client.scopes = scopes
            with self.subTest(scopes=scopes), self.assertRaises(catalog.bootstrap.FabricError):
                self.deploy(args, client)
        self.assertFalse(client.creates)

    def test_aiops_rejects_wrong_targets_and_broader_or_different_existing_bindings(self):
        args, client = self.aiops()
        for target, key in ((client.workspace, "id"), (client.workspace, "capacityId"),
                            (client.connection, "id"), (client.connection["connectionDetails"], "path")):
            with patch.dict(target, {key: ITEM}), self.assertRaises(catalog.bootstrap.FabricError):
                self.deploy(args, client)
        self.assertFalse(client.creates)
        self.deploy(args, client)
        for target, key in ((client.item, "workspaceId"), (client.item, "displayName"),
                            (client.item["properties"], "connectionId"), (client.item["properties"], "scope")):
            with patch.dict(target, {key: SOURCE}), self.assertRaises(catalog.bootstrap.FabricError):
                self.deploy(args, client)
        part = client.definitions[ITEM]["parts"][0]
        selected = json.loads(base64.b64decode(part["payload"]))["properties"]["mountedTables"]
        for conn, scope, mounted in ((CONNECTION, [], None), (CONNECTION, [], []),
                                     (CONNECTION, [], selected + [selected[0]]), (CONNECTION, [], selected[:1] * 3),
                                     (SOURCE, [], selected), (CONNECTION, ["another"], selected)):
            client.definitions[ITEM] = catalog.catalog_definition(conn, scope, mounted)
            with self.subTest(mounted=mounted), self.assertRaisesRegex(catalog.bootstrap.FabricError, "exact AIOps"):
                self.deploy(args, client)
        client.definitions[ITEM] = catalog.catalog_definition(CONNECTION, [], selected)
        client.discovery[0]["fullyQualifiedScope"] = ["changed"]
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "exact AIOps"):
            self.deploy(args, client)
        self.assertEqual(len(client.creates), 1)

    def test_aiops_rejects_broad_creation_readback_without_automatic_retry(self):
        args, client = self.aiops()
        with patch.object(catalog, "read_definition", return_value={"properties": {"source": {
                "type": catalog.SOURCE_TYPE, "typeProperties": {"connectionId": CONNECTION, "scope": []}}}}), \
                self.assertRaisesRegex(catalog.bootstrap.FabricError, "exact AIOps"):
            self.deploy(args, client)
        self.assertEqual(len(client.creates), 1)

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

    def test_workspace_lookup_uses_source_subscription_and_resource_group(self):
        response = subprocess.CompletedProcess([], 0, stdout=SOURCE + "\n")
        with patch.object(catalog.shutil, "which", return_value="az"), \
                patch.object(catalog.subprocess, "run", return_value=response) as run:
            self.assertEqual(catalog.resolve_source_workspace("other-law", "other-rg", "subscription"), SOURCE)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--workspace-name") + 1], "other-law")
        self.assertEqual(command[command.index("--resource-group") + 1], "other-rg")
        self.assertEqual(command[command.index("--subscription") + 1], "subscription")

    def test_connection_lookup_requires_one_visible_matching_service_principal(self):
        other = "55555555-5555-4555-8555-555555555555"
        candidates = [
            connection(other, source=other),
            connection(other, credential="OAuth2"),
            connection(other, role="PendingOwner"),
            connection(),
        ]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(catalog.find_connection(Client(connections=candidates), SOURCE), CONNECTION)
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "may not exist"):
            catalog.find_connection(Client(connections=candidates[:-1]), SOURCE)
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Multiple matching"):
            catalog.find_connection(Client(connections=[connection(), connection(other)]), SOURCE)

    def test_workspace_name_finds_connection_without_using_stale_id_environment(self):
        client = Client()
        argv = ["create-azmon-mirrored-catalog.py", "--log-analytics-workspace", "other-law",
                "--resource-group", "other-rg", "--subscription", "subscription",
                "--workspace-id", WORKSPACE, "--output-to-stderr"]
        stale = "55555555-5555-4555-8555-555555555555"
        with patch.object(sys, "argv", argv), \
                patch.dict(os.environ, {"AZMON_CONNECTION_ID": stale, "LOG_ANALYTICS_WORKSPACE_ID": stale}, clear=True), \
                patch.object(catalog, "verify_identity"), \
                patch.object(catalog, "resolve_source_workspace", return_value=SOURCE) as resolve, \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(catalog.main(), 0)
        resolve.assert_called_once_with("other-law", "other-rg", "subscription")
        self.assertIn(("GET", "/connections"), client.requests)
        self.assertIn(("GET", f"/connections/{CONNECTION}"), client.requests)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("Preview complete: azmon-other-law-mirrored-catalog was not created", error.getvalue())
        self.assertFalse(client.creates)

    def test_workspace_name_apply_creates_using_discovered_connection(self):
        client = Client()
        argv = ["create-azmon-mirrored-catalog.py", "--log-analytics-workspace", "other-law",
                "--resource-group", "other-rg", "--subscription", "subscription",
                "--workspace-id", WORKSPACE, "--apply"]
        with patch.object(sys, "argv", argv), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(catalog, "verify_identity"), \
                patch.object(catalog, "resolve_source_workspace", return_value=SOURCE), \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(catalog.main(), 0)
        self.assertIn(f"Success: mirrored catalog created and verified: azmon-other-law-mirrored-catalog ({ITEM})",
                      output.getvalue())
        definition = json.loads(base64.b64decode(client.creates[0]["definition"]["parts"][0]["payload"]))
        self.assertEqual(definition["properties"]["source"]["typeProperties"]["connectionId"], CONNECTION)

    def test_workspace_name_allows_explicit_connection_without_listing(self):
        client = Client(connections=[connection(), connection("55555555-5555-4555-8555-555555555555")])
        argv = ["create-azmon-mirrored-catalog.py", "--log-analytics-workspace", "other-law",
                "--resource-group", "rg", "--subscription", "sub",
                "--workspace-id", WORKSPACE, "--connection-id", CONNECTION]
        with patch.object(sys, "argv", argv), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(catalog, "verify_identity"), \
                patch.object(catalog, "resolve_source_workspace", return_value=SOURCE), \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(catalog.main(), 0)
        self.assertNotIn(("GET", "/connections"), client.requests)
        self.assertIn(("GET", f"/connections/{CONNECTION}"), client.requests)
        self.assertFalse(client.creates)

    def test_workspace_name_requires_name_resource_group_and_subscription(self):
        for name, resource_group, subscription in (
                (" ", "rg", "sub"), ("other-law", None, "sub"), ("other-law", "rg", None)):
            args = argparse.Namespace(log_analytics_workspace=name, resource_group=resource_group,
                                      subscription=subscription)
            with self.subTest(name=name, resource_group=resource_group, subscription=subscription):
                with self.assertRaises(catalog.bootstrap.FabricError):
                    catalog.resolve_target(args, Client())

    def test_workspace_name_rejects_mismatched_explicit_source_id(self):
        args = argparse.Namespace(
            log_analytics_workspace="other-law", resource_group="rg", subscription="sub",
            source_workspace_id="55555555-5555-4555-8555-555555555555", connection_id=None, name=None,
        )
        client = Client()
        with patch.object(catalog, "resolve_source_workspace", return_value=SOURCE), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "does not match"):
                catalog.resolve_target(args, client)
        self.assertFalse(client.requests)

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

    def test_output_to_stderr_reports_success_without_stdout(self):
        client = Client({"id": ITEM, "displayName": "mirror", "properties": {"connectionId": CONNECTION}})
        client.definitions[ITEM] = catalog.catalog_definition(CONNECTION)
        argv = ["create-azmon-mirrored-catalog.py", "--output-to-stderr",
                "--workspace-id", WORKSPACE, "--connection-id", CONNECTION,
                "--source-workspace-id", SOURCE, "--name", "mirror"]
        with patch.object(sys, "argv", argv), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(catalog, "verify_identity"), \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(catalog.main(), 0)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("Checking Azure CLI service principal sign-in...", error.getvalue())
        self.assertIn(f"Success: existing mirrored catalog verified: mirror ({ITEM})", error.getvalue())
        self.assertFalse(client.creates)

    def test_output_to_stderr_preserves_errors(self):
        with patch.object(sys, "argv", ["create-azmon-mirrored-catalog.py", "--output-to-stderr"]), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(catalog, "verify_identity", side_effect=catalog.bootstrap.FabricError("Sign-in failed")), \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(catalog.main(), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("Checking Azure CLI service principal sign-in...", error.getvalue())
        self.assertIn("Error: Sign-in failed", error.getvalue())
        self.assertNotIn("Success:", error.getvalue())


if __name__ == "__main__":
    unittest.main()
