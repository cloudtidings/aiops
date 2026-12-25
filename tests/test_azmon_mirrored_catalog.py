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
import urllib.error
import urllib.parse
from unittest.mock import Mock, patch


SPEC = importlib.util.spec_from_file_location(
    "azmon_catalog", Path(__file__).resolve().parents[1] / "scripts" / "create-azmon-mirrored-catalog.py"
)
catalog = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    SPEC.loader.exec_module(catalog)

WORKSPACE = "11111111-1111-4111-8111-111111111111"
CONNECTION = "22222222-2222-4222-8222-222222222222"
SOURCE = "33333333-3333-4333-8333-333333333333"
ITEM = "44444444-4444-4444-8444-444444444444"
CAPACITY = "55555555-5555-4555-8555-555555555555"
DATABASE = "66666666-6666-4666-8666-666666666666"
EVENTHOUSE = "77777777-7777-4777-8777-777777777777"
URI = "https://example.kusto.fabric.microsoft.com"
TARGET = {"workspaceId": WORKSPACE, "eventhouseId": EVENTHOUSE, "databaseItemId": DATABASE,
          "databaseName": "Telemetry", "queryServiceUri": URI}
SHORTCUTS = f"/workspaces/{WORKSPACE}/kqlDatabases/{DATABASE}/shortcuts"
SETUP_ARGS = ["catalog", "--aiops", "--all-tables", "--apply", "--auth-mode", "ServicePrincipal",
              "--workspace-id", WORKSPACE, "--capacity-id", CAPACITY, "--tenant-id", WORKSPACE,
              "--app-id", ITEM, "--connection-id", CONNECTION, "--source-workspace-id", SOURCE, "--name", "mirror"]
SP_ENV = {"AZMON_AUTH_MODE": "ServicePrincipal", "AZURE_TENANT_ID": CAPACITY, "AZURE_DEPLOYMENT_APP_ID": ITEM,
          "FABRIC_WORKSPACE_ID": WORKSPACE, "LOG_ANALYTICS_WORKSPACE_ID": SOURCE, "AZMON_CONNECTION_ID": CONNECTION}


def arguments(apply=False):
    return argparse.Namespace(
        workspace_id=WORKSPACE, connection_id=CONNECTION, source_workspace_id=SOURCE,
        name="mirror", apply=apply, auth_mode="ServicePrincipal",
    )


class Client(catalog.bootstrap.FabricClient):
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
        self.sleep = Mock()
        self.catalog_status = {"status": "Running"}
        self.mirrored = []

    def clock(self):
        return 30 * self.sleep.call_count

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
        elif path == f"/workspaces/{WORKSPACE}/mirroredCatalogs/{ITEM}/mirroringStatus":
            payload = self.catalog_status
        elif path == f"/workspaces/{WORKSPACE}/mirroredCatalogs/{ITEM}/tablesMirroringStatus":
            payload = {"value": self.mirrored}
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


def shortcut(name, enabled=False):
    return {
        "name": name, "enableQueryAcceleration": enabled,
        "target": {"type": "OneLake", "oneLake": {
            "workspaceId": WORKSPACE, "itemId": ITEM, "path": f"Tables/dbo/{name}",
        }},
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
        argv = ["catalog", "--aiops", "--auth-mode", "ServicePrincipal", "--workspace-id", WORKSPACE, "--capacity-id", CAPACITY,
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
        status = f"GET https://api.fabric.microsoft.com/v1/workspaces/{WORKSPACE}/mirroredCatalogs/{ITEM}/mirroringStatus"
        output = self.deploy(args, client)
        self.assertIn("root (all current and future tables)", output)
        self.assertIn(status, output)
        properties = json.loads(base64.b64decode(client.creates[0]["definition"]["parts"][0]["payload"]))["properties"]
        self.assertEqual(properties["source"]["typeProperties"], {"connectionId": CONNECTION, "scope": []})
        self.assertNotIn("mountedTables", properties)
        client.discovery.append({"name": "FutureTable"})
        reused = self.deploy(args, client)
        self.assertIn("existing mirrored catalog verified", reused)
        self.assertIn(status, reused)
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

    def test_eventhouse_target_must_match_the_bootstrapped_database_and_parent(self):
        client = Mock()
        database = {"id": DATABASE, "workspaceId": WORKSPACE, "displayName": "Telemetry",
                    "properties": {"queryServiceUri": URI, "parentEventhouseItemId": EVENTHOUSE,
                                   "databaseType": "ReadWrite"}}
        client.request.return_value = 200, {}, database
        for key, value in (("eventhouseId", ITEM), ("workspaceId", SOURCE), ("databaseItemId", ITEM),
                           ("databaseName", "Other"), ("queryServiceUri", "https://other.kusto.fabric.microsoft.com")):
            with self.subTest(key=key), self.assertRaises(catalog.bootstrap.FabricError):
                catalog.verify_eventhouse_target(client, WORKSPACE, {**TARGET, key: value})
        catalog.verify_eventhouse_target(client, WORKSPACE, TARGET)
        for kind in ("Shortcut", None):
            with patch.dict(database["properties"], databaseType=kind), self.assertRaises(catalog.bootstrap.FabricError):
                catalog.verify_eventhouse_target(client, WORKSPACE, TARGET)
        del database["properties"]["databaseType"]
        with self.assertRaises(catalog.bootstrap.FabricError):
            catalog.verify_eventhouse_target(client, WORKSPACE, TARGET)
        client.execute_schema_commands.assert_not_called()

    def test_catalog_apply_checks_acceleration_rights_before_creating_anything(self):
        args, client = self.aiops()
        args.all_tables = True
        args.eventhouse_target = Mock()
        args.eventhouse_target.read_text.return_value = json.dumps(TARGET)
        with patch.object(catalog, "verify_eventhouse_target"), \
                patch.object(catalog.bootstrap, "kusto_rows", return_value=[{"Role": "Database User"}]) as roles, \
                patch.object(catalog, "mirror_paths", return_value=({"Custom_CL": f"{ITEM}/Tables/dbo/Custom_CL"}, [])), \
                patch.object(catalog, "sync_eventhouse") as sync:
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Database Admin"):
                self.deploy(args, client)
            self.assertFalse(client.creates)
            sync.assert_not_called()
            roles.return_value = [{"Role": "Database Telemetry Admin"}]
            self.deploy(args, client)
            sync.assert_called_once_with(client, TARGET, {"Custom_CL": f"{ITEM}/Tables/dbo/Custom_CL"}, True)
            args.apply = False
            self.deploy(args, client)
            sync.assert_called_with(client, TARGET, {"Custom_CL": f"{ITEM}/Tables/dbo/Custom_CL"}, False)
            self.assertEqual(len(client.creates), 1)

    def test_onelake_pagination_stays_under_the_catalog_and_ignores_files(self):
        client = Mock()
        directory = f"{ITEM}/Tables/dbo"

        def page(name, token=None):
            response = io.StringIO(json.dumps({"paths": [
                {"name": name, "isDirectory": "true"}, {"name": f"{directory}/file"},
            ]}))
            response.headers = {"x-ms-continuation": token}
            return response

        client.opener.open.side_effect = [page(f"{directory}/AppRequests", "next+page"),
                                          page(f"{directory}/Custom_CL"), page("other/Tables/dbo/Unexpected")]
        with patch.object(catalog.bootstrap, "azure_cli_token", return_value="test"):
            self.assertEqual(catalog.onelake_directories(client, WORKSPACE, directory), {"AppRequests", "Custom_CL"})
            request = client.opener.open.call_args.args[0]
            url = urllib.parse.urlsplit(request.full_url)
            self.assertEqual((url.hostname, url.path), ("onelake.dfs.fabric.microsoft.com", f"/{WORKSPACE}"))
            self.assertEqual(urllib.parse.parse_qs(url.query), {
                "resource": ["filesystem"], "directory": [directory], "recursive": ["false"],
                "continuation": ["next+page"],
            })
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "outside"):
                catalog.onelake_directories(client, WORKSPACE, directory)

    def test_root_mirror_waits_for_every_table_and_checks_real_onelake_paths(self):
        client = Mock()
        client.clock.return_value = 0
        client.request.return_value = 200, {}, {"status": "Running"}
        names = ["AppRequests", "Custom_CL"]
        expected = [{"name": name} for name in names]
        running = [dict(row, status="Running", schemaName="dbo") for row in expected]
        with patch.object(client, "list_all", side_effect=[expected, running[:1], expected, running]), \
                patch.object(catalog, "onelake_directories", side_effect=[["dbo"], names]):
            paths, pending = catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=True)
        client.sleep.assert_called_once()
        self.assertEqual(pending, [])
        self.assertEqual(paths, {name: f"{ITEM}/Tables/dbo/{name}" for name in names})
        for statuses in ([], running[:1], running + [dict(running[0], name="Other")],
                         [running[0], dict(running[1], status="Failed")]):
            with self.subTest(statuses=statuses), patch.object(client, "list_all", side_effect=[expected, statuses]), \
                    self.assertRaises(catalog.bootstrap.FabricError):
                catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=False)
        with patch.object(client, "list_all", side_effect=[expected, running]), \
                patch.object(catalog, "onelake_directories", side_effect=[["dbo"], names[:1]]), \
                self.assertRaises(catalog.bootstrap.FabricError):
            catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=False)
        client.execute_schema_commands.assert_not_called()

    def test_setup_waits_for_first_sync_then_reuses_the_created_catalog(self):
        client = Client()
        client.catalog_status = {"status": "Stopped", "lastSyncDateTime": None}
        argv = SETUP_ARGS + ["--eventhouse-target", "target.json", "--setup-attempt"]
        with patch.dict(os.environ, {}, clear=True), patch.object(catalog, "verify_identity"), \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                patch.object(Path, "read_text", return_value=json.dumps(TARGET)), \
                patch.object(catalog, "verify_eventhouse_target"), \
                patch.object(catalog.bootstrap, "has_database_admin", return_value=True), \
                patch.object(catalog, "onelake_directories", side_effect=[["dbo"], ["ContainerAppSystemLogs"]]) as dirs, \
                patch.object(catalog, "sync_eventhouse") as sync, \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            for attempt in ("initial", "final"):
                with patch.object(sys, "argv", argv + [attempt]):
                    self.assertEqual(catalog.main(), 4, err.getvalue())
            client.sleep.assert_called_once_with(30)
            self.assertEqual(sum(path.endswith("/mirroringStatus") for _, path in client.requests), 3)
            self.assertFalse(any(path.endswith("/tablesMirroringStatus") for _, path in client.requests))
            self.assertIn("first sync", err.getvalue())
            self.assertNotIn("registered and verified", out.getvalue())
            dirs.assert_not_called()
            sync.assert_not_called()

            client.catalog_status = {"status": "Running"}
            client.mirrored = [dict(client.discovery[0], status="Running", schemaName="dbo")]
            with patch.object(sys, "argv", argv + ["final"]):
                self.assertEqual(catalog.main(), 0, err.getvalue())
            self.assertEqual(len(client.creates), 1)
            sync.assert_called_once_with(client, TARGET, {"ContainerAppSystemLogs": f"{ITEM}/Tables/dbo/ContainerAppSystemLogs"}, True)

    def test_standalone_first_sync_wait_is_bounded_and_preview_never_sleeps(self):
        for apply in (False, True):
            client = Client()
            client.catalog_status = {"status": "Stopped"}
            with self.subTest(apply=apply), contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaisesRegex(catalog.bootstrap.FabricError, "first sync"):
                catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=apply)
            self.assertEqual(client.clock(), 900 if apply else 0)
            self.assertTrue(all(path.endswith("/mirroringStatus") for _, path in client.requests))

    def test_failed_or_previously_synced_catalog_is_not_treated_as_startup(self):
        for status, detail in (
            ({"status": "Stopped", "lastSyncDateTime": "2026-03-19T02:12:58Z"}, "Stopped"),
            ({"status": "Failed", "error": {"errorCode": "InvalidInput", "message": "private detail"}}, "InvalidInput"),
            ({"status": "Stopped", "error": {"errorCode": "AccessDenied"}}, "AccessDenied"),
            ({"status": "Running", "error": {"errorCode": "private detail"}}, "UnknownError"),
            ({}, "status"),
        ):
            client = Client()
            client.catalog_status = status
            with self.subTest(status=status), self.assertRaisesRegex(catalog.bootstrap.FabricError, detail) as error:
                catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=True, setup_attempt="initial")
            self.assertNotIn("private detail", str(error.exception))
            client.sleep.assert_not_called()

    def test_setup_registers_ready_tables_and_rescans_the_entire_source_on_reuse(self):
        client = Client()
        names = ["AzureActivity", "Custom_CL", "KubeEvents"]
        client.discovery = [{"name": name} for name in names]
        client.mirrored = [dict(row, status="Running", schemaName="dbo") for row in client.discovery[:2]]
        client.mirrored[1]["status"] = "Stopped"
        argv = SETUP_ARGS + ["--eventhouse-target", "target.json", "--setup-attempt"]
        with patch.dict(os.environ, {}, clear=True), patch.object(catalog, "verify_identity"), \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                patch.object(Path, "read_text", return_value=json.dumps(TARGET)), \
                patch.object(catalog, "verify_eventhouse_target"), \
                patch.object(catalog.bootstrap, "has_database_admin", return_value=True), \
                patch.object(catalog, "onelake_directories",
                             side_effect=[["dbo"], names[:2], ["dbo"], names + ["NewSource_CL"]]), \
                patch.object(catalog, "sync_eventhouse") as sync, \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            with patch.object(sys, "argv", argv + ["initial"]):
                self.assertEqual(catalog.main(), 4, err.getvalue())
            client.sleep.assert_called_once_with(30)
            sync.assert_called_once_with(client, TARGET, {"AzureActivity": f"{ITEM}/Tables/dbo/AzureActivity"}, True)
            self.assertIn("1 of 3", out.getvalue())
            self.assertIn("Custom_CL, KubeEvents", err.getvalue())

            names.append("NewSource_CL")
            client.discovery.append({"name": names[-1]})
            client.mirrored = [dict(row, status="Running", schemaName="dbo") for row in client.discovery]
            with patch.object(sys, "argv", argv + ["final"]):
                self.assertEqual(catalog.main(), 0, err.getvalue())
            sync.assert_called_with(client, TARGET, {name: f"{ITEM}/Tables/dbo/{name}" for name in names}, True)
            self.assertIn("4 of 4", out.getvalue())
            self.assertEqual(len(client.creates), 1)

    def test_final_setup_defers_missing_status_but_not_errors_or_unexpected_tables(self):
        client = Client()
        client.discovery = [{"name": "AzureActivity"}]
        running = {"name": "AzureActivity", "status": "Running", "schemaName": "dbo"}
        with patch.object(catalog, "onelake_directories") as directories:
            paths, pending = catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=True, setup_attempt="final")
            self.assertEqual((paths, pending), ({}, ["AzureActivity"]))
            for row in (dict(running, status="Failed"), dict(running, error={"errorCode": "AccessDenied"}),
                        dict(running, status="Stopped", lastUpdateDateTime="2026-03-19T02:12:58Z"),
                        dict(running, schemaName="../dbo"), dict(running, name="Unexpected")):
                client.mirrored = [row]
                with self.subTest(row=row), self.assertRaises(catalog.bootstrap.FabricError):
                    catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=True, setup_attempt="final")
        client.sleep.assert_not_called()
        directories.assert_not_called()

    def test_setup_retries_empty_running_catalog_but_rejects_failed_catalog(self):
        client = Mock()
        client.clock.return_value = 0
        client.request.return_value = 200, {}, {"status": "Running"}
        client.list_all.return_value = []
        for attempt in ("initial", "final"):
            with self.subTest(attempt=attempt), self.assertRaises(catalog.EmptyRootDiscovery):
                catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=True, setup_attempt=attempt)
        client.sleep.assert_called_once_with(30)
        client.request.return_value = 200, {}, {"status": "Failed"}
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "not running"):
            catalog.mirror_paths(client, WORKSPACE, CONNECTION, ITEM, apply=True, setup_attempt="final")

    def test_shortcuts_preview_enable_verify_reuse_and_create_missing_future_table(self):
        client = Mock()
        paths = {name: f"{ITEM}/Tables/dbo/{name}" for name in ("AppRequests", "Custom_CL")}
        external, accelerated, probes = set(paths), {"AppRequests"}, []

        def shortcuts(path):
            self.assertEqual(path, SHORTCUTS)
            return [shortcut(name, name in accelerated) for name in external]

        def create(method, path, body, **_kwargs):
            self.assertEqual((method, path, body["name"]), ("POST", SHORTCUTS, "Future_CL"))
            external.add("Future_CL")
            accelerated.add("Future_CL")
            return shortcut("Future_CL", True)

        def execute(uri, database, commands):
            self.assertEqual((uri, database), (URI, "Telemetry"))
            command, = commands
            self.assertTrue(command.startswith(".alter external table ['Custom_CL'] policy query_acceleration '"))
            self.assertTrue(json.loads(command.split("policy query_acceleration '")[1][:-1])["IsEnabled"])
            accelerated.add("Custom_CL")

        def rows(_client, uri, database, command, mgmt=False):
            self.assertEqual((uri, database), (URI, "Telemetry"))
            if command.startswith(".show databases entities"):
                return [{"EntityName": "OTELTraces", "EntityType": "Table"}]
            if command.startswith(".show external tables details"):
                return [{"TableName": name, "QueryAccelerationPolicy": '{"IsEnabled":true}'} for name in accelerated]
            if command.startswith(".show external tables"):
                return [{"TableName": name, "TableType": "Delta", "Properties": "{}"} for name in external]
            self.assertFalse(mgmt)
            self.assertIn("| take 1 | count", command)
            probes.append(command.split("'")[1])
            return [{"Count": 0 if "Custom_CL" in command else 1}]

        client.list_all.side_effect = shortcuts
        client.execute_schema_commands.side_effect = execute
        client.mutate.side_effect = create
        client.request.return_value = 200, {}, shortcut("Future_CL", True)
        with patch.object(catalog.bootstrap, "kusto_rows", side_effect=rows), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            catalog.sync_eventhouse(client, TARGET, paths, apply=False)
            client.execute_schema_commands.assert_not_called()
            self.assertIn("Custom_CL", out.getvalue())
            catalog.sync_eventhouse(client, TARGET, paths, apply=True)
            self.assertEqual(set(probes), set(paths))
            self.assertEqual(accelerated, set(paths))
            self.assertIn("no-data", out.getvalue())
            client.execute_schema_commands.reset_mock()
            catalog.sync_eventhouse(client, TARGET, paths, apply=True)
            paths["Future_CL"] = f"{ITEM}/Tables/dbo/Future_CL"
            catalog.sync_eventhouse(client, TARGET, paths)
            self.assertIn("Future_CL | " + paths["Future_CL"] + " | create", out.getvalue())
            client.mutate.assert_not_called()
            catalog.sync_eventhouse(client, TARGET, paths, apply=True)
            catalog.sync_eventhouse(client, TARGET, paths, apply=True)
            self.assertEqual(probes.count("Future_CL"), 2)
            client.mutate.assert_called_once()
            client.request.assert_called_once_with("GET", SHORTCUTS + "/Future_CL")
            client.execute_schema_commands.assert_not_called()

    def test_plain_impersonated_table_warns_without_blocking_other_shortcuts_or_counting_as_verified(self):
        args, source = self.aiops()
        args.all_tables = True
        args.eventhouse_target = Mock()
        args.eventhouse_target.read_text.return_value = json.dumps(TARGET)
        client = Mock()
        ready = shortcut("Heartbeat", True)
        client.request.side_effect = [(200, {}, source.workspace), (200, {}, source.connection), (200, {}, ready)]
        client.list_all.side_effect = [[], [ready]]
        paths = {name: f"{ITEM}/Tables/dbo/{name}" for name in ("AKSAudit", "Heartbeat")}
        plain = {"TableName": "AKSAudit", "TableType": "Delta", "ConnectionStrings": [
            f"abfss://{WORKSPACE}@onelake.dfs.fabric.microsoft.com/{paths['AKSAudit']};impersonate"
        ]}
        rows = [
            [{"Role": "DatabaseAdmin"}], [], [plain], [],
            [], [plain, {"TableName": "Heartbeat", "TableType": "Delta"}],
            [{"TableName": "Heartbeat", "QueryAccelerationPolicy": {"IsEnabled": True}}], [{"Count": 1}],
        ]
        with patch.object(catalog, "verify_eventhouse_target"), patch.object(catalog, "ensure_catalog", return_value=ITEM), \
                patch.object(catalog, "mirror_paths", return_value=(paths, [])), \
                patch.object(catalog.bootstrap, "kusto_rows", side_effect=rows) as read, \
                contextlib.redirect_stderr(io.StringIO()) as warnings:
            output = self.deploy(args, client)
        self.assertIn("Warning:", warnings.getvalue())
        self.assertIn("AKSAudit", warnings.getvalue())
        self.assertIn("verified 1 of 2", output)
        self.assertIn("external_table('Heartbeat')", read.call_args.args[3])
        client.mutate.assert_called_once()
        self.assertEqual(client.mutate.call_args.args[2]["name"], "Heartbeat")
        client.execute_schema_commands.assert_not_called()

    def test_shortcut_creation_waits_for_completion_and_reads_back_exact_discovered_source(self):
        def response(status, payload, headers=None):
            result = io.BytesIO(json.dumps(payload).encode())
            result.status, result.headers = status, headers or {}
            return result

        api = catalog.bootstrap.API_ROOT
        path = "Tables/operations/Heartbeat"
        paths = {"Heartbeat": f"{ITEM}/{path}"}
        ready = shortcut("Heartbeat", True)
        ready["target"]["oneLake"]["path"] = "/" + path
        for status in (201, 202):
            client = catalog.bootstrap.FabricClient(token_provider=lambda: "test", opener=Mock(), sleep=Mock(),
                                                    request_headers=catalog.azmon.SKILL_HEADER)
            replies = [response(200, {"value": []})]
            expected = [("GET", SHORTCUTS), ("POST", SHORTCUTS)]
            if status == 201:
                replies.append(response(201, ready))
            else:
                replies.extend([
                    response(202, {}, {"x-ms-operation-id": SOURCE, "Retry-After": "1"}),
                    response(200, {"status": "Running"}), response(200, {"status": "Succeeded"}),
                    urllib.error.HTTPError(api + SHORTCUTS + "/Heartbeat", 404, "Not found", {},
                                           io.BytesIO(b'{"errorCode":"TableShortcutNotFound"}')),
                ])
                expected.extend([("GET", f"/operations/{SOURCE}")] * 2 + [("GET", SHORTCUTS + "/Heartbeat")])
            replies.extend([response(200, ready), response(200, {"value": [ready]})])
            client.opener.open.side_effect = replies
            rows = [[], [], [], [], [{"TableName": "Heartbeat", "TableType": "Delta"}],
                    [{"TableName": "Heartbeat", "QueryAccelerationPolicy": {"IsEnabled": True}}], [{"Count": 0}]]
            with self.subTest(status=status), contextlib.redirect_stdout(io.StringIO()) as out, \
                    patch.object(catalog.bootstrap, "kusto_rows", side_effect=rows):
                catalog.sync_eventhouse(client, TARGET, paths, apply=True)
                requests = [call.args[0] for call in client.opener.open.call_args_list]
                self.assertEqual([(r.method, r.full_url.removeprefix(api)) for r in requests],
                                 expected + [("GET", SHORTCUTS + "/Heartbeat"), ("GET", SHORTCUTS)])
                self.assertTrue(all(r.get_header("X-ms-fabric-skill") == "azmon-mirroredcatalogs-operations-cli"
                                    for r in requests))
                self.assertEqual(json.loads(requests[1].data), {
                    "name": "Heartbeat", "enableQueryAcceleration": True,
                    "target": {"oneLake": {"workspaceId": WORKSPACE, "itemId": ITEM, "path": path}},
                })
                self.assertIn("Heartbeat: acceleration enabled, no-data", out.getvalue())

    def test_shortcut_creation_rejects_wrong_or_unaccelerated_readback_before_next_write(self):
        paths = {name: f"{ITEM}/Tables/dbo/{name}" for name in ("Heartbeat", "Syslog")}
        wrong = shortcut("Heartbeat", True)
        wrong["target"]["oneLake"]["itemId"] = SOURCE
        for item in (wrong, shortcut("Syslog", True), shortcut("Heartbeat"), {}):
            client = Mock()
            client.list_all.return_value = []
            client.request.return_value = 200, {}, item
            with self.subTest(item=item), patch.object(catalog.bootstrap, "kusto_rows", side_effect=[[], [], []]), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(catalog.bootstrap.FabricError, "Heartbeat"):
                catalog.sync_eventhouse(client, TARGET, paths, apply=True)
            client.mutate.assert_called_once()
            client.execute_schema_commands.assert_not_called()

    def test_concurrent_name_reservation_requires_an_exact_accelerated_shortcut(self):
        path = f"{ITEM}/Tables/dbo/Heartbeat"
        ready = shortcut("Heartbeat", True)
        client = catalog.bootstrap.FabricClient(sleep=Mock())
        conflict = {"status": "Failed", "error": {"errorCode": "FailureToReserveTableShortcutName"}}
        client.request = Mock(side_effect=[
            (202, {"x-ms-operation-id": SOURCE}, {}), (200, {}, conflict), (200, {}, ready),
            (202, {"x-ms-operation-id": SOURCE}, {}), (200, {}, conflict), (200, {}, shortcut("Heartbeat")),
            (200, {}, ready),
        ])
        with contextlib.redirect_stdout(io.StringIO()):
            catalog.create_shortcut(client, TARGET, "Heartbeat", path)
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Heartbeat"):
                catalog.create_shortcut(client, TARGET, "Heartbeat", path)
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Unexpected Fabric HTTP 200"):
                catalog.create_shortcut(client, TARGET, "Heartbeat", path)

    def test_missing_operation_after_acceptance_checks_the_shortcut_without_replaying_creation(self):
        path = f"{ITEM}/Tables/dbo/Heartbeat"
        for enabled in (True, False):
            client = catalog.bootstrap.FabricClient(sleep=Mock())
            client.request = Mock(side_effect=[
                (202, {"x-ms-operation-id": SOURCE}, {}),
                catalog.bootstrap.FabricOperationNotFound("Operation status not found", error_code="NotFound"),
                (200, {}, shortcut("Heartbeat", enabled)),
            ])
            with self.subTest(enabled=enabled), contextlib.redirect_stdout(io.StringIO()):
                if enabled:
                    catalog.create_shortcut(client, TARGET, "Heartbeat", path)
                else:
                    with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Heartbeat"):
                        catalog.create_shortcut(client, TARGET, "Heartbeat", path)
                self.assertEqual([call.args[:2] for call in client.request.call_args_list], [
                    ("POST", SHORTCUTS), ("GET", f"{catalog.bootstrap.API_ROOT}/operations/{SOURCE}"),
                    ("GET", SHORTCUTS + "/Heartbeat"),
                ])

    def test_new_shortcut_must_also_be_registered_and_accelerated_in_kusto(self):
        client = Mock()
        ready = shortcut("Heartbeat", True)
        client.request.return_value = 200, {}, ready
        for tables in ([], [{"TableName": "Heartbeat", "TableType": "Delta"}]):
            client.list_all.side_effect = [[], [ready]]
            with self.subTest(tables=tables), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(catalog.bootstrap, "kusto_rows", side_effect=[[], [], [], [], tables, []]), \
                    self.assertRaisesRegex(catalog.bootstrap.FabricError, "Heartbeat"):
                catalog.sync_eventhouse(client, TARGET, {"Heartbeat": f"{ITEM}/Tables/dbo/Heartbeat"}, apply=True)
        client.execute_schema_commands.assert_not_called()

    def test_failed_shortcut_operation_stops_batch_and_retry_only_creates_remaining_table(self):
        paths = {name: f"{ITEM}/Tables/dbo/{name}" for name in ("Heartbeat", "Syslog")}
        first, second = (shortcut(name, True) for name in paths)
        client = catalog.bootstrap.FabricClient(sleep=Mock())
        client.list_all = Mock(side_effect=[[], [first], [first, second]])
        client.request = Mock(side_effect=[
            (201, {}, first), (200, {}, first),
            (202, {"x-ms-operation-id": SOURCE}, {}),
            (200, {}, {"status": "Failed", "error": {"errorCode": "FailureToCreateOnelakeShortcut", "message": "private"}}),
            (201, {}, second), (200, {}, second),
        ])
        tables = [{"TableName": name, "TableType": "Delta"} for name in paths]
        policies = [dict(row, QueryAccelerationPolicy={"IsEnabled": True}) for row in tables]
        rows = [[], [], [], [], tables[:1], policies[:1], [], tables, policies, [{"Count": 1}], [{"Count": 1}]]
        with patch.object(catalog.bootstrap, "kusto_rows", side_effect=rows), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Syslog") as failure:
                catalog.sync_eventhouse(client, TARGET, paths, apply=True)
            self.assertIn("FailureToCreateOnelakeShortcut", str(failure.exception))
            self.assertNotIn("private", str(failure.exception))
            catalog.sync_eventhouse(client, TARGET, paths, apply=True)
        self.assertEqual([call.args[2]["name"] for call in client.request.call_args_list if call.args[0] == "POST"],
                         ["Heartbeat", "Syslog", "Syslog"])

    def test_shortcut_must_match_catalog_workspace_path_and_acceleration_state(self):
        client = Mock()
        paths = {"AKSAudit": f"{ITEM}/Tables/dbo/AKSAudit"}
        table = {"TableName": "AKSAudit", "TableType": "Delta", "ConnectionStrings": [
            f"abfss://{WORKSPACE}@onelake.dfs.fabric.microsoft.com/{paths['AKSAudit']};impersonate"
        ]}
        for change in ({"itemId": SOURCE}, {"workspaceId": SOURCE}, {"path": "Tables/other/AKSAudit"}, {}):
            item = shortcut("AKSAudit", enabled=not change)
            item["target"]["oneLake"].update(change)
            client.list_all.return_value = [item]
            with self.subTest(change=change), patch.object(catalog.bootstrap, "kusto_rows", side_effect=[[], [table], []]), \
                    self.assertRaisesRegex(catalog.bootstrap.FabricError, "AKSAudit"):
                catalog.sync_eventhouse(client, TARGET, paths, apply=True)
        client.execute_schema_commands.assert_not_called()
        client.mutate.assert_not_called()

    def test_conflicting_entities_or_unverified_sources_stop_before_any_writes(self):
        paths = {name: f"{ITEM}/Tables/dbo/{name}" for name in ("AppRequests", "Existing")}
        client = Mock()
        client.list_all.return_value = []
        other = f"abfss://{WORKSPACE}@onelake.dfs.fabric.microsoft.com/{SOURCE}/Tables/dbo/Existing;impersonate"
        for kind, props in (("Table", None), ("Function", None), ("ExternalTable", {}),
                            ("ExternalTable", {"StorageConnectionStrings": [other]})):
            def read(_client, uri, database, command, mgmt=False):
                if command.startswith(".show databases entities"):
                    return [{"EntityName": "Existing", "EntityType": kind}]
                if props is not None and command.startswith(".show external tables") and "details" not in command:
                    return [{"TableName": "Existing", "TableType": "Delta", "Properties": json.dumps(props)}]
                return []

            with self.subTest(kind=kind, props=props), patch.object(catalog.bootstrap, "kusto_rows", side_effect=read), \
                    self.assertRaisesRegex(catalog.bootstrap.FabricError, "Existing"):
                catalog.sync_eventhouse(client, TARGET, paths, apply=True)
        client.execute_schema_commands.assert_not_called()
        client.mutate.assert_not_called()

    def test_external_table_readback_checks_the_dynamic_connection_strings(self):
        client = Mock()
        client.list_all.return_value = []
        path = f"{ITEM}/Tables/dbo/AppRequests"
        location = f"abfss://{WORKSPACE}@onelake.dfs.fabric.microsoft.com/{path};impersonate"
        https = f"https://onelake.dfs.fabric.microsoft.com/{WORKSPACE}/{path};impersonate"
        other = location.replace(ITEM, SOURCE)
        table = {"TableName": "AppRequests", "TableType": "Delta", "Properties": "{}"}
        policy = {"TableName": "AppRequests", "QueryAccelerationPolicy": '{"IsEnabled":true}'}

        def read(_client, uri, database, command, mgmt=False):
            if command.startswith(".show databases entities"):
                return [{"EntityName": "AppRequests", "EntityType": "ExternalTable"}]
            if command.startswith(".show external tables details"):
                return [policy]
            if command.startswith(".show external tables"):
                return [table]
            return [{"Count": 1}]

        with patch.object(catalog.bootstrap, "kusto_rows", side_effect=read), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            for value in ([location], json.dumps([https])):
                with self.subTest(value=value), patch.dict(table, ConnectionStrings=value):
                    skipped = catalog.sync_eventhouse(client, TARGET, {"AppRequests": path}, apply=True)
                    self.assertEqual(skipped, {"AppRequests"}, "a policy alone does not prove a KQL shortcut exists")
            table["Properties"] = json.dumps({"StorageConnectionStrings": [location]})
            for value in ([other], [location, other], [location.removesuffix(";impersonate")], "not-json"):
                with self.subTest(value=value), patch.dict(table, ConnectionStrings=value), \
                        self.assertRaisesRegex(catalog.bootstrap.FabricError, "AppRequests"):
                    catalog.sync_eventhouse(client, TARGET, {"AppRequests": path}, apply=True)
        client.execute_schema_commands.assert_not_called()

    def test_aiops_all_tables_cli_previews_without_restricted_discovery(self):
        _, client = self.aiops()
        client.workspace["displayName"] = "WKS-Observability"
        client.discovery = [{"name": "OtherTable"}]
        argv = ["catalog", "--aiops", "--auth-mode", "ServicePrincipal", "--all-tables", "--workspace-name", "WKS-Observability",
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
        self.assertNotIn("/mirroringStatus", output)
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

    def test_root_discovery_retries_an_empty_list_before_creating(self):
        args, client = self.aiops()
        args.all_tables = True
        client.discovery.clear()
        client.sleep.side_effect = lambda _: client.discovery.append({"name": "AppTraces"})
        output = self.deploy(args, client)
        self.assertIn("AppTraces", output)
        client.sleep.assert_called_once()
        self.assertEqual(len(client.creates), 1)

    def test_empty_root_explains_streaming_requirement_without_creating(self):
        for apply in (False, True):
            with self.subTest(apply=apply):
                client = Client(tables=False)
                with self.assertRaisesRegex(catalog.bootstrap.FabricError, "recent streaming data") as error:
                    self.deploy(arguments(apply=apply), client)
                self.assertIn("connection identity has Reader", str(error.exception))
                self.assertEqual(client.sleep.call_count, 1 if apply else 0)
                self.assertFalse(client.creates)

    def test_setup_defers_only_empty_discovery_and_checks_once_on_the_final_attempt(self):
        argv = SETUP_ARGS
        client = Client(tables=False)
        with patch.object(catalog, "verify_identity"), patch.dict(os.environ, {}, clear=True), \
                patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as error:
            with patch.object(sys, "argv", argv + ["--setup-attempt", "initial"]):
                self.assertEqual(catalog.main(), 3)
            with patch.object(sys, "argv", argv + ["--setup-attempt", "final"]):
                self.assertEqual(catalog.main(), 3)
                client.sleep.assert_called_once_with(30)
                self.assertEqual(sum("/catalogmirroring/tables?" in path for _, path in client.requests), 3)
                self.assertIn("no catalog was created", error.getvalue())
                self.assertNotIn("/mirroringStatus", output.getvalue() + error.getvalue())
                self.assertNotIn("Error:", error.getvalue())
                client.discovery = [{}]
                self.assertEqual(catalog.main(), 1)
                self.assertFalse(client.creates)
                client.discovery = [{"name": "AppTraces"}]
                self.assertEqual(catalog.main(), 0)
                self.assertEqual(len(client.creates), 1)

    def test_wrong_source_or_malformed_discovery_is_not_retried(self):
        malformed = Client()
        malformed.discovery.append({})
        for client in (Client(source="different"), malformed):
            with self.subTest(source=client.source):
                with self.assertRaises(catalog.bootstrap.FabricError):
                    self.deploy(arguments(apply=True), client)
                client.sleep.assert_not_called()
                self.assertFalse(client.creates)

    def test_discovery_pagination_preserves_source_and_root_scope(self):
        client = Client()
        path = f"/workspaces/{WORKSPACE}/catalogmirroring/tables"
        client.request = Mock(side_effect=[
            (200, {}, {"value": [{"name": "First"}], "continuationToken": "a+/="}),
            (200, {}, {"value": [{"name": "Second"}],
                       "continuationUri": catalog.bootstrap.API_ROOT + path + "?continuationToken=b%2B%2F%3D"}),
            (200, {}, {"value": [{"name": "Third"}]}),
        ])
        rows = catalog.root_tables(client, f"/workspaces/{WORKSPACE}", CONNECTION)
        self.assertEqual([row["name"] for row in rows], ["First", "Second", "Third"])
        for call, token in zip(client.request.call_args_list[1:], ("a+/=", "b+/="), strict=True):
            query = urllib.parse.urlsplit(call.args[1]).query
            self.assertEqual(urllib.parse.parse_qs(query, keep_blank_values=True), {
                "connectionId": [CONNECTION], "scope": [""], "continuationToken": [token],
            })

    def test_incomplete_catalog_listing_is_not_permission_to_create(self):
        class IncompleteList(Client):
            def request(self, method, path, body=None):
                if path.endswith("/mirroredCatalogs"):
                    return 202, {}, {"value": []}
                return super().request(method, path, body)

        client = IncompleteList()
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "invalid list"):
            self.deploy(arguments(apply=True), client)
        self.assertFalse(client.creates)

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
            self.assertEqual(catalog.find_connection(Client(connections=candidates), SOURCE, "ServicePrincipal"), CONNECTION)
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "may not exist"):
            catalog.find_connection(Client(connections=candidates[:-1]), SOURCE, "ServicePrincipal")
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "Multiple matching"):
            catalog.find_connection(Client(connections=[connection(), connection(other)]), SOURCE, "ServicePrincipal")

    def test_default_workspace_mode_uses_the_user_and_only_the_matching_connection(self):
        args, client = self.aiops()
        client.workspace["workspaceIdentity"] = {"applicationId": ITEM, "servicePrincipalId": DATABASE}
        client.connection = connection(credential="WorkspaceIdentity", role="User")
        client.connections = [connection(DATABASE), client.connection, connection(ITEM, credential="OAuth2")]
        argv = ["catalog", "--aiops", "--workspace-id", WORKSPACE,
                "--capacity-id", CAPACITY, "--tenant-id", SOURCE, "--connection-id", CONNECTION,
                "--source-workspace-id", SOURCE, "--name", "mirror", "--apply"]
        with patch.dict(os.environ, {"AZURE_CONFIG_DIR": "user", "FABRIC_SP_PROFILE": "unused-sp"}, clear=True), \
                patch.object(sys, "argv", argv), patch.object(catalog.bootstrap, "FabricClient", return_value=client), \
                patch.object(catalog.bootstrap, "azure_json", return_value={"user": {"type": "user"}, "tenantId": SOURCE}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(catalog.find_connection(client, SOURCE), CONNECTION)
            self.assertEqual(catalog.main(), 0)
            self.assertEqual(os.environ["AZURE_CONFIG_DIR"], "user")
        self.assertEqual(len(client.creates), 1)
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "ServicePrincipal"):
            self.deploy(args, client)
        args.auth_mode = "WorkspaceIdentity"
        client.connection = connection()
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "WorkspaceIdentity"):
            self.deploy(args, client)
        del client.workspace["workspaceIdentity"]
        with self.assertRaisesRegex(catalog.bootstrap.FabricError, "no workspace identity"):
            self.deploy(args, client)
        self.assertEqual(len(client.creates), 1)

    def test_standalone_service_principal_requires_configured_ids_before_sign_in(self):
        for key in SP_ENV.keys() - {"AZMON_AUTH_MODE"}:
            env = SP_ENV.copy()
            del env[key]
            with self.subTest(missing=key), patch.dict(os.environ, env, clear=True), \
                    patch.object(sys, "argv", ["catalog", "--apply"]), \
                    patch.object(catalog, "verify_identity") as auth, \
                    patch.object(catalog.bootstrap, "FabricClient", return_value=Client()) as fabric, \
                    contextlib.redirect_stderr(io.StringIO()) as errors, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(catalog.main(), 1)
                self.assertIn(key, errors.getvalue())
                auth.assert_not_called()
                fabric.assert_not_called()

    def test_workspace_name_finds_connection_without_using_stale_id_environment(self):
        client = Client()
        argv = ["create-azmon-mirrored-catalog.py", "--log-analytics-workspace", "other-law",
                "--resource-group", "other-rg", "--subscription", "subscription",
                "--workspace-id", WORKSPACE, "--output-to-stderr"]
        stale = "55555555-5555-4555-8555-555555555555"
        with patch.object(sys, "argv", argv), \
                patch.dict(os.environ, {**SP_ENV, "AZMON_CONNECTION_ID": stale,
                                        "LOG_ANALYTICS_WORKSPACE_ID": stale}, clear=True), \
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
                patch.dict(os.environ, SP_ENV, clear=True), \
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
                patch.dict(os.environ, SP_ENV, clear=True), \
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
                patch.dict(os.environ, SP_ENV, clear=True), \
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
                patch.dict(os.environ, SP_ENV, clear=True), \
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
                patch.dict(os.environ, SP_ENV, clear=True), \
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
