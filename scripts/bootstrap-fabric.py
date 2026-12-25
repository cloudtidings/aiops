#!/usr/bin/env python3
"""Create a dedicated Fabric demo workspace and its Eventhouse/KQL database.

Uses Python's standard library and the current Azure CLI login. Never creates
credentials, deletes resources, migrates existing workspaces, or deploys Azure
capacity. See docs/deployment.md for prerequisites and separate identity grants.
"""

import argparse
import base64
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

API_ROOT = "https://api.fabric.microsoft.com/v1"
REPO_ROOT = Path(__file__).resolve().parents[1]


class FabricError(RuntimeError):
    """An actionable API or configuration failure without credential output."""

    def __init__(self, message, *, error_code=None):
        super().__init__(message)
        self.error_code = error_code


class FabricForbidden(FabricError):
    """Fabric denied the request with HTTP 403."""


class FabricOperationNotFound(FabricError):
    """Fabric returned HTTP 404 (NotFound) for an operation status GET."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        # Do not forward bearer tokens through redirects.
        return None


def azure_json(*args, profile=None):
    executable = shutil.which("az")
    if not executable:
        raise FabricError("Azure CLI was not found on PATH.")
    try:
        result = subprocess.run(
            [executable, *args, "--output", "json", "--only-show-errors"],
            check=True, capture_output=True, text=True,
            env={**os.environ, "AZURE_CONFIG_DIR": profile} if profile else None,
        )
    except OSError as exc:
        raise FabricError("Cannot start Azure CLI.") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip()
        if args[:3] == ("ad", "sp", "list") and "TokenCreatedWithOutdatedPolicies" in detail:
            detail = (
                "Microsoft Graph rejected the deployment login's token (TokenCreatedWithOutdatedPolicies). "
                "Sign in again as the same identity in the same Azure CLI profile (AZURE_CONFIG_DIR).\n"
                '  User (keep both slashes before .default): az login --tenant "$AZURE_TENANT_ID" '
                '--scope "https://graph.microsoft.com//.default"\n'
                "  Service principal: repeat your service principal sign-in instead.\n"
                '  Then: az account set --subscription "$AZURE_SUBSCRIPTION_ID" && bash setup.sh --check-permissions\n'
                "  If it persists, check the Microsoft Graph sign-in with your Entra administrator."
            )
        raise FabricError(
            f"Azure CLI {' '.join(args[:3])} failed (exit {exc.returncode}): {detail}"
        ) from exc
    try:
        return json.loads(result.stdout) if result.stdout.strip() else None
    except ValueError as exc:
        raise FabricError("Azure CLI returned invalid JSON.") from exc


def find_service_principal_id(azure, app_id):
    principals = azure("ad", "sp", "list", "--filter", f"appId eq '{app_id}'")
    if not isinstance(principals, list) or len(principals) > 1:
        raise FabricError("Cannot uniquely resolve the deployment service principal in the selected tenant.")
    if not principals:
        return None
    principal = principals[0]
    if not isinstance(principal, dict) or str(principal.get("appId")).lower() != app_id.lower():
        raise FabricError("The returned service principal does not match the deployment application ID.")
    try:
        return str(uuid.UUID(str(principal.get("id"))))
    except ValueError as exc:
        raise FabricError("The deployment service principal has no valid object ID.") from exc


def role_assignments(lookup, principal_id, scope, *options):
    assignments = lookup(
        "role", "assignment", "list", "--assignee-object-id", principal_id,
        "--scope", scope, *options, "--fill-principal-name", "false",
    )
    fields = ("principalId", "scope", "roleDefinitionId")
    if not isinstance(assignments, list) or not all(
        isinstance(item, dict) and all(isinstance(item.get(key), str) and item[key] for key in fields)
        for item in assignments
    ):
        raise FabricError("Azure CLI returned an invalid role assignment list.")
    return [item for item in assignments if item["principalId"].lower() == principal_id.lower()]


def has_assignment(lookup, principal_id, scope, role_id):
    return any(
        item["scope"].lower() == scope.lower()
        and item["roleDefinitionId"].lower().endswith("/" + role_id.rsplit("/", 1)[-1].lower())
        and not item.get("condition")
        for item in role_assignments(lookup, principal_id, scope, "--role", role_id)
    )


def azure_cli_token(resource="https://api.fabric.microsoft.com", *, subscription=None, profile=None):
    executable = shutil.which("az")
    if not executable:
        raise FabricError("Azure CLI was not found on PATH. Install Azure CLI and restart the terminal.")
    options = ["--subscription", subscription] if subscription else []
    environment = {"env": {**os.environ, "AZURE_CONFIG_DIR": profile}} if profile else {}
    try:
        result = subprocess.run(
            [executable, "account", "get-access-token", "--resource",
             resource, *options, "--query", "accessToken", "-o", "tsv"],
            check=True, capture_output=True, text=True, **environment,
        )
    except OSError as exc:
        raise FabricError("Cannot start Azure CLI. Verify the Azure CLI installation and PATH, then restart the terminal.") from exc
    except subprocess.CalledProcessError as exc:
        raise FabricError(
            f"Azure CLI could not obtain an access token for {resource} (exit code {exc.returncode}). "
            "Sign in with Azure CLI in the correct tenant and verify service permissions. "
            f"To see the Azure CLI error without printing a token, run: az account get-access-token "
            f"--resource {resource} --query expiresOn -o tsv"
        ) from exc
    token = result.stdout.strip()
    if not token:
        raise FabricError("Azure CLI returned no access token.")
    return token


def validate_api_url(path):
    url = API_ROOT + path if path.startswith("/") else path
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "api.fabric.microsoft.com"
            or not parsed.path.startswith("/v1/") or parsed.fragment):
        raise FabricError("Refusing a Fabric pagination or operation URL outside the Fabric API.")
    return url


def delay_seconds(headers):
    try:
        return max(1, min(60, int(headers.get("Retry-After", "5"))))
    except ValueError:
        return 5


def fabric_error_code(error):
    """Return only a structured error code, never a server message or payload."""
    code = error.get("errorCode") if isinstance(error, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", code) else "UnknownError"


def network_error_details(error, host):
    """Return a safe diagnostic and whether a read could succeed on retry."""
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, ssl.SSLCertVerificationError):
        return (f"TLS certificate verification failed for {host}. "
                "Check the trusted certificates used by deployment Python."), False
    if isinstance(reason, socket.gaierror):
        return f"DNS lookup failed for {host}. Check DNS and HTTPS proxy settings.", reason.errno == socket.EAI_AGAIN
    if isinstance(reason, TimeoutError):
        return f"The request to {host} timed out. Check connectivity and HTTPS proxy settings.", True
    if isinstance(reason, (ConnectionError, http.client.IncompleteRead, ssl.SSLEOFError)):
        return f"The connection to {host} failed or closed early. Check connectivity and HTTPS proxy settings.", True
    if isinstance(reason, ssl.SSLError):
        return f"TLS negotiation with {host} failed. Check TLS and HTTPS proxy settings.", False
    return f"Check connectivity to {host} and HTTPS proxy settings.", isinstance(error, urllib.error.URLError)


def trusted_operation_url(location):
    try:
        return validate_api_url(location)
    except FabricError:
        parsed = urllib.parse.urlsplit(location)
        match = re.fullmatch(r"/v1/operations/([0-9A-Fa-f-]{36})", parsed.path)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment or not match):
            raise
        # Fabric can return a regional operation URL. Rebind its validated ID
        # to the API host so the bearer token never goes to the redirect host.
        operation_id = uuid.UUID(match.group(1))
        return validate_api_url(API_ROOT + "/operations/" + str(operation_id))


def valid_kusto_name(name):
    return isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name) is not None


def kusto_management_url(query_service_uri):
    if not isinstance(query_service_uri, str) or not re.fullmatch(
            r"https://(?!ingest-)[a-z0-9-]+(?:\.[a-z0-9-]+)*\.kusto\.fabric\.microsoft\.com(?::443)?/?",
            query_service_uri, re.IGNORECASE | re.ASCII):
        raise FabricError("Refusing a Kusto management endpoint outside the Fabric query service. "
                          "Use the HTTPS query URI, not an ingestion URI or a path.")
    return query_service_uri.rstrip("/") + "/v1/rest/mgmt"


def checked_kusto_tables(payload):
    """Kusto can report a partial failure after sending HTTP 200."""
    failure_fields = ("Exceptions", "error", "HasErrors", "OneApiErrors", "Cancelled")
    if not isinstance(payload, dict) or any(payload.get(key) for key in failure_fields):
        raise FabricError("Kusto reported a failed operation.")
    tables = payload.get("Tables", [])
    if not isinstance(tables, list):
        raise FabricError("Malformed Kusto response.")
    for index, table in enumerate(tables):
        if (not isinstance(table, dict) or any(table.get(key) for key in failure_fields)
                or not isinstance(table.get("Rows"), list) or not isinstance(table.get("Columns"), list)):
            raise FabricError("Incomplete Kusto response.")
        names = [column.get("ColumnName") if isinstance(column, dict) else None for column in table["Columns"]]
        if (any(not isinstance(name, str) or not name for name in names)
                or any(not isinstance(row, list) or len(row) != len(names) for row in table["Rows"])):
            raise FabricError("Malformed Kusto result rows.")
        if table.get("TableName") == "QueryStatus" or (index and "Severity" in names and "StatusCode" in names):
            if "Severity" not in names:
                raise FabricError("Malformed Kusto query status.")
            severity = names.index("Severity")
            if any(type(row[severity]) is not int or row[severity] <= 2 for row in table["Rows"]):
                raise FabricError("Kusto reported a partial query failure.")
        if table.get("TableName") == "QueryCompletionInformation" and "StatusCode" in names:
            code = names.index("StatusCode")
            if any(row[code] != 0 for row in table["Rows"]):
                raise FabricError("Kusto did not complete the query.")
    return tables


def kusto_table(client, uri, database, text, mgmt=False):
    """Read the complete primary result, retaining Kusto column types."""
    url = kusto_management_url(uri)
    body = {"db": database, "csl": text}
    if mgmt:
        if not text.startswith(".show "):
            raise FabricError("Only .show commands are allowed for management checks.")
    else:
        url = url.removesuffix("/mgmt") + "/query"
        body["properties"] = {"Options": {"request_readonly": True, "servertimeout": "00:00:40"}}
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": "Bearer " + client.kusto_token_provider(),
        "Content-Type": "application/json; charset=utf-8", "Accept": "application/json"})
    try:
        with client.opener.open(request, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise FabricError(f"Kusto rejected a check (HTTP {exc.code}). Verify database and source access.") from exc
    except (OSError, ValueError) as exc:
        raise FabricError("Cannot read from the Fabric Kusto endpoint. Check connectivity and permissions.") from exc
    tables = checked_kusto_tables(payload)
    if not tables or tables[0].get("TableName") in (
            "QueryStatus", "QueryCompletionInformation", "TableOfContents", "ExtendedProperties"):
        raise FabricError("Kusto returned no complete result table.")
    return tables[0]


def kusto_rows(client, uri, database, text, mgmt=False):
    """Read the primary result from a query or a .show command."""
    table = kusto_table(client, uri, database, text, mgmt=mgmt)
    names = [column["ColumnName"] for column in table["Columns"]]
    if not names or len(set(names)) != len(names):
        raise FabricError("Missing or duplicate Kusto result columns.")
    return [dict(zip(names, row)) for row in table["Rows"]]


def database_role_expression(role):
    # Fabric can qualify a role with the item ID returned by current_database(), not the display name.
    return (f'iff(Role =~ strcat("Database ", current_database(), " {role}"), '
            f'"Database {role}", Role)')


def has_database_admin(client, uri, database):
    if not valid_kusto_name(database):
        raise FabricError("Invalid database name for the role check.")
    query = (f".show database ['{database}'] principal roles\n"
             f"| project Role = {database_role_expression('Admin')}")
    roles = kusto_rows(client, uri, database, query, mgmt=True)
    admin_roles = {"Database Admin", f"Database {database} Admin", "DatabaseAdmin", "AllDatabasesAdmin",
                   "All Databases Admin"}
    return any(row.get("Role") in admin_roles for row in roles)


class FabricClient:
    def __init__(self, token_provider=azure_cli_token, opener=None, sleep=time.sleep, clock=time.monotonic,
                 kusto_token_provider=None, request_headers=None):
        self.token_provider = token_provider
        self.request_headers = dict(request_headers or {})
        self.kusto_token_provider = kusto_token_provider or (
            lambda: azure_cli_token("https://kusto.kusto.windows.net")
        )
        self.opener = opener or urllib.request.build_opener(NoRedirect)
        self.sleep = sleep
        self.clock = clock

    def execute_schema_commands(self, query_service_uri, database_name, commands):
        url = kusto_management_url(query_service_uri)
        for command in commands:
            request = urllib.request.Request(
                url, data=json.dumps({"db": database_name, "csl": command}).encode(),
                method="POST", headers={
                    "Authorization": "Bearer " + self.kusto_token_provider(),
                    "Content-Type": "application/json; charset=utf-8",
                    "Accept": "application/json",
                },
            )
            try:
                with self.opener.open(request, timeout=60) as response:
                    content = response.read()
                    if content:
                        checked_kusto_tables(json.loads(content))
            except urllib.error.HTTPError as exc:
                exc.close()
                command_name = command.splitlines()[0][:120]
                raise FabricError(f"Kusto rejected schema command {command_name!r} (HTTP {exc.code}).") from exc
            except ValueError as exc:
                raise FabricError("Invalid response to a Kusto schema command.") from exc
            except urllib.error.URLError as exc:
                raise FabricError("Cannot reach the Fabric Kusto endpoint. Check database permissions and connectivity.") from exc

    def request(self, method, path, body=None):
        url = validate_api_url(path)
        endpoint = urllib.parse.urlsplit(url)
        operation = f"{method} {endpoint.path}"
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(5):
            request = urllib.request.Request(url, data=data, method=method, headers={
                **self.request_headers,
                "Authorization": "Bearer " + self.token_provider(),
                "Content-Type": "application/json",
            })
            try:
                with self.opener.open(request, timeout=60) as response:
                    content = response.read()
                    return response.status, response.headers, json.loads(content) if content else {}
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 4:
                    retry_delay = delay_seconds(exc.headers)
                    exc.close()
                    self.sleep(retry_delay)
                    continue
                try:
                    error_code = fabric_error_code(json.loads(exc.read()))
                except ValueError:
                    error_code = "UnknownError"
                finally:
                    exc.close()
                if exc.code == 403:
                    error = FabricForbidden
                elif (exc.code == 404 and error_code == "NotFound" and method == "GET"
                      and re.fullmatch(r"/v1/operations/[^/]+/?", endpoint.path)):
                    error = FabricOperationNotFound
                else:
                    error = FabricError
                raise error(f"Fabric HTTP {exc.code} ({error_code}) for {operation}; check tenant permissions, "
                            "capacity state and API prerequisites.", error_code=error_code) from exc
            except (OSError, http.client.HTTPException) as exc:
                detail, transient = network_error_details(exc, endpoint.netloc)
                if method == "GET" and transient and attempt < 2:
                    delay = 2 ** attempt
                    print(f"Fabric {operation}: {detail} Retrying in {delay}s.", file=sys.stderr)
                    self.sleep(delay)
                    continue
                if method != "GET":
                    detail += " The request may have taken effect. Check existing resources before retrying."
                raise FabricError(f"Cannot reach the Fabric API for {operation}. {detail}") from exc

    def list_all(self, path):
        items = []
        visited = set()
        url = initial_url = validate_api_url(path)
        separator = "&" if "?" in initial_url else "?"
        while True:
            status, _, page = self.request("GET", url)
            if (status != 200 or not isinstance(page, dict) or not isinstance(page.get("value"), list)
                    or not all(isinstance(item, dict) for item in page["value"])):
                raise FabricError("Fabric returned an invalid list response; cannot determine existing resources.")
            items.extend(page["value"])
            uri, token = page.get("continuationUri"), page.get("continuationToken")
            if any(value is not None and not isinstance(value, str) for value in (uri, token)):
                raise FabricError("Fabric returned invalid pagination metadata.")
            if not uri and not token:
                return items
            if uri:
                continuation = urllib.parse.urlsplit(validate_api_url(uri))
                if continuation.path.casefold() != urllib.parse.urlsplit(initial_url).path.casefold():
                    raise FabricError("Fabric pagination changed the requested resource.")
                if not token:
                    tokens = urllib.parse.parse_qs(continuation.query, keep_blank_values=True).get("continuationToken", [])
                    token = tokens[0] if len(tokens) == 1 else None
            if not token or token in visited:
                raise FabricError("Fabric returned a missing or repeated pagination token.")
            visited.add(token)
            # Fabric can omit the original connection, scope or type filters from continuationUri.
            url = initial_url + separator + urllib.parse.urlencode({"continuationToken": token})

    def mutate(self, method, path, body, result=False, *, expected_status=None):
        status, headers, payload = self.request(method, path, body)
        if status != 202:
            if expected_status is not None and status != expected_status:
                raise FabricError(f"Unexpected Fabric HTTP {status}; expected {expected_status} or 202. "
                                  "Check existing resources before retrying.")
            return payload
        operation_url = headers.get("Location")
        if not operation_url:
            operation_id = headers.get("x-ms-operation-id")
            if not operation_id:
                raise FabricError("Fabric accepted the request without an operation URL. Inspect the workspace before retrying.")
            operation_url = API_ROOT + "/operations/" + str(uuid.UUID(operation_id))
        operation_url = trusted_operation_url(operation_url)
        deadline = self.clock() + 900
        while self.clock() < deadline:
            self.sleep(delay_seconds(headers))
            _, headers, operation = self.request("GET", operation_url)
            state = operation.get("status")
            if state == "Succeeded":
                if result:
                    _, _, payload = self.request("GET", operation_url.rstrip("/") + "/result")
                    return payload
                return {}
            if state in ("Failed", "Cancelled", "Canceled"):
                error_code = fabric_error_code(operation.get("error"))
                raise FabricError(f"Fabric operation {state} ({error_code}). Inspect the Fabric portal and retry "
                                  "after resolving the cause.", error_code=error_code)
        raise FabricError("Fabric operation did not finish within 15 minutes. Inspect the workspace before retrying.")


def unique_named(items, display_name, case_sensitive=True):
    if case_sensitive:
        matches = [item for item in items if item.get("displayName") == display_name]
    else:
        matches = [item for item in items
                   if isinstance(item.get("displayName"), str)
                   and item["displayName"].casefold() == display_name.casefold()]
    if len(matches) > 1:
        raise FabricError(f"More than one accessible item is named {display_name!r}; use unique names or --workspace-id.")
    return matches[0] if matches else None


def definition_part(path, content):
    return {"path": path, "payload": base64.b64encode(content.encode()).decode(), "payloadType": "InlineBase64"}


def database_definition(eventhouse_id, schema):
    properties = {
        "databaseType": "ReadWrite",
        "parentEventhouseItemId": eventhouse_id,
        "oneLakeCachingPeriod": "P1D",
        "oneLakeStandardStoragePeriod": "P30D",
    }
    return {"parts": [
        definition_part("DatabaseProperties.json", json.dumps(properties)),
        definition_part("DatabaseSchema.kql", schema),
    ]}


def split_schema_commands(schema):
    commands = []
    current = []
    for line in schema.splitlines():
        command = line.strip()
        if not command or command.startswith("//"):
            continue
        if command.startswith("."):
            if current:
                commands.append("\n".join(current))
            current = [command]
        elif current:
            current.append(line.rstrip())
        else:
            raise FabricError("Schema content must start with a Kusto management command.")
    if current:
        commands.append("\n".join(current))
    return commands


def workspace_assignments(client, path, principals, *, managed_identity_label=None):
    try:
        roles = client.list_all(path)
    except FabricForbidden as exc:
        raise FabricError(f"Workspace role listing requires Member or Admin, not Contributor alone. {exc}") from exc

    assignments = {}
    for assignment in roles:
        principal = assignment.get("principal")
        if not isinstance(principal, dict) or not isinstance(principal.get("id"), str) or not principal["id"]:
            raise FabricError("Fabric returned a workspace role assignment without a principal ID.")
        principal_id = principal["id"].lower()
        if principal_id not in principals:
            continue
        expected = principals[principal_id]
        if expected == "ServicePrincipal":
            target = managed_identity_label or "the service principal for AZURE_DEPLOYMENT_APP_ID"
        else:
            target = "FABRIC_ADMIN_PRINCIPAL_ID"
        if principal_id in assignments:
            raise FabricError(f"Multiple workspace role assignments for {target}. "
                              "Review this principal in the Fabric workspace's Manage access list before retrying.")
        actual = principal.get("type")
        if actual != expected:
            if expected == "ServicePrincipal":
                hint = ("Check the managed identity's object ID and tenant." if managed_identity_label
                        else "Check the deployment application's client ID and tenant.")
            elif actual in ("User", "Group"):
                hint = f"If this is the intended administrator, set FABRIC_ADMIN_PRINCIPAL_TYPE={actual}."
            else:
                hint = "Use the Entra object ID of a user or security group, not the workspace identity."
            if actual not in ("User", "Group", "ServicePrincipal", "ServicePrincipalProfile", "EntireTenant"):
                actual = "an unknown principal type"
            raise FabricError(f"Fabric reports {actual} for {target}; expected {expected}. {hint}")
        assignments[principal_id] = assignment
    return assignments


def workspace_role_plan(client, workspace_id, deployment_id, admin_id, admin_type):
    path = f"/workspaces/{workspace_id}/roleAssignments"
    principals = {admin_id: admin_type, deployment_id: "ServicePrincipal"}
    expected = {admin_id: "Admin", deployment_id: "Contributor"}
    current = workspace_assignments(client, path, principals)
    changes = []
    for principal_id, kind in principals.items():
        role = expected[principal_id]
        assignment = current.get(principal_id)
        if assignment is None:
            changes.append(("POST", path, {"principal": {"id": principal_id, "type": kind}, "role": role}))
            continue
        existing = assignment.get("role")
        if existing == role or (principal_id == deployment_id and existing in ("Member", "Admin")):
            expected[principal_id] = existing
            continue
        if existing not in ("Viewer", "Contributor", "Member"):
            raise FabricError("Unknown existing workspace role. Review workspace access before retrying.")
        try:
            assignment_id = str(uuid.UUID(str(assignment.get("id"))))
        except ValueError as exc:
            raise FabricError("Cannot upgrade a workspace role without a valid assignment ID.") from exc
        changes.append(("PATCH", f"{path}/{assignment_id}", {"role": role}))
    return changes, principals, expected


def ensure_workspace_roles(client, workspace_id, deployment_id, admin_id, admin_type):
    changes, principals, expected = workspace_role_plan(client, workspace_id, deployment_id, admin_id, admin_type)
    if changes:
        for method, url, body in changes:
            client.mutate(method, url, body)
        verified = workspace_assignments(client, f"/workspaces/{workspace_id}/roleAssignments", principals)
        for principal_id, role in expected.items():
            if verified.get(principal_id, {}).get("role") != role:
                raise FabricError(f"Fabric did not confirm workspace {role} for the {principals[principal_id]}. "
                                  "Review workspace access and retry.")


def ensure_grafana_viewer(client, workspace_id, principal_id):
    path = f"/workspaces/{workspace_id}/roleAssignments"
    principal_id = principal_id.lower()
    assignments = workspace_assignments(client, path, {principal_id: "ServicePrincipal"},
                                        managed_identity_label="the Grafana managed identity")
    if principal_id not in assignments:
        client.mutate("POST", path, {
            "principal": {"id": principal_id, "type": "ServicePrincipal"},
            "role": "Viewer",
        })
        return

    role = assignments[principal_id].get("role")
    if role in ("Contributor", "Member", "Admin"):
        print(f"Warning: Grafana identity already has the {role} workspace role. Leaving it unchanged. "
              "Viewer is sufficient for dashboards; review Manage access in Fabric.", file=sys.stderr)
    elif role != "Viewer":
        raise FabricError("Unknown Grafana workspace role. Review workspace access in Fabric before retrying.")


def deployment_principal(azure, app_id, admin_id):
    deployment_id = find_service_principal_id(azure, app_id)
    if not deployment_id:
        raise FabricError("No service principal for AZURE_DEPLOYMENT_APP_ID in the selected tenant.")
    if admin_id in (deployment_id, app_id):
        raise FabricError("The Fabric admin must be a separate Entra user or group object ID.")
    return deployment_id


def validate_workspace_name(name):
    if not isinstance(name, str) or not name.strip() or re.search(r"[\x00-\x1f\x7f-\x9f]", name):
        raise FabricError("Invalid WORKSPACE_NAME. Use a nonblank, plain-text Fabric workspace name without "
                          "control characters. For an existing workspace, verify its ID and display name before retrying.")


def find_workspace_id(client, args):
    if args.workspace_name is not None or not args.workspace_id:
        validate_workspace_name(args.workspace_name)
    if args.workspace_id:
        return args.workspace_id
    workspaces = client.list_all("/workspaces")
    if any(not item.get("displayName") or not item.get("id") for item in workspaces):
        raise FabricError("Fabric returned an incomplete workspace list. Check the target before retrying.")
    workspace = unique_named(workspaces, args.workspace_name, case_sensitive=False)
    if workspace:
        return workspace["id"]
    if getattr(args, "workspace_identity_principal_id", None):
        raise FabricError("No matching workspace for the pinned Event Hubs receiver. For a new workspace, "
                          "unset FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID and enable Workspace Identity setup.")
    return None


def workspace_principal(workspace, workspace_id):
    if workspace.get("id", "").lower() != workspace_id.lower():
        raise FabricError("Fabric returned a different workspace for the requested identity.")
    identity = workspace.get("workspaceIdentity")
    if identity is None:
        return None
    try:
        principal = str(uuid.UUID(str(identity["servicePrincipalId"])))
        uuid.UUID(str(identity["applicationId"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise FabricError("Incomplete Fabric workspace identity. Check provisioning before retrying.") from exc
    return principal


def verify_workspace(client, workspace_id, args):
    _, _, workspace = client.request("GET", "/workspaces/" + workspace_id)
    validate_workspace_name(workspace.get("displayName"))
    if (workspace.get("id", "").lower() != workspace_id.lower()
            or (args.workspace_name is not None and workspace.get("displayName") != args.workspace_name)):
        raise FabricError("The selected workspace does not match the requested ID and name.")
    if (workspace.get("capacityId") or "").lower() != args.capacity_id.lower():
        raise FabricError("Existing workspace is not on the requested capacity. Assign it deliberately in Fabric or choose a new workspace; this script never migrates a workspace.")
    identity_id = getattr(args, "workspace_identity_principal_id", None)
    if identity_id:
        principal = workspace_principal(workspace, workspace_id)
        if not principal:
            raise FabricError("The selected workspace has no workspace identity. Run 'unset FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID' "
                              "and use AZMON_AUTH_MODE=WorkspaceIdentity with ENABLE_AZMON_IDENTITY=true to provision it.")
        if principal != identity_id.lower():
            raise FabricError("FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID does not match the selected workspace identity. "
                              f"Event Hubs needs its service principal object ID ({principal}), not an application ID. "
                              "Verify the workspace, then correct the ID or run 'unset FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID' "
                              "in Bash for automatic discovery.")
    return workspace


def ensure_workspace(client, args):
    deployment_id = None
    if getattr(args, "deployment_app_id", None):
        deployment_id = deployment_principal(azure_json, args.deployment_app_id, args.admin_principal_id)
    workspace_id = find_workspace_id(client, args)
    if not workspace_id:
        workspace = client.mutate("POST", "/workspaces", {
            "displayName": args.workspace_name,
            "capacityId": args.capacity_id,
            "description": "Dedicated OpenTelemetry and Fabric observability demonstration.",
        }, result=True)
        workspace_id = workspace["id"]
    verify_workspace(client, workspace_id, args)
    if deployment_id:
        ensure_workspace_roles(client, workspace_id, deployment_id, args.admin_principal_id, args.admin_principal_type)
    return workspace_id


def find_database(client, path, args, eventhouse_created):
    use_default = args.database_name.casefold() == args.eventhouse_name.casefold()
    # Fabric's default child can appear in the listing after Eventhouse creation completes.
    delays = (0, 5, 10, 15) if use_default and eventhouse_created else (0,)
    for delay in delays:
        if delay:
            client.sleep(delay)
        database = unique_named(client.list_all(path), args.database_name, case_sensitive=False)
        if database is not None:
            return database
    if use_default:
        raise FabricError(
            f"The default KQL database {args.database_name!r} is not visible. "
            "Check provisioning, permissions and the database name before retrying. "
            "If the database was renamed, specify its current name with --database-name."
        )
    return None


def bootstrap(client, args, schema):
    schema_commands = split_schema_commands(schema)
    # Seed a newly created database with one supported item-definition command.
    # Apply the complete versioned schema through the Kusto management endpoint.
    initial_table = next(
        (command for command in schema_commands if command.startswith(".create-merge table ")),
        None,
    )
    if not initial_table:
        raise FabricError("Schema must define at least one table before it can be applied.")

    workspace_id = ensure_workspace(client, args)
    base = "/workspaces/" + workspace_id

    eventhouse = unique_named(client.list_all(base + "/eventhouses"), args.eventhouse_name)
    eventhouse_created = eventhouse is None
    if eventhouse is None:
        eventhouse = client.mutate("POST", base + "/eventhouses", {
            "displayName": args.eventhouse_name,
            "description": "OpenTelemetry logs, metrics and traces demonstration.",
            "creationPayload": {"minimumConsumptionUnits": 0},
        }, result=True)

    database = find_database(client, base + "/kqlDatabases", args, eventhouse_created)
    existing_database = not eventhouse_created and database is not None
    if database is None:
        database = client.mutate("POST", base + "/kqlDatabases", {
            "displayName": args.database_name,
            "description": "Synthetic OpenTelemetry demonstration data.",
            "definition": database_definition(eventhouse["id"], initial_table),
        }, result=True)

    database_id = database["id"]
    status, _, database = client.request("GET", base + "/kqlDatabases/" + database_id)
    if (status != 200 or not isinstance(database, dict) or database.get("id") != database_id
            or not isinstance(database.get("displayName"), str)
            or database["displayName"].casefold() != args.database_name.casefold()):
        raise FabricError("Cannot verify the selected KQL database ID and name.")
    properties = database.get("properties")
    if not isinstance(properties, dict) or properties.get("parentEventhouseItemId") != eventhouse["id"]:
        raise FabricError("Cannot verify the database belongs to the selected Eventhouse.")
    uri = properties.get("queryServiceUri")
    if not uri:
        raise FabricError("The database exists but its query endpoint is not available yet. Wait for provisioning, then rerun to reuse the existing items.")
    kusto_management_url(uri)

    if args.grafana_principal_id:
        ensure_grafana_viewer(client, workspace_id, args.grafana_principal_id)
    if not existing_database or args.update_schema:
        client.execute_schema_commands(uri, database["displayName"], schema_commands)
    return {
        "workspaceId": workspace_id,
        "eventhouseId": eventhouse["id"],
        "databaseItemId": database_id,
        "databaseName": database["displayName"],
        "queryServiceUri": uri,
        "ingestionServiceUri": properties.get("ingestionServiceUri", ""),
        "existingDatabaseSchemaUpdated": existing_database and args.update_schema,
    }


def uuid_argument(value):
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected a UUID, not an Azure ARM resource ID.") from exc


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list-capacities", action="store_true", help="List accessible Fabric capacities and exit; makes no changes.")
    mode.add_argument("--workspace-only", action="store_true",
                      help="Create or reuse the workspace, verify both role grants and print only the workspace ID.")
    mode.add_argument("--event-hubs-receiver", action="store_true",
                      help="Read the verified workspace identity object ID for Event Hubs without making changes.")
    parser.add_argument("--capacity-id", type=uuid_argument, help="Fabric capacity UUID, not the Azure ARM ID.")
    parser.add_argument("--workspace-id", type=uuid_argument, help="Use this existing dedicated demo workspace instead of finding one by name.")
    parser.add_argument("--workspace-name", help="Workspace display name; checked against --workspace-id if both are supplied.")
    parser.add_argument("--deployment-app-id", type=uuid_argument,
                        help="Client ID of the existing deployment application. Grants at least workspace Contributor.")
    parser.add_argument("--admin-principal-id", type=uuid_argument, help="Entra user or group object ID for workspace Admin.")
    parser.add_argument("--admin-principal-type", choices=("User", "Group"), default="User")
    parser.add_argument("--workspace-identity-principal-id", type=uuid_argument,
                        help="Require this existing workspace identity object ID for Event Hubs.")
    parser.add_argument("--eventhouse-name", default="Observability")
    parser.add_argument("--database-name", help="Defaults to the Eventhouse name. Specify a different name for a separate KQL database.")
    parser.add_argument("--schema-file", type=Path, default=REPO_ROOT / "fabric/schema.kql")
    parser.add_argument("--update-schema", action="store_true", help="Apply the versioned schema definition to an existing database. Review schema and retention commands first.")
    parser.add_argument("--grafana-principal-id", type=uuid_argument,
                        help="Grafana managed identity object ID. Grants Viewer if missing; warns and keeps broader workspace roles.")
    args = parser.parse_args()
    if args.database_name is None:
        args.database_name = args.eventhouse_name
    if args.workspace_name is None and not args.workspace_id:
        args.workspace_name = "fabric-rti-observability"
    if not args.list_capacities and not args.capacity_id:
        parser.error("--capacity-id is required unless --list-capacities is specified")
    if args.event_hubs_receiver and not args.workspace_id:
        parser.error("--event-hubs-receiver requires --workspace-id")
    if args.workspace_only or args.deployment_app_id or args.admin_principal_id:
        if args.list_capacities or args.event_hubs_receiver or not (args.deployment_app_id and args.admin_principal_id):
            parser.error("Workspace grants require both --deployment-app-id and --admin-principal-id outside read-only modes")
    for name in (args.eventhouse_name, args.database_name):
        if not valid_kusto_name(name):
            parser.error("Eventhouse and database names may contain only letters, digits, underscores, periods and hyphens")
    return args


def main():
    args = parse_args()
    skill = "azmon-mirroredcatalogs-operations-cli" if args.event_hubs_receiver else "eventhouse-cli"
    client = FabricClient(request_headers={"x-ms-fabric-skill": skill})
    try:
        if args.list_capacities:
            capacities = client.list_all("/capacities")
            print(json.dumps([{key: item.get(key) for key in ("id", "displayName", "sku", "state", "region")} for item in capacities], indent=2))
            return 0
        if args.workspace_only:
            print(ensure_workspace(client, args))
            return 0
        if args.event_hubs_receiver:
            workspace = verify_workspace(client, args.workspace_id, args)
            principal = workspace_principal(workspace, args.workspace_id)
            if not principal:
                raise FabricError("No Fabric workspace identity available for the Event Hubs receiver after setup.")
            print(principal)
            return 0
        schema = args.schema_file.read_text()
        result = bootstrap(client, args, schema)
        print(json.dumps(result, indent=2))
        return 0
    except (FabricError, OSError, ValueError, KeyError) as exc:
        print(f"Bootstrap stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
