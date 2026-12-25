"""Offline tests for Fabric bootstrap safety and asynchronous API behavior."""

import argparse
import base64
import http.client
import importlib.util
import io
import json
from pathlib import Path
import socket
import ssl
import subprocess
import unittest
from unittest.mock import patch
import urllib.error

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts/bootstrap-fabric.py"
SPEC = importlib.util.spec_from_file_location("bootstrap_fabric", MODULE_PATH)
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)

CAPACITY = "00000000-0000-0000-0000-000000000001"
WORKSPACE = "00000000-0000-0000-0000-000000000002"
APP = "00000000-0000-0000-0000-000000000003"
SERVICE_PRINCIPAL = "00000000-0000-0000-0000-00000000000a"
ADMIN = "00000000-0000-0000-0000-00000000000b"
GRAFANA = "00000000-0000-0000-0000-00000000000c"


class Response:
    def __init__(self, status, payload, headers=None):
        self.status = status
        self.payload = payload
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


class QueueOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ExistingClient:
    """A dedicated workspace with an existing matching database and identity."""
    def __init__(self, capacity_id="capacity", role="Viewer", database_name="Observability"):
        self.capacity_id = capacity_id
        self.role = role
        self.database_name = database_name
        self.mutations = []
        self.management_commands = []

    def request(self, method, path, body=None):
        if path == "/workspaces/workspace":
            return 200, {}, {"id": "workspace", "displayName": "demo", "capacityId": self.capacity_id,
                             "workspaceIdentity": {"applicationId": APP, "servicePrincipalId": SERVICE_PRINCIPAL}}
        if path == "/workspaces/workspace/kqlDatabases/database":
            return 200, {}, {
                "id": "database", "displayName": self.database_name,
                "properties": {"parentEventhouseItemId": "eventhouse", "queryServiceUri": "https://example.kusto.fabric.microsoft.com"},
            }
        raise AssertionError("Unexpected request: " + path)

    def list_all(self, path):
        return {
            "/workspaces": [{"id": "workspace", "displayName": "demo"}],
            "/workspaces/workspace/eventhouses": [{"id": "eventhouse", "displayName": "observability"}],
            "/workspaces/workspace/kqlDatabases": [{"id": "database", "displayName": "Observability"}],
            "/workspaces/workspace/roleAssignments": [
                {"principal": {"id": GRAFANA.upper(), "type": "ServicePrincipal"}, "role": self.role}
            ],
        }[path]

    def mutate(self, method, path, body, result=False):
        self.mutations.append((method, path, body))
        return {}

    def execute_schema_commands(self, query_service_uri, database_name, commands):
        self.management_commands.append((query_service_uri, database_name, commands))


def arguments(**overrides):
    values = dict(workspace_id=None, workspace_name="demo", capacity_id="capacity",
                  eventhouse_name="observability", database_name="Observability",
                  update_schema=False, grafana_principal_id=GRAFANA)
    values.update(overrides)
    return argparse.Namespace(**values)


class BootstrapTests(unittest.TestCase):
    def test_token_uses_resolved_cli_executable(self):
        executable = r"C:\Program Files\Azure\az.cmd"
        with patch.object(bootstrap.shutil, "which", return_value=executable), patch.object(
            bootstrap.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout="test-token\n"),
        ) as run:
            self.assertEqual(bootstrap.azure_cli_token(), "test-token")
        self.assertEqual(run.call_args.args[0], [
            executable, "account", "get-access-token", "--resource",
            "https://api.fabric.microsoft.com", "--query", "accessToken", "-o", "tsv",
        ])
        self.assertEqual(run.call_args.kwargs, {
            "check": True, "capture_output": True, "text": True,
        })

    def test_missing_cli_reports_installation_not_authentication(self):
        with patch.object(bootstrap.shutil, "which", return_value=None), patch.object(
            bootstrap.subprocess, "run",
        ) as run:
            with self.assertRaisesRegex(bootstrap.FabricError, "Azure CLI was not found on PATH"):
                bootstrap.azure_cli_token()
        run.assert_not_called()

    def test_cli_launch_failure_reports_installation_not_authentication(self):
        with patch.object(bootstrap.shutil, "which", return_value="az"), patch.object(
            bootstrap.subprocess, "run", side_effect=OSError("private detail"),
        ):
            with self.assertRaisesRegex(bootstrap.FabricError, "Cannot start Azure CLI") as caught:
                bootstrap.azure_cli_token()
        self.assertNotIn("private detail", str(caught.exception))

    def test_token_failure_provides_safe_resource_specific_diagnostic(self):
        resource = "https://kusto.kusto.windows.net"
        error = subprocess.CalledProcessError(
            1, ["az"], output="private token", stderr="private tenant detail",
        )
        with patch.object(bootstrap.shutil, "which", return_value="az"), patch.object(
            bootstrap.subprocess, "run", side_effect=error,
        ):
            with self.assertRaisesRegex(bootstrap.FabricError, "exit code 1") as caught:
                bootstrap.azure_cli_token(resource)
        message = str(caught.exception)
        self.assertIn(f"--resource {resource} --query expiresOn -o tsv", message)
        self.assertNotIn("private", message)

    def test_stale_graph_token_stops_principal_lookup_with_safe_sign_in_instructions(self):
        error = subprocess.CalledProcessError(1, ["az"], stderr=(
            "ERROR: Continuous access evaluation resulted in challenge with result: "
            "InteractionRequired and code: TokenCreatedWithOutdatedPolicies\nprivate challenge details"
        ))
        with patch.object(bootstrap.shutil, "which", return_value="az"), patch.object(
            bootstrap.subprocess, "run", side_effect=error,
        ) as run:
            with self.assertRaises(bootstrap.FabricError) as caught:
                bootstrap.deployment_principal(bootstrap.azure_json, APP, ADMIN)
        run.assert_called_once()
        message = str(caught.exception)
        self.assertIn("TokenCreatedWithOutdatedPolicies", message)
        self.assertIn('az login --tenant "$AZURE_TENANT_ID" --scope "https://graph.microsoft.com//.default"', message)
        self.assertIn("bash setup.sh --check-permissions", message)
        self.assertNotIn("private", message)

    def test_graph_access_denied_is_not_reported_as_a_stale_token(self):
        error = subprocess.CalledProcessError(1, ["az"], stderr="ERROR: Authorization_RequestDenied")
        with patch.object(bootstrap.shutil, "which", return_value="az"), patch.object(
            bootstrap.subprocess, "run", side_effect=error,
        ):
            with self.assertRaisesRegex(bootstrap.FabricError, "Authorization_RequestDenied") as caught:
                bootstrap.deployment_principal(bootstrap.azure_json, APP, ADMIN)
        self.assertNotIn("az login", str(caught.exception))

    def client(self, responses):
        opener = QueueOpener(responses)
        return bootstrap.FabricClient(token_provider=lambda: "test-token", opener=opener, sleep=lambda seconds: None), opener

    def test_extra_headers_are_sent_on_fabric_requests(self):
        opener = QueueOpener([Response(200, {})])
        client = bootstrap.FabricClient(
            token_provider=lambda: "test-token", opener=opener,
            request_headers={"x-ms-fabric-skill": "test-skill"},
        )
        client.request("GET", "/workspaces")
        self.assertEqual(opener.requests[0].get_header("X-ms-fabric-skill"), "test-skill")

    def test_creation_waits_for_lro_result(self):
        client, opener = self.client([
            Response(202, {}, {"Location": bootstrap.API_ROOT + "/operations/op", "Retry-After": "1"}),
            Response(200, {"status": "Running"}),
            Response(200, {"status": "Succeeded"}),
            Response(200, {"id": "eventhouse"}),
        ])
        self.assertEqual(client.mutate("POST", "/workspaces/w/eventhouses", {}, result=True), {"id": "eventhouse"})
        self.assertTrue(opener.requests[-1].full_url.endswith("/operations/op/result"))

    def test_only_a_missing_operation_status_is_recoverable_after_acceptance(self):
        path = "/workspaces/w/dataAgents"
        operation = bootstrap.API_ROOT + "/operations/op"
        accepted = Response(202, {}, {"Location": operation})
        for replies, status, code, missing in (
            ([accepted], 404, "NotFound", True),
            ([], 404, "NotFound", False),
            ([accepted], 403, "NotFound", False),
            ([accepted], 404, "ItemNotFound", False),
            ([accepted, Response(200, {"status": "Succeeded"})], 404, "NotFound", False),
        ):
            with self.subTest(request=len(replies), status=status, code=code):
                body = io.BytesIO(json.dumps({"errorCode": code}).encode())
                url = [bootstrap.API_ROOT + path, operation, operation + "/result"][len(replies)]
                client, opener = self.client([*replies, urllib.error.HTTPError(url, status, "error", {}, body)])
                with self.assertRaises(bootstrap.FabricError) as caught:
                    client.mutate("POST", path, {}, result=True)
                self.assertEqual(isinstance(caught.exception, bootstrap.FabricOperationNotFound), missing)
                self.assertEqual([request.method for request in opener.requests], ["POST"] + ["GET"] * len(replies))

    def test_regional_lro_location_is_rebased_to_the_trusted_api(self):
        operation_id = "e198ad6f-ef92-4d16-8740-44c8114f3494"
        client, opener = self.client([
            Response(202, {}, {"Location": f"https://wabi-west-us3-a-primary-redirect.analysis.windows.net/v1/operations/{operation_id}"}),
            Response(200, {"status": "Succeeded"}),
            Response(200, {"id": "database"}),
        ])
        self.assertEqual(client.mutate("POST", "/workspaces/w/kqlDatabases", {}, result=True), {"id": "database"})
        self.assertTrue(all(request.full_url.startswith(bootstrap.API_ROOT) for request in opener.requests))

    def test_schema_policies_use_the_trusted_kusto_endpoint(self):
        opener = QueueOpener([Response(200, {})])
        client = bootstrap.FabricClient(
            token_provider=lambda: "fabric-token", kusto_token_provider=lambda: "kusto-token",
            opener=opener, sleep=lambda seconds: None,
        )
        client.execute_schema_commands(
            "https://cluster.z0.kusto.fabric.microsoft.com", "observability",
            [".alter table OTELLogs policy ingestiontime true"],
        )
        request = opener.requests[0]
        self.assertEqual(request.full_url, "https://cluster.z0.kusto.fabric.microsoft.com/v1/rest/mgmt")
        self.assertEqual(request.get_header("Authorization"), "Bearer kusto-token")
        self.assertEqual(json.loads(request.data), {
            "db": "observability", "csl": ".alter table OTELLogs policy ingestiontime true",
        })

    def test_untrusted_kusto_management_endpoint_is_rejected(self):
        opener = QueueOpener([])
        client = bootstrap.FabricClient(kusto_token_provider=lambda: "should-not-be-requested", opener=opener)
        for uri in ("https://evil.example.com", "https://Ingest-cluster.z0.kusto.fabric.microsoft.com",
                    "https://cluster.z0.kusto.fabric.microsoft.com/database"):
            with self.subTest(uri=uri), self.assertRaises(bootstrap.FabricError):
                client.execute_schema_commands(uri, "db", [".show tables"])
        self.assertEqual(opener.requests, [])

    def test_partial_kusto_results_never_authorize_registration_or_later_commands(self):
        uri = "https://example.kusto.fabric.microsoft.com"
        primary = {"Columns": [{"ColumnName": "Count"}], "Rows": [[1]]}
        status = {"TableName": "QueryStatus", "Columns": [{"ColumnName": "Severity"}], "Rows": [[2]]}
        for payload in ({"Tables": [primary, status]}, {"Tables": [primary], "HasErrors": True},
                        {"Tables": [primary], "OneApiErrors": [{"code": "Failure"}]},
                        {"Tables": [primary, {"TableName": "QueryCompletionInformation",
                                              "Columns": [{"ColumnName": "StatusCode"}], "Rows": [[1]]}]},
                        {"Tables": [primary, dict(status, Rows=[[]])]},
                        {"Tables": [dict(primary, TableName="TableOfContents")]}):
            with self.subTest(payload=payload):
                client, _ = self.client([Response(200, payload)])
                client.kusto_token_provider = lambda: "test"
                with self.assertRaises(bootstrap.FabricError):
                    bootstrap.kusto_rows(client, uri, "Telemetry", "probe")
        client, opener = self.client([Response(200, {"Tables": [primary, status]})])
        client.kusto_token_provider = lambda: "test"
        with self.assertRaisesRegex(bootstrap.FabricError, "partial query failure"):
            client.execute_schema_commands(uri, "Telemetry", ["first", "second"])
        self.assertEqual(len(opener.requests), 1)

    def test_failed_lro_stops_without_fetching_result(self):
        client, opener = self.client([
            Response(202, {}, {"Location": bootstrap.API_ROOT + "/operations/op"}),
            Response(200, {"status": "Failed", "error": {"errorCode": "OperationFailed", "message": "tenant detail"}}),
        ])
        with self.assertRaisesRegex(bootstrap.FabricError, "operation Failed \\(OperationFailed\\)") as caught:
            client.mutate("POST", "/workspaces/w/eventhouses", {}, result=True)
        self.assertNotIn("tenant detail", str(caught.exception))
        self.assertEqual(len(opener.requests), 2)

    def test_untrusted_lro_does_not_receive_token(self):
        client, opener = self.client([Response(202, {}, {"Location": "https://example.com/operations/op"})])
        with self.assertRaises(bootstrap.FabricError):
            client.mutate("POST", "/workspaces/w/eventhouses", {}, result=True)
        self.assertEqual(len(opener.requests), 1)

    def test_pagination_follows_only_trusted_continuation(self):
        client, opener = self.client([
            Response(200, {"value": [{"id": "one"}], "continuationUri": bootstrap.API_ROOT + "/workspaces?continuationToken=page2"}),
            Response(200, {"value": [{"id": "two"}]}),
        ])
        self.assertEqual(client.list_all("/workspaces"), [{"id": "one"}, {"id": "two"}])

    def test_repeated_pagination_stops(self):
        client, opener = self.client([
            Response(200, {"value": [], "continuationUri": bootstrap.API_ROOT + "/workspaces"}),
        ])
        with self.assertRaisesRegex(bootstrap.FabricError, "repeated pagination"):
            client.list_all("/workspaces")

    def test_invalid_continuation_cannot_turn_a_partial_list_into_a_complete_one(self):
        for continuation in ({"continuationToken": False}, {"continuationUri": []},
                             {"continuationUri": bootstrap.API_ROOT + "/connections?continuationToken=next"}):
            client, opener = self.client([Response(200, {"value": [], **continuation}), Response(200, {"value": []})])
            with self.subTest(continuation=continuation), self.assertRaisesRegex(bootstrap.FabricError, "pagination"):
                client.list_all("/workspaces")
            self.assertEqual(len(opener.requests), 1)

    def test_throttled_request_retries(self):
        body = io.BytesIO(b'{}')
        error = urllib.error.HTTPError(bootstrap.API_ROOT + "/workspaces", 429, "Rate limited", {"Retry-After": "1"}, body)
        client, opener = self.client([error, Response(200, {"value": []})])
        self.assertEqual(client.list_all("/workspaces"), [])
        self.assertEqual(len(opener.requests), 2)
        self.assertTrue(body.closed)

    def test_transient_read_retries_only_the_interrupted_page(self):
        client, opener = self.client([
            Response(200, {"value": [{"id": "one"}], "continuationToken": "private-token"}),
            urllib.error.URLError(TimeoutError("private detail")),
            http.client.IncompleteRead(b"private content"),
            Response(200, {"value": [{"id": "two"}]}),
        ])
        delays = []
        client.sleep = delays.append
        with patch("sys.stderr", new_callable=io.StringIO) as log:
            self.assertEqual(client.list_all("/workspaces"), [{"id": "one"}, {"id": "two"}])
        self.assertEqual(delays, [1, 2])
        self.assertEqual([request.full_url for request in opener.requests[1:]],
                         [bootstrap.API_ROOT + "/workspaces?continuationToken=private-token"] * 3)
        self.assertIn("GET /v1/workspaces", log.getvalue())
        self.assertNotIn("private", log.getvalue())

    def test_fabric_transport_errors_identify_the_read_without_private_details(self):
        for failure, diagnostic, attempts in (
            (urllib.error.URLError(socket.gaierror(socket.EAI_AGAIN, "private detail")), "DNS", 3),
            (TimeoutError("private detail"), "timed out", 3),
            (urllib.error.URLError(ssl.SSLCertVerificationError("private detail")), "certificate", 1),
        ):
            with self.subTest(diagnostic=diagnostic), patch("sys.stderr", new_callable=io.StringIO) as log:
                client, opener = self.client([failure] * attempts)
                with self.assertRaisesRegex(bootstrap.FabricError, diagnostic) as caught:
                    client.request("GET", "/workspaces/w/eventhouses?continuationToken=private-token")
                self.assertEqual(len(opener.requests), attempts)
                self.assertIn("GET /v1/workspaces/w/eventhouses", str(caught.exception))
                self.assertIn("api.fabric.microsoft.com", str(caught.exception))
                self.assertNotIn("private", log.getvalue() + str(caught.exception))

    def test_lost_write_response_never_replays_the_mutation(self):
        for method in ("POST", "PATCH"):
            with self.subTest(method=method):
                client, opener = self.client([urllib.error.URLError(ConnectionResetError("private detail"))])
                with self.assertRaisesRegex(bootstrap.FabricError, "before retrying") as caught:
                    client.mutate(method, "/connections", {"credentials": "private secret"})
                self.assertEqual([request.method for request in opener.requests], [method])
                self.assertIn(method + " /v1/connections", str(caught.exception))
                self.assertNotIn("private", str(caught.exception))

    def test_api_errors_identify_request_path_without_echoing_response_body(self):
        private_detail = "tenant-specific diagnostic"
        body = io.BytesIO(json.dumps({"errorCode": "ItemDisplayNameAlreadyInUse", "message": private_detail}).encode())
        error = urllib.error.HTTPError(
            bootstrap.API_ROOT + "/workspaces/workspace/kqlDatabases/database/updateDefinition",
            409, "Conflict", {}, body,
        )
        client, _ = self.client([error])
        with self.assertRaisesRegex(bootstrap.FabricError, "POST /v1/workspaces/workspace/kqlDatabases/database/updateDefinition") as caught:
            client.request("POST", "/workspaces/workspace/kqlDatabases/database/updateDefinition", {})
        self.assertNotIn(private_detail, str(caught.exception))

    def test_existing_resources_are_reused_without_mutations(self):
        client = ExistingClient()
        result = bootstrap.bootstrap(client, arguments(), ".create-merge table Example (Value:string)")
        self.assertEqual(result["databaseName"], "Observability")
        self.assertEqual(client.mutations, [])

    def test_workspace_only_creates_on_capacity_and_verifies_both_object_ids(self):
        admin = {"principal": {"id": ADMIN, "type": "Group"}, "role": "Admin"}
        contributor = {"principal": {"id": SERVICE_PRINCIPAL, "type": "ServicePrincipal"}, "role": "Contributor"}
        client, opener = self.client([
            Response(200, {"value": []}), Response(201, {"id": WORKSPACE}),
            Response(200, {"id": WORKSPACE, "displayName": "demo", "capacityId": CAPACITY}),
            Response(200, {"value": []}), Response(201, admin), Response(201, contributor),
            Response(200, {"value": [contributor, admin]}),
        ])
        argv = ["bootstrap-fabric.py", "--workspace-only", "--workspace-name", "demo", "--capacity-id", CAPACITY,
                "--deployment-app-id", APP, "--admin-principal-id", ADMIN, "--admin-principal-type", "Group"]
        with patch("sys.argv", argv), patch("sys.stdout", new=io.StringIO()) as output, \
                patch.object(bootstrap, "FabricClient", return_value=client), \
                patch.object(bootstrap, "azure_json", return_value=[{"appId": APP, "id": SERVICE_PRINCIPAL}]) as lookup:
            self.assertEqual(bootstrap.main(), 0)
        lookup.assert_called_once_with("ad", "sp", "list", "--filter", f"appId eq '{APP}'")
        self.assertEqual(output.getvalue().strip(), WORKSPACE)
        create, *grants = [request for request in opener.requests if request.method == "POST"]
        self.assertEqual(create.full_url, bootstrap.API_ROOT + "/workspaces")
        self.assertEqual(json.loads(create.data)["capacityId"], CAPACITY)
        self.assertEqual(json.loads(create.data)["displayName"], "demo")
        self.assertCountEqual([json.loads(request.data) for request in grants], [admin, contributor])
        role_url = f"{bootstrap.API_ROOT}/workspaces/{WORKSPACE}/roleAssignments"
        self.assertTrue(all(request.full_url == role_url for request in grants))
        self.assertEqual((opener.requests[-1].method, opener.requests[-1].full_url), ("GET", role_url))

    def test_invalid_identity_lookup_stops_before_workspace_creation(self):
        principal = {"id": SERVICE_PRINCIPAL, "appId": APP}
        for result in ([], None, [principal, principal], [dict(principal, appId=ADMIN)],
                       [dict(principal, id="invalid")], [dict(principal, id=ADMIN)]):
            client, opener = self.client([])
            with self.subTest(result=result), patch.object(bootstrap, "azure_json", return_value=result), \
                    self.assertRaises(bootstrap.FabricError):
                bootstrap.ensure_workspace(client, arguments(deployment_app_id=APP, admin_principal_id=ADMIN))
            self.assertEqual(opener.requests, [])

    def test_invalid_workspace_listing_is_not_permission_to_create(self):
        for page in ({}, {"value": None}, {"value": [{}]}, {"value": [{"id": WORKSPACE}]}):
            client, opener = self.client([Response(200, page)])
            with self.subTest(page=page), self.assertRaises(bootstrap.FabricError):
                bootstrap.ensure_workspace(client, arguments())
            self.assertEqual([request.method for request in opener.requests], ["GET"])

    def test_workspace_reuse_retains_equal_or_stronger_roles_across_pages(self):
        admin = {"principal": {"id": ADMIN, "type": "User"}, "role": "Admin"}
        for role in ("Contributor", "Member", "Admin"):
            sp = {"principal": {"id": SERVICE_PRINCIPAL.upper(), "type": "ServicePrincipal"}, "role": role}
            client, opener = self.client([
                Response(200, {"id": WORKSPACE, "displayName": "demo", "capacityId": CAPACITY}),
                Response(200, {"value": [admin], "continuationToken": "page+2"}),
                Response(200, {"value": [sp]}),
            ])
            args = arguments(workspace_id=WORKSPACE, capacity_id=CAPACITY, deployment_app_id=APP,
                             admin_principal_id=ADMIN, admin_principal_type="User")
            with self.subTest(role=role), patch.object(
                bootstrap, "azure_json", return_value=[{"appId": APP, "id": SERVICE_PRINCIPAL}],
            ):
                self.assertEqual(bootstrap.ensure_workspace(client, args), WORKSPACE)
                self.assertTrue(all(request.method == "GET" for request in opener.requests))
                self.assertTrue(opener.requests[-1].full_url.endswith("/roleAssignments?continuationToken=page%2B2"))

    def test_upgrades_lower_roles_by_assignment_id_without_touching_other_members(self):
        admin = {"id": "00000000-0000-0000-0000-000000000011",
                 "principal": {"id": ADMIN, "type": "User"}, "role": "Member"}
        sp = {"id": "00000000-0000-0000-0000-000000000012",
              "principal": {"id": SERVICE_PRINCIPAL, "type": "ServicePrincipal"}, "role": "Viewer"}
        other = {"principal": {"id": "other", "type": "User"}, "role": "Viewer"}
        client, opener = self.client([
            Response(200, {"value": [other, sp, admin]}), Response(200, {}), Response(200, {}),
            Response(200, {"value": [other, dict(admin, role="Admin"), dict(sp, role="Contributor")]}),
        ])
        bootstrap.ensure_workspace_roles(client, WORKSPACE, SERVICE_PRINCIPAL, ADMIN, "User")
        path = f"{bootstrap.API_ROOT}/workspaces/{WORKSPACE}/roleAssignments/"
        self.assertCountEqual([(r.full_url, json.loads(r.data)) for r in opener.requests if r.method == "PATCH"], [
            (path + admin["id"], {"role": "Admin"}), (path + sp["id"], {"role": "Contributor"}),
        ])
        self.assertEqual(opener.requests[-1].method, "GET")

    def test_ambiguous_or_unverifiable_workspace_roles_stop_setup(self):
        sp = {"principal": {"id": SERVICE_PRINCIPAL, "type": "ServicePrincipal"}, "role": "Contributor"}
        for roles in ([sp, sp], [dict(sp, role="Unknown")], [dict(sp, role="Viewer")],
                      [dict(sp, principal={"id": SERVICE_PRINCIPAL, "type": "User"})]):
            client, opener = self.client([Response(200, {"value": roles})])
            with self.subTest(roles=roles), self.assertRaises(bootstrap.FabricError):
                bootstrap.ensure_workspace_roles(client, WORKSPACE, SERVICE_PRINCIPAL, ADMIN, "User")
            self.assertEqual([request.method for request in opener.requests], ["GET"])

        admin = {"principal": {"id": ADMIN, "type": "User"}, "role": "Admin"}
        client, _ = self.client([Response(200, {"value": [sp]}), Response(201, admin),
                                 Response(200, {"value": [admin]})])
        with self.assertRaisesRegex(bootstrap.FabricError, "did not confirm workspace Contributor"):
            bootstrap.ensure_workspace_roles(client, WORKSPACE, SERVICE_PRINCIPAL, ADMIN, "User")

    def test_workspace_role_listing_permission_hint_only_on_forbidden(self):
        path = f"{bootstrap.API_ROOT}/workspaces/{WORKSPACE}/roleAssignments"
        for status in (403, 503):
            client, opener = self.client([urllib.error.HTTPError(path, status, "error", {}, io.BytesIO(b"{}"))])
            with self.subTest(status=status), self.assertRaises(bootstrap.FabricError) as caught:
                bootstrap.workspace_role_plan(client, WORKSPACE, SERVICE_PRINCIPAL, ADMIN, "User")
            self.assertIn(f"HTTP {status}", str(caught.exception))
            self.assertEqual("Member or Admin" in str(caught.exception), status == 403)
            self.assertEqual([request.method for request in opener.requests], ["GET"])

    def test_explicit_separate_database_creates_schema_and_read_only_grafana_access(self):
        class NewClient(ExistingClient):
            def list_all(self, path):
                return []

            def mutate(self, method, path, body, result=False):
                self.mutations.append((method, path, body))
                if path == "/workspaces":
                    return {"id": "workspace"}
                if path.endswith("/eventhouses"):
                    return {"id": "eventhouse"}
                if path.endswith("/kqlDatabases"):
                    return {"id": "database"}
                return {}

        client = NewClient()
        schema = ".create-merge table Example (Value:string)"
        bootstrap.bootstrap(client, arguments(eventhouse_name="DemoHouse"), schema)
        self.assertEqual(client.mutations[0][2]["capacityId"], "capacity")
        self.assertEqual(client.mutations[1][2]["creationPayload"]["minimumConsumptionUnits"], 0)
        self.assertEqual(client.mutations[2][2]["displayName"], "Observability")
        parts = client.mutations[2][2]["definition"]["parts"]
        self.assertEqual(base64.b64decode(parts[1]["payload"]).decode(), schema)
        self.assertEqual(client.mutations[3][2]["role"], "Viewer")

    def test_new_eventhouse_schema_is_applied_to_its_autocreated_database(self):
        class AutoDatabaseClient(ExistingClient):
            visible = False

            def sleep(self, seconds):
                self.visible = True

            def request(self, method, path, body=None):
                if path == "/workspaces/workspace":
                    return 200, {}, {"id": "workspace", "displayName": "demo", "capacityId": CAPACITY}
                if path == "/workspaces/workspace/kqlDatabases/database":
                    return 200, {}, {
                        "id": "database", "displayName": "Telemetry",
                        "properties": {
                            "parentEventhouseItemId": "eventhouse",
                            "queryServiceUri": "https://example.kusto.fabric.microsoft.com",
                        },
                    }
                raise AssertionError("Unexpected request: " + path)

            def list_all(self, path):
                if path == "/workspaces/workspace/kqlDatabases" and self.visible:
                    return [{"id": "database", "displayName": "Telemetry"}]
                return []

            def mutate(self, method, path, body, result=False):
                self.mutations.append((method, path, body))
                if path == "/workspaces":
                    return {"id": "workspace"}
                if path.endswith("/eventhouses"):
                    return {"id": "eventhouse"}
                return {}

        client = AutoDatabaseClient()
        schema = ".create-merge table Example (Value:string)"
        with patch("sys.argv", ["bootstrap-fabric.py", "--capacity-id", CAPACITY, "--workspace-name", "demo",
                                "--eventhouse-name", "Telemetry"]):
            result = bootstrap.bootstrap(client, bootstrap.parse_args(), schema)
        self.assertEqual(client.management_commands[0][1:], ("Telemetry", [schema]))
        self.assertEqual(result["databaseName"], "Telemetry")
        self.assertFalse(any(path.endswith("/kqlDatabases") for _, path, _ in client.mutations))
        self.assertFalse(result["existingDatabaseSchemaUpdated"])

    def test_missing_default_database_does_not_create_a_replacement(self):
        class RenamedDatabaseClient(ExistingClient):
            def list_all(self, path):
                if path.endswith("/kqlDatabases"):
                    return [{"id": "database", "displayName": "Renamed"}]
                return super().list_all(path)

        client = RenamedDatabaseClient()
        with self.assertRaisesRegex(bootstrap.FabricError, "default KQL database"):
            bootstrap.bootstrap(client, arguments(), ".create-merge table Example (Value:string)")
        self.assertEqual(client.mutations, [])
        self.assertEqual(client.management_commands, [])

    def test_schema_update_is_explicit(self):
        client = ExistingClient()
        result = bootstrap.bootstrap(client, arguments(update_schema=True), ".create-merge table Example (Value:string)")
        self.assertEqual(client.mutations, [])
        self.assertEqual(client.management_commands[0][2], [".create-merge table Example (Value:string)"])
        self.assertTrue(result["existingDatabaseSchemaUpdated"])

    def test_autocreated_database_is_reused_despite_name_casing(self):
        client = ExistingClient(database_name="observability")
        result = bootstrap.bootstrap(client, arguments(update_schema=True), ".create-merge table Example (Value:string)")
        self.assertEqual(result["databaseName"], "observability")
        self.assertEqual(client.mutations, [])
        self.assertEqual(client.management_commands[0][2], [".create-merge table Example (Value:string)"])

    def test_schema_commands_are_applied_only_when_schema_is_updated(self):
        client = ExistingClient(database_name="observability")
        schema = "\n".join([
            ".create-merge table OTELLogs (Timestamp:datetime)",
            ".alter-merge table OTELLogs policy retention softdelete = 7d",
            ".alter table OTELLogs policy ingestiontime true",
        ])
        result = bootstrap.bootstrap(client, arguments(update_schema=True), schema)
        self.assertTrue(result["existingDatabaseSchemaUpdated"])
        self.assertEqual(client.management_commands, [(
            "https://example.kusto.fabric.microsoft.com",
            "observability",
            [
                ".create-merge table OTELLogs (Timestamp:datetime)",
                ".alter-merge table OTELLogs policy retention softdelete = 7d",
                ".alter table OTELLogs policy ingestiontime true",
            ],
        )])

    def test_schema_parser_keeps_multiline_view_and_skips_comments(self):
        schema = """// a schema comment
.create-or-alter materialized-view Logs1m on table OTELLogs {
    OTELLogs
    | summarize Rows=count()
}

.create-or-alter function LogsOverview() {
    Logs1m
}
"""
        self.assertEqual(bootstrap.split_schema_commands(schema), [
            ".create-or-alter materialized-view Logs1m on table OTELLogs {\n    OTELLogs\n    | summarize Rows=count()\n}",
            ".create-or-alter function LogsOverview() {\n    Logs1m\n}",
        ])

    def test_invalid_database_readback_stops_before_grafana_grants_or_export(self):
        class PendingClient(ExistingClient):
            def request(self, method, path, body=None):
                status, headers, data = super().request(method, path, body)
                if "properties" in data:
                    data["properties"].update(changes)
                return status, headers, data

        for changes, expected in (({"queryServiceUri": None}, "query endpoint is not available"),
                                  ({"queryServiceUri": "https://ingest-demo.kusto.fabric.microsoft.com"}, "query URI"),
                                  ({"parentEventhouseItemId": "another"}, "Eventhouse")):
            with self.subTest(changes=changes), patch.object(bootstrap, "ensure_grafana_viewer") as grant, \
                    self.assertRaisesRegex(bootstrap.FabricError, expected):
                bootstrap.bootstrap(PendingClient(), arguments(), ".create-merge table Example (Value:string)")
            grant.assert_not_called()

    def test_workspace_capacity_mismatch_never_migrates(self):
        client = ExistingClient(capacity_id="different-capacity")
        with self.assertRaisesRegex(bootstrap.FabricError, "never migrates"):
            bootstrap.bootstrap(client, arguments(), ".create-merge table Example (Value:string)")
        self.assertEqual(client.mutations, [])

    def test_workspace_name_is_validated_before_discovery_or_creation(self):
        for name in ("  ", "\x1b[C\x1b[D", "demo\nother"):
            client, opener = self.client([])
            with self.subTest(name=name), self.assertRaisesRegex(bootstrap.FabricError, "WORKSPACE_NAME"):
                bootstrap.ensure_workspace(client, arguments(workspace_name=name))
            self.assertEqual(opener.requests, [])

    def test_explicit_workspace_name_and_broker_identity_are_checked_before_writes(self):
        client = ExistingClient()
        schema = ".create-merge table Example (Value:string)"
        for options in ({"workspace_name": "wrong"}, {"workspace_identity_principal_id": APP}):
            with self.subTest(options=options), self.assertRaisesRegex(bootstrap.FabricError, "workspace"):
                bootstrap.bootstrap(client, arguments(workspace_id="workspace", update_schema=True, **options), schema)
        self.assertEqual(client.mutations, [])
        self.assertEqual(client.management_commands, [])
        result = bootstrap.bootstrap(client, arguments(workspace_id="workspace", workspace_name=None,
                                                      workspace_identity_principal_id=SERVICE_PRINCIPAL), schema)
        self.assertEqual(result["workspaceId"], "workspace")

    def test_event_hubs_receiver_only_reads_the_verified_workspace_and_outputs_its_object_id(self):
        workspace = {"id": WORKSPACE, "capacityId": CAPACITY, "displayName": "demo",
                     "workspaceIdentity": {"applicationId": APP, "servicePrincipalId": SERVICE_PRINCIPAL}}
        argv = ["bootstrap-fabric.py", "--event-hubs-receiver", "--workspace-id", WORKSPACE,
                "--workspace-name", "demo", "--capacity-id", CAPACITY]
        for result in (workspace, dict(workspace, id=ADMIN), dict(workspace, workspaceIdentity=None),
                       dict(workspace, workspaceIdentity={"applicationId": APP})):
            client, opener = self.client([Response(200, result)])
            with self.subTest(result=result), patch("sys.argv", argv), patch("sys.stdout", io.StringIO()) as output, \
                    patch("sys.stderr", io.StringIO()), patch.object(bootstrap, "FabricClient", return_value=client):
                self.assertEqual(bootstrap.main(), 0 if result == workspace else 1)
            self.assertEqual(output.getvalue().strip(), SERVICE_PRINCIPAL if result == workspace else "")
            self.assertEqual([(req.method, req.full_url) for req in opener.requests],
                             [("GET", f"{bootstrap.API_ROOT}/workspaces/{WORKSPACE}")])

    def test_existing_grafana_grants_are_retained_and_only_broader_roles_warn_on_stderr(self):
        argv = ["bootstrap-fabric.py", "--capacity-id", CAPACITY, "--workspace-name", "demo",
                "--eventhouse-name", "observability", "--grafana-principal-id", GRAFANA, "--update-schema"]
        for role in ("Viewer", "Contributor", "Member", "Admin"):
            client = ExistingClient(capacity_id=CAPACITY, role=role)
            with self.subTest(role=role), patch("sys.argv", argv), patch("sys.stdout", io.StringIO()) as output, \
                    patch("sys.stderr", io.StringIO()) as messages, patch.object(bootstrap, "FabricClient", return_value=client):
                self.assertEqual(bootstrap.main(), 0, messages.getvalue())
                self.assertTrue(json.loads(output.getvalue())["existingDatabaseSchemaUpdated"])
                self.assertEqual(client.mutations, [])
                if role == "Viewer":
                    self.assertEqual(messages.getvalue(), "")
                else:
                    self.assertIn("Warning: Grafana", messages.getvalue())
                    self.assertIn(role, messages.getvalue())
                    self.assertIn("Viewer", messages.getvalue())

    def test_unknown_grafana_role_stops_before_schema_update(self):
        client = ExistingClient(role="Unknown")
        with self.assertRaisesRegex(bootstrap.FabricError, "Unknown Grafana workspace role"):
            bootstrap.bootstrap(client, arguments(update_schema=True), ".create-merge table Example (Value:string)")
        self.assertEqual(client.mutations, [])
        self.assertEqual(client.management_commands, [])

    def test_duplicate_names_fail_closed(self):
        with self.assertRaisesRegex(bootstrap.FabricError, "More than one"):
            bootstrap.unique_named([{"displayName": "demo"}, {"displayName": "demo"}], "demo")


DEPLOY_SPEC = importlib.util.spec_from_file_location(
    "deploy_fabric_dashboard", MODULE_PATH.parent / "deploy-fabric-dashboard.py")
deploy = importlib.util.module_from_spec(DEPLOY_SPEC)
DEPLOY_SPEC.loader.exec_module(deploy)
TEMPLATES = {
    subject: json.loads((MODULE_PATH.parents[1] / f"fabric/dashboards/{subject}.json").read_text(encoding="utf-8"))
    for subject in deploy.SUBJECTS
}


class DashboardClient(ExistingClient):
    def __init__(self, dashboards=(), **kwargs):
        super().__init__(**kwargs)
        self.dashboards = list(dashboards)

    def list_all(self, path):
        if path == "/workspaces/workspace/kqlDashboards":
            return self.dashboards
        return super().list_all(path)

    def mutate(self, method, path, body, result=False):
        self.mutations.append((method, path, body))
        if result:
            return {"id": "new-" + body["displayName"].split()[-1].lower()}
        return {}


def deployed_dashboard(body):
    part, = body["definition"]["parts"]
    return part["path"], json.loads(base64.b64decode(part["payload"]))


class DashboardDeployTests(unittest.TestCase):
    def arguments(self, **overrides):
        return deploy.parse_args(["--database-name", "observability"] +
                                 [item for key, value in overrides.items() for item in (key, value)])

    def test_three_definitions_are_bound_and_navigation_urls_are_resolved(self):
        dashboards = [{"id": subject, "displayName": deploy.TITLES[subject]} for subject in deploy.SUBJECTS]
        client = DashboardClient(dashboards)
        results = deploy.deploy(client, self.arguments(**{"--workspace-name": "demo"}), TEMPLATES)
        self.assertEqual(len(client.mutations), 3)
        self.assertEqual([result["subject"] for result in results], list(deploy.SUBJECTS))
        for (method, path, body), subject, result in zip(client.mutations, deploy.SUBJECTS, results):
            self.assertEqual((method, path), (
                "POST", f"/workspaces/workspace/kqlDashboards/{subject}/updateDefinition"))
            name, dashboard = deployed_dashboard(body)
            self.assertEqual(name, "RealTimeDashboard.json")
            source, = dashboard["dataSources"]
            self.assertEqual(source | {"id": None}, {
                "id": None, "kind": "kusto-trident", "name": "observability",
                "clusterUri": "https://example.kusto.fabric.microsoft.com", "databaseArtifactId": "database",
                "database": "database", "workspace": "workspace"})
            self.assertEqual(dashboard["title"], deploy.TITLES[subject])
            self.assertEqual(result["action"], "updated")
            self.assertEqual(result["url"], f"https://app.fabric.microsoft.com/groups/workspace/"
                             f"kustodashboards/{subject}")
            self.assertNotIn("{{url:", json.dumps(dashboard))
            for sibling in set(deploy.SUBJECTS) - {subject}:
                self.assertIn(f"https://app.fabric.microsoft.com/groups/workspace/kustodashboards/{sibling}",
                              json.dumps(dashboard))
            self.assertIn("<eventhouse>", TEMPLATES[subject]["dataSources"][0]["clusterUri"],
                          "the template is not mutated")

    def test_missing_dashboards_are_created_then_updated(self):
        client = DashboardClient()
        results = deploy.deploy(client, self.arguments(**{"--workspace-name": "demo"}), TEMPLATES)
        self.assertEqual([(result["action"], result["dashboardId"]) for result in results],
                         [("created", "new-" + subject) for subject in deploy.SUBJECTS])
        creates = [mutation for mutation in client.mutations if mutation[1] == "/workspaces/workspace/kqlDashboards"]
        updates = [mutation for mutation in client.mutations if mutation[1].endswith("/updateDefinition")]
        self.assertEqual(len(creates), 3)
        self.assertEqual(len(updates), 3)
        self.assertEqual([mutation[2]["displayName"] for mutation in creates],
                         [deploy.TITLES[subject] for subject in deploy.SUBJECTS])

    def test_rum_only_deployment_preserves_the_baseline_dashboards(self):
        client = DashboardClient([{"id": subject, "displayName": deploy.TITLES[subject]}
                                  for subject in deploy.SUBJECTS])
        template = json.loads((MODULE_PATH.parents[1] / "fabric/dashboards/rum.json").read_text(encoding="utf-8"))
        results = deploy.deploy(client, self.arguments(**{"--workspace-name": "demo", "--subjects": "rum"}),
                                {"rum": template})
        self.assertEqual([result["subject"] for result in results], ["rum"])
        self.assertEqual(len(client.mutations), 2)
        self.assertEqual(client.mutations[0][2]["displayName"], deploy.TITLES["rum"])
        self.assertIn("new-(synthetic)/updateDefinition", client.mutations[1][1])

    def test_missing_database_or_untrusted_endpoint_stops_before_mutation(self):
        client = DashboardClient()
        with self.assertRaisesRegex(deploy.fabric.FabricError, "not found"):
            deploy.deploy(client, self.arguments(**{"--workspace-name": "demo", "--database-name": "other"}),
                          TEMPLATES)
        with self.assertRaisesRegex(deploy.fabric.FabricError, "outside the Fabric query service"):
            deploy.bind_data_source(TEMPLATES["metrics"], "workspace", {
                "id": "database", "properties": {"queryServiceUri": "https://attacker.example.com"}})
        self.assertEqual(client.mutations, [])

    def test_unknown_navigation_token_fails_closed(self):
        template = json.loads(json.dumps(TEMPLATES["metrics"]))
        template["tiles"][0]["markdownText"] = "[Unknown]({{url:unknown}})"
        with self.assertRaisesRegex(deploy.fabric.FabricError, "Unknown dashboard navigation token"):
            deploy.resolve_navigation(template, {"metrics": "https://example/metrics"})


if __name__ == "__main__":
    unittest.main()
