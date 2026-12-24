#!/usr/bin/env python3
"""Create or reuse an Azure Monitor mirror and optionally sync its accelerated Eventhouse shortcuts."""

import argparse
import base64
import binascii
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


import azmon
from azmon import SOURCE_TYPE
from azure_deployment import bootstrap

AIOPS_TABLES = ("AppRequests", "AppTraces", "ContainerLogV2")
ONELAKE = "onelake.dfs.fabric.microsoft.com"
TABLE_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,1023}")
SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/mirroredCatalog/"
    "definition/mirroredCatalogDefinition/1.0.0/schema.json"
)


class EmptyRootDiscovery(bootstrap.FabricError):
    """Fabric listed a selectable root but returned no source tables."""


class FirstSyncPending(bootstrap.FabricError):
    """The catalog has not reported a first sync, so no table status can be verified yet."""


def verify_identity(app_id, tenant_id):
    account = bootstrap.azure_json("account", "show")
    if app_id is None:
        azmon.verify_user(account["user"])
        if account["tenantId"].lower() != tenant_id.lower():
            raise bootstrap.FabricError("The Azure CLI user is not signed in to the configured Fabric tenant.")
    elif (account.get("user", {}).get("type") != "servicePrincipal"
            or account.get("user", {}).get("name", "").lower() != app_id.lower()
            or account.get("tenantId", "").lower() != tenant_id.lower()):
        raise bootstrap.FabricError("Azure CLI is not signed in as the expected service principal and tenant.")


def resolve_source_workspace(name, resource_group, subscription):
    executable = shutil.which("az")
    if not executable:
        raise bootstrap.FabricError("Azure CLI was not found on PATH.")
    try:
        result = subprocess.run(
            [executable, "monitor", "log-analytics", "workspace", "show",
             "--workspace-name", name, "--resource-group", resource_group,
             "--subscription", subscription, "--query", "customerId",
             "--output", "tsv", "--only-show-errors"],
            check=True, capture_output=True, text=True,
        )
    except OSError as exc:
        raise bootstrap.FabricError("Cannot start Azure CLI.") from exc
    except subprocess.CalledProcessError as exc:
        raise bootstrap.FabricError(
            f"Azure CLI could not resolve the Log Analytics workspace (exit code {exc.returncode}); "
            "check its name, resource group, subscription, and access."
        ) from exc
    try:
        return bootstrap.uuid_argument(result.stdout.strip())
    except argparse.ArgumentTypeError as exc:
        raise bootstrap.FabricError("Azure CLI did not return a valid Log Analytics workspace ID.") from exc


def list_pages(client, path):
    items = []
    current = path
    seen = set()
    while current:
        url = bootstrap.validate_api_url(current)
        if url in seen:
            raise bootstrap.FabricError("Fabric returned a repeated pagination URL.")
        seen.add(url)
        _, _, page = client.request("GET", url)
        if not isinstance(page, dict) or not isinstance(page.get("value"), list):
            raise bootstrap.FabricError("Fabric returned an invalid list response.")
        items.extend(page["value"])
        continuation = page.get("continuationUri")
        token = page.get("continuationToken")
        if continuation:
            current = bootstrap.validate_api_url(continuation)
        elif token:
            separator = "&" if "?" in path else "?"
            current = path + separator + urllib.parse.urlencode({"continuationToken": token})
        else:
            current = None
    return items


def find_connection(client, source_workspace_id, mode=azmon.DEFAULT_AUTH_MODE):
    connection = azmon.matching_connection(list_pages(client, "/connections"), source_workspace_id, mode)
    if not connection:
        raise bootstrap.FabricError(
            f"No matching {mode} connection is visible to the signed-in identity. "
            "It may not exist, or the identity may lack a connection role."
        )
    try:
        connection_id = bootstrap.uuid_argument(connection["id"])
    except (KeyError, argparse.ArgumentTypeError) as exc:
        raise bootstrap.FabricError("The matching connection has no valid ID.") from exc
    print(f"Found connection: {connection['displayName']} ({connection_id})", flush=True)
    return connection_id


def resolve_target(args, client):
    if args.log_analytics_workspace is not None:
        if not args.log_analytics_workspace.strip():
            raise bootstrap.FabricError("The Log Analytics workspace name cannot be empty.")
        if not args.resource_group or not args.subscription:
            raise bootstrap.FabricError(
                "Workspace-name lookup requires --resource-group and --subscription "
                "(or LOG_ANALYTICS_RESOURCE_GROUP and AZURE_SUBSCRIPTION_ID)."
            )
        print("Resolving Log Analytics workspace...", flush=True)
        source_id = resolve_source_workspace(
            args.log_analytics_workspace, args.resource_group, args.subscription
        )
        if args.source_workspace_id and args.source_workspace_id.lower() != source_id.lower():
            raise bootstrap.FabricError("The supplied source workspace ID does not match the workspace name.")
        args.source_workspace_id = source_id
        if not args.connection_id:
            print("Finding an existing Azure Monitor connection...", flush=True)
            args.connection_id = find_connection(client, source_id, args.auth_mode)
        args.name = args.name or os.environ.get("AZMON_CATALOG_NAME") or f"azmon-{args.log_analytics_workspace}-mirrored-catalog"
    else:
        args.source_workspace_id = args.source_workspace_id or bootstrap.uuid_argument(
            os.environ.get("LOG_ANALYTICS_WORKSPACE_ID", "a1837b7d-3358-4d2d-9f7d-9b478f57b826")
        )
        args.connection_id = args.connection_id or bootstrap.uuid_argument(
            os.environ.get("AZMON_CONNECTION_ID", "43671e9f-32c0-45af-a2ed-2e29e47baa8a")
        )
        args.name = args.name or os.environ.get("AZMON_CATALOG_NAME", "azmon-law-mirrored-catalog")


def discover_aiops(client, workspace_path, connection_id, scope):
    def namespace(value):
        if not isinstance(value, list) or any(
                not isinstance(part, str) or not part.strip() or "*" in part for part in value):
            raise bootstrap.FabricError("Missing or invalid discovery namespace.")
        return value

    base = workspace_path + "/catalogmirroring/"
    query = urllib.parse.urlencode({"connectionId": connection_id, "recursive": "true"})
    pending = list_pages(client, base + "scopes?" + query)
    selected = []
    while pending:
        node = pending.pop()
        if not isinstance(node, dict) or not isinstance(node.get("children") or [], list):
            raise bootstrap.FabricError("Invalid scope discovery.")
        if namespace(node.get("fullyQualifiedScope")) == scope:
            selected.append(node)
        pending.extend(node.get("children") or [])
    if len(selected) != 1 or selected[0].get("isSelectable") != "Selectable":
        raise bootstrap.FabricError("The requested scope is missing, ambiguous or not selectable.")
    query = urllib.parse.urlencode({"connectionId": connection_id, "scope": scope or [""]}, doseq=True)
    tables = list_pages(client, base + "tables?" + query)
    found = {}
    for table in tables:
        if not isinstance(table, dict) or not isinstance(table.get("name"), str) or not table["name"].strip():
            raise bootstrap.FabricError("Invalid table discovery.")
        name = table["name"]
        if not any(name.casefold() == target.casefold() for target in AIOPS_TABLES):
            continue
        path = namespace(table.get("fullyQualifiedScope"))
        if name not in AIOPS_TABLES or name in found or not path or path[:len(scope)] != scope:
            raise bootstrap.FabricError("Ambiguous or out-of-scope AIOps table discovery.")
        found[name] = {"source": {"typeProperties": {"fullyQualifiedScope": path, "tableName": name}}}
    missing = [name for name in AIOPS_TABLES if name not in found]
    if missing:
        raise bootstrap.FabricError("Required tables not discovered: " + ", ".join(missing))
    return [found[name] for name in AIOPS_TABLES]


def catalog_definition(connection_id, scope=None, mounted=None):
    definition = {
        "$schema": SCHEMA,
        "properties": {
            "source": {
                "type": SOURCE_TYPE,
                "typeProperties": {"connectionId": connection_id, "scope": scope or []},
            }
        },
    }
    if mounted is not None:
        definition["properties"]["mountedTables"] = mounted
    return {
        "format": "MirroredCatalogDefinition",
        "parts": [bootstrap.definition_part("MirroredCatalogDefinition.json", json.dumps(definition))],
    }


def read_definition(client, catalog_path):
    response = client.mutate("POST", catalog_path + "/getDefinition", None, result=True)
    definition_response = response.get("definition")
    if not isinstance(definition_response, dict) or not isinstance(definition_response.get("parts"), list):
        raise bootstrap.FabricError("Fabric returned an invalid mirrored catalog definition.")
    parts = definition_response["parts"]
    if any(not isinstance(part, dict) for part in parts):
        raise bootstrap.FabricError("Fabric returned an invalid mirrored catalog definition.")
    matches = [part for part in parts if part.get("path") == "MirroredCatalogDefinition.json"]
    if len(matches) != 1 or matches[0].get("payloadType") != "InlineBase64":
        raise bootstrap.FabricError("The existing mirrored catalog has an unsupported definition.")
    try:
        definition = json.loads(base64.b64decode(matches[0]["payload"], validate=True))
    except (KeyError, ValueError, binascii.Error) as exc:
        raise bootstrap.FabricError("The mirrored catalog definition could not be decoded.") from exc
    if not isinstance(definition, dict):
        raise bootstrap.FabricError("The mirrored catalog definition is invalid.")
    return definition


def matches_root(definition, connection_id):
    properties = definition.get("properties", {})
    if not isinstance(properties, dict):
        raise bootstrap.FabricError("The mirrored catalog definition has invalid properties.")
    source = properties.get("source", {})
    if not isinstance(source, dict):
        raise bootstrap.FabricError("The mirrored catalog definition has an invalid source.")
    details = source.get("typeProperties", {})
    if not isinstance(details, dict):
        raise bootstrap.FabricError("The mirrored catalog definition has invalid source properties.")
    return (
        source.get("type") == SOURCE_TYPE
        and str(details.get("connectionId", "")).lower() == connection_id.lower()
        and details.get("scope") == []
        and "mountedTables" not in properties
    )


def verify_aiops_catalog(client, path, catalog_id, args, mounted):
    _, _, item = client.request("GET", path)
    metadata = item.get("properties") or {}
    if (item.get("id", "").lower() != catalog_id or item.get("displayName") != args.name
            or item.get("workspaceId", "").lower() != args.workspace_id or item.get("type") != "MirroredCatalog"
            or metadata.get("sourceType") != SOURCE_TYPE or metadata.get("scope") != args.scope
            or metadata.get("connectionId", "").lower() != args.connection_id):
        raise bootstrap.FabricError("Catalog target, source, connection or scope mismatch. Inspect the item manually.")
    properties = read_definition(client, path).get("properties")
    if not isinstance(properties, dict):
        raise bootstrap.FabricError("Missing catalog properties.")
    source = properties.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("typeProperties"), dict):
        raise bootstrap.FabricError("Invalid catalog definition source.")
    details = source["typeProperties"]
    actual = properties.get("mountedTables")
    tables_match = ("mountedTables" not in properties if mounted is None else
                    isinstance(actual, list) and len(actual) == len(mounted)
                    and all(table in actual for table in mounted))
    if (source.get("type") != SOURCE_TYPE or str(details.get("connectionId")).lower() != args.connection_id
            or details.get("scope") != args.scope or not tables_match):
        raise bootstrap.FabricError("Catalog definition does not match the exact AIOps binding. No automatic repair.")


def verify_eventhouse_target(client, workspace_id, target):
    fields = ("workspaceId", "eventhouseId", "databaseItemId", "databaseName", "queryServiceUri")
    if not isinstance(target, dict) or not all(isinstance(target.get(key), str) and target[key] for key in fields):
        raise bootstrap.FabricError("Expected the Eventhouse target JSON from bootstrap-fabric.py.")
    try:
        database_id = bootstrap.uuid_argument(target["databaseItemId"])
        eventhouse_id = bootstrap.uuid_argument(target["eventhouseId"])
    except argparse.ArgumentTypeError as exc:
        raise bootstrap.FabricError("Invalid database or Eventhouse ID in the bootstrap output.") from exc
    uri = target["queryServiceUri"]
    bootstrap.kusto_management_url(uri)
    if (target["workspaceId"].lower() != workspace_id or not re.fullmatch(r"[A-Za-z0-9_.-]+", target["databaseName"])
            or urllib.parse.urlsplit(uri).path not in ("", "/")):
        raise bootstrap.FabricError("Unexpected Eventhouse workspace, database name or query endpoint.")
    _, _, item = client.request("GET", f"/workspaces/{workspace_id}/kqlDatabases/{database_id}")
    properties = item.get("properties") or {}
    if (str(item.get("id")).lower() != database_id or str(item.get("workspaceId")).lower() != workspace_id
            or item.get("displayName") != target["databaseName"]
            or str(properties.get("parentEventhouseItemId")).lower() != eventhouse_id
            or properties.get("databaseType") != "ReadWrite"
            or str(properties.get("queryServiceUri")).rstrip("/") != uri.rstrip("/")):
        raise bootstrap.FabricError("The writable KQL database and parent Eventhouse must match the bootstrap output.")


def onelake_directories(client, workspace_id, directory):
    """List only immediate directories, following DFS continuation tokens on the same host."""
    params = {"resource": "filesystem", "recursive": "false", "directory": directory}
    headers = {"Authorization": "Bearer " + bootstrap.azure_cli_token("https://storage.azure.com/"),
               "x-ms-version": "2023-08-03", "Accept": "application/json"}
    seen, children = set(), set()
    while True:
        url = f"https://{ONELAKE}/{workspace_id}?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers=headers)
        try:
            with client.opener.open(request, timeout=60) as response:
                page = json.load(response)
                token = response.headers.get("x-ms-continuation")
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 404:
                return set()  # The mirror may not have materialized this directory yet.
            raise bootstrap.FabricError(f"Cannot list the mirrored OneLake tables (HTTP {exc.code}). Check read access.") from exc
        except (OSError, ValueError) as exc:
            raise bootstrap.FabricError("Could not read the mirrored OneLake directory listing.") from exc
        if not isinstance(page, dict) or not isinstance(page.get("paths"), list):
            raise bootstrap.FabricError("Invalid OneLake directory listing.")
        for entry in page["paths"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise bootstrap.FabricError("Invalid OneLake path.")
            if str(entry.get("isDirectory")).lower() == "true":
                parent, _, name = entry["name"].rpartition("/")
                if parent != directory or not name:
                    raise bootstrap.FabricError("Unexpected OneLake path outside the requested directory.")
                children.add(name)
        if not token:
            return children
        if token in seen:
            raise bootstrap.FabricError("OneLake returned a repeated continuation token.")
        seen.add(token)
        params["continuation"] = token


def root_tables(client, workspace_path, connection_id):
    query = urllib.parse.urlencode({"connectionId": connection_id, "scope": ""})
    return list_pages(client, workspace_path + "/catalogmirroring/tables?" + query)


def tables_by_name(rows):
    tables = {}
    seen = set()
    for row in rows:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or not TABLE_PART.fullmatch(name) or name.casefold() in seen:
            raise bootstrap.FabricError("Invalid or ambiguous mirrored table name. Check discovery and namespaces.")
        seen.add(name.casefold())
        tables[name] = row
    return tables


def mirroring_status_url(workspace_id, catalog_id):
    return bootstrap.validate_api_url(f"/workspaces/{workspace_id}/mirroredCatalogs/{catalog_id}/mirroringStatus")


def mirror_running(row, label):
    if not isinstance(row, dict) or row.get("status") not in ("Running", "Stopped", "Failed"):
        raise bootstrap.FabricError(f"Invalid mirroring status for {label}. Check the catalog before retrying.")
    state = row["status"]
    if row.get("error") is not None:
        code = bootstrap.fabric_error_code(row["error"])
        raise bootstrap.FabricError(f"{label} mirroring reported an error (status: {state}, code: {code}). "
                                    "Check the catalog and its connection.")
    if state == "Running":
        return True
    # A newly created mirror may still be stopped before Fabric attempts its first sync.
    if state == "Stopped" and row.get("lastSyncDateTime") is None and row.get("lastUpdateDateTime") is None:
        return False
    raise bootstrap.FabricError(f"{label} mirroring is not running (status: {state}). Check the catalog and its connection.")


def mirror_paths(client, workspace_id, connection_id, catalog_id, apply=False, *, setup_attempt=None):
    """Return verified OneLake paths and any discovered tables deferred by setup."""
    workspace = f"/workspaces/{workspace_id}"
    catalog = f"{workspace}/mirroredCatalogs/{catalog_id}"
    status_url = mirroring_status_url(workspace_id, catalog_id)
    root = f"{catalog_id}/Tables"
    deadline = client.clock() + 900
    retried = False
    while True:
        can_defer = setup_attempt == "final" or (setup_attempt == "initial" and retried)
        response, _, status = client.request("GET", status_url)
        if response != 200:
            raise bootstrap.FabricError(f"Unexpected HTTP {response} for catalog mirroring status.")
        if not mirror_running(status, "Catalog"):
            message = "Catalog is awaiting its first sync (status: Stopped)"
            if can_defer:
                raise FirstSyncPending(message + ".")
        else:
            expected = tables_by_name(root_tables(client, workspace, connection_id))
            mirrored = tables_by_name(list_pages(client, catalog + "/tablesMirroringStatus"))
            if can_defer and not expected and not mirrored:
                raise EmptyRootDiscovery("No Log Analytics tables found for the running catalog.")
            pending = expected.keys() ^ mirrored.keys()
            ready = {}
            for name, row in mirrored.items():
                if not mirror_running(row, f"Table {name}"):
                    pending.add(name)
                    continue
                if not isinstance(row.get("schemaName"), str) or not TABLE_PART.fullmatch(row["schemaName"]):
                    raise bootstrap.FabricError(f"Missing or invalid mirrored schema for {name}.")
                ready[name] = row["schemaName"]

            # Setup can defer missing tables, never unexpected ones outside discovery.
            if expected and (not pending or (can_defer and mirrored.keys() <= expected.keys())):
                schemas = onelake_directories(client, workspace_id, root) if ready else set()
                directories = {schema: onelake_directories(client, workspace_id, f"{root}/{schema}")
                               for schema in set(ready.values()) if schema in schemas}
                paths = {name: f"{root}/{schema}/{name}" for name, schema in ready.items()
                         if name in directories.get(schema, ())}
                pending = expected.keys() - paths.keys()
                if not pending or can_defer:
                    return paths, sorted(pending)
            message = "Mirror discovery, status and OneLake paths are not aligned: " + (
                ", ".join(sorted(pending)) or "no tables discovered")

        remaining = deadline - client.clock()
        if not apply or remaining <= 0 or can_defer:
            raise bootstrap.FabricError(message + ". Check the catalog sync and rerun; no partial registration.")
        print(message + ". Waiting for materialization...", flush=True)
        client.sleep(min(30, remaining))
        retried = True


def parse_metadata(value, name):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError as exc:
        raise bootstrap.FabricError(f"Unreadable external table metadata for {name}.") from exc


def metadata_object(value, name):
    value = parse_metadata(value, name)
    if not isinstance(value, dict):
        raise bootstrap.FabricError(f"Cannot verify external table metadata for {name}.")
    return value


def matches_delta_source(row, workspace, path):
    name = row["TableName"]
    props = metadata_object(row["Properties"], name) if row.get("Properties") is not None else {}
    # Kusto can return a separate dynamic column. Never ignore conflicting source metadata.
    bindings = [value for value in (row.get("ConnectionStrings"), props.get("StorageConnectionStrings"))
                if value is not None]
    abfss = f"abfss://{workspace}@{ONELAKE}/{path};impersonate"
    https = f"https://{ONELAKE}/{workspace}/{path};impersonate"
    return bool(bindings) and all(parse_metadata(value, name) in ([abfss], [https]) for value in bindings)


def shortcut_collection(target):
    return f"/workspaces/{target['workspaceId']}/kqlDatabases/{target['databaseItemId']}/shortcuts"


def shortcut_source(workspace, path):
    catalog_id, relative = path.split("/", 1)
    return {"workspaceId": workspace, "itemId": catalog_id, "path": relative}


def shortcut_acceleration(item, name, expected):
    destination = item.get("target") if isinstance(item, dict) else None
    source = destination.get("oneLake") if isinstance(destination, dict) and destination.get("type") == "OneLake" else None
    if (not isinstance(source, dict) or item.get("name") != name
            or str(source.get("workspaceId")).lower() != expected["workspaceId"].lower()
            or str(source.get("itemId")).lower() != expected["itemId"].lower()
            or source.get("path") not in (expected["path"], "/" + expected["path"])
            or not isinstance(item.get("enableQueryAcceleration"), bool)):
        raise bootstrap.FabricError(f"Cannot verify the KQL table shortcut for {name}. Refusing to change it.")
    return item["enableQueryAcceleration"]


def create_shortcut(client, target, name, path):
    collection = shortcut_collection(target)
    source = shortcut_source(target["workspaceId"], path)
    try:
        client.mutate("POST", collection, {
            "name": name, "target": {"oneLake": source}, "enableQueryAcceleration": True,
        }, expected_status=201)
    except bootstrap.FabricError as exc:
        if exc.error_code != "FailureToReserveTableShortcutName":
            raise
        print(f"{name}: name already reserved. Checking for an exact shortcut match.", flush=True)

    # A completed create can precede visibility by name. Retry only the read, never replay the create.
    for attempt in range(4):
        try:
            status, _, item = client.request("GET", collection + "/" + urllib.parse.quote(name, safe=""))
        except bootstrap.FabricError as exc:
            if exc.error_code != "TableShortcutNotFound" or attempt == 3:
                raise
            client.sleep(2 ** attempt)
            continue
        if status != 200 or not shortcut_acceleration(item, name, source):
            raise bootstrap.FabricError(f"Could not confirm an accelerated KQL shortcut for {name}.")
        return


def registration_state(client, target, paths):
    def show(command):
        return bootstrap.kusto_rows(client, target["queryServiceUri"], target["databaseName"], command, mgmt=True)

    names = {name.casefold(): name for name in paths}
    entities = show(".show databases entities | where DatabaseName == current_database() | project EntityName, EntityType")
    occupied = set()
    for row in entities:
        name = row["EntityName"]
        if name.casefold() in names:
            if name not in paths or row["EntityType"] != "ExternalTable":
                raise bootstrap.FabricError(f"Conflicting database entity: {name}. Refusing to replace it.")
            occupied.add(name)

    # A direct impersonated Delta binding is not a KQL shortcut, even for the same OneLake path.
    workspace = target["workspaceId"]
    shortcuts = {}
    for item in client.list_all(shortcut_collection(target)):
        label = item.get("name")
        if not isinstance(label, str) or not label:
            raise bootstrap.FabricError("Invalid KQL table shortcut name.")
        name = names.get(label.casefold())
        if name is None:
            continue
        if name in shortcuts:
            raise bootstrap.FabricError(f"Duplicate KQL table shortcuts for {name}. Refusing to change them.")
        shortcuts[name] = shortcut_acceleration(item, name, shortcut_source(workspace, paths[name]))

    existing = {}
    for row in show(".show external tables | project TableName, TableType, Properties, "
                    "ConnectionStrings=column_ifexists('ConnectionStrings', dynamic(null))"):
        name = row["TableName"]
        if name.casefold() not in names:
            continue
        if (name not in paths or name in existing or str(row.get("TableType")).lower() != "delta"
                or (name not in shortcuts and not matches_delta_source(row, workspace, paths[name]))):
            raise bootstrap.FabricError(f"Cannot verify the exact mirrored Delta source for {name}. Refusing to change it.")
        existing[name] = {}
    missing = (occupied | shortcuts.keys()) - existing.keys()
    if missing:
        raise bootstrap.FabricError("Cannot verify existing external tables: " + ", ".join(sorted(missing)))

    for row in show(".show external tables details"):
        name = row["TableName"]
        if name not in existing:
            continue
        if row.get("QueryAccelerationPolicy"):
            existing[name] = metadata_object(row["QueryAccelerationPolicy"], name)
        if existing[name].get("IsEnabled") is True and row.get("QueryAccelerationState"):
            state = metadata_object(row["QueryAccelerationState"], name)
            if str(state.get("IsHealthy")).lower() == "false":
                raise bootstrap.FabricError(f"Query acceleration is unhealthy for {name}. Check the index refresh.")
    for name, enabled in shortcuts.items():
        if existing[name].get("IsEnabled", False) is not enabled:
            raise bootstrap.FabricError(f"Shortcut and Kusto acceleration settings disagree for {name}. Check the policy before retrying.")
    return existing, shortcuts


def sync_eventhouse(client, target, paths, apply=False):
    """Plan or apply registrations and return the names blocked by matching plain tables."""
    uri, database = target["queryServiceUri"], target["databaseName"]
    existing, shortcuts = registration_state(client, target, paths)
    print(f"Eventhouse {target['eventhouseId']} / {database}: query acceleration required")
    print("Table | OneLake path | Action | Acceleration now")
    commands, missing, plain = [], [], set()
    for name in sorted(paths):
        policy = existing.get(name)
        if policy is None:
            action = "create accelerated KQL shortcut"
            missing.append(name)
        elif policy.get("IsEnabled") is True:
            action = "reuse"
        elif name not in shortcuts:
            action = "skip: plain external table"
            plain.add(name)
        else:
            action = "enable shortcut acceleration"
            settings = {"IsEnabled": True}
            if not (policy.get("Hot") or policy.get("MinHot")):
                settings["Hot"] = "1.00:00:00"
            verb = ".alter-merge" if policy else ".alter"
            commands.append(f"{verb} external table ['{name}'] policy query_acceleration '{json.dumps(settings)}'")
        print(f"{name} | {paths[name]} | {action} | {'Yes' if policy and policy.get('IsEnabled') is True else 'No'}")
    if plain:
        print(f"Warning: Skipping {', '.join(sorted(plain))} in {database}. Matching plain external tables "
              "occupy these names and cannot be accelerated with impersonation. They are unchanged and not "
              "counted as verified. Review dependencies with the database admin and rerun sync once the names "
              "are free. See docs/deployment.md#use-the-existing-eventhouse.", file=sys.stderr)
    if not apply:
        print("Preview complete: no Eventhouse changes. Rerun with --apply after review.")
        return plain
    if commands:
        client.execute_schema_commands(uri, database, commands)
    for name in missing:
        print(f"{name}: creating accelerated KQL shortcut in {database}...", flush=True)
        try:
            create_shortcut(client, target, name, paths[name])
        except bootstrap.FabricError as exc:
            raise bootstrap.FabricError(
                f"Could not create and verify the KQL shortcut for {name} in {database}: {exc} "
                "Check KQL database write access, OneLake access and support for the mirrored catalog source. "
                "Earlier changes were not rolled back. Preview and rerun sync to reuse matching shortcuts."
            ) from exc
        print(f"{name}: shortcut target and acceleration confirmed.", flush=True)
    if commands or missing:
        existing, verified = registration_state(client, target, paths)
        missing_after_sync = (shortcuts.keys() | set(missing)) - verified.keys()
        if missing_after_sync:
            raise bootstrap.FabricError("Missing KQL table shortcuts after sync: " + ", ".join(sorted(missing_after_sync)))
    for name in sorted(paths.keys() - plain):
        if existing.get(name, {}).get("IsEnabled") is not True:
            raise bootstrap.FabricError(f"Missing external table or query acceleration not enabled for {name}.")
        try:
            rows = bootstrap.kusto_rows(client, uri, database, f"external_table('{name}') | take 1 | count")
        except bootstrap.FabricError as exc:
            raise bootstrap.FabricError(f"Cannot read {name}: {exc}") from exc
        if (len(rows) != 1 or type(rows[0].get("Count")) is not int or rows[0]["Count"] not in (0, 1)):
            raise bootstrap.FabricError(f"Invalid read check for {name}.")
        print(f"{name}: acceleration enabled, {'data observed' if rows[0]['Count'] else 'no-data'}", flush=True)
    return plain


def deploy(args, client):
    production = getattr(args, "aiops", False)
    expected_workspace = getattr(args, "workspace_name", None) or ("AIops Workspace" if production else None)
    workspace_path = f"/workspaces/{args.workspace_id}"
    print("Checking Fabric workspace...", flush=True)
    _, _, workspace = client.request("GET", workspace_path)
    if not workspace.get("capacityId"):
        raise bootstrap.FabricError("The Fabric workspace is not assigned to a capacity.")
    if expected_workspace and workspace.get("displayName") != expected_workspace:
        raise bootstrap.FabricError("Unexpected Fabric workspace name.")
    if production and (workspace.get("id", "").lower() != args.workspace_id
                       or workspace["capacityId"].lower() != args.capacity_id):
        raise bootstrap.FabricError("Unexpected AIOps workspace or capacity.")
    if args.auth_mode == azmon.WORKSPACE and not azmon.workspace_principal(workspace, args.workspace_id):
        raise bootstrap.FabricError("The target Fabric workspace has no workspace identity.")
    print("Checking Azure Monitor connection...", flush=True)
    connection = azmon.get_connection(client, args.connection_id, args.source_workspace_id, args.auth_mode)

    target = None
    if getattr(args, "eventhouse_target", None):
        target = json.loads(args.eventhouse_target.read_text(encoding="utf-8"))
        verify_eventhouse_target(client, args.workspace_id, target)
        database = target["databaseName"]
        print(f"Target: Eventhouse {target['eventhouseId']} / {database}. Create missing KQL shortcuts and verify "
              "acceleration on apply. Acceleration uses storage and compute.")
        if args.apply and not bootstrap.has_database_admin(client, target["queryServiceUri"], database):
            raise bootstrap.FabricError("Database Admin is required to enable query acceleration. Check the deployment identity.")

    catalog_id = ensure_catalog(args, client, workspace, connection)
    if not catalog_id:
        return []
    print(f"Mirroring status: GET {mirroring_status_url(args.workspace_id, catalog_id)}", flush=True)
    if target:
        paths, pending = mirror_paths(client, args.workspace_id, args.connection_id, catalog_id, args.apply,
                                      setup_attempt=getattr(args, "setup_attempt", None))
        skipped = sync_eventhouse(client, target, paths, args.apply) if paths else set()
        if args.apply:
            print(f"Azure Monitor sync: verified {len(paths) - len(skipped)} of {len(paths) + len(pending)} "
                  f"discovered tables in {target['databaseName']}.", flush=True)
        return pending
    return []


def ensure_catalog(args, client, workspace, connection):
    production = getattr(args, "aiops", False)
    restricted = production and not getattr(args, "all_tables", False)
    workspace_path = f"/workspaces/{args.workspace_id}"
    mounted = None
    if restricted:
        mounted = discover_aiops(client, workspace_path, args.connection_id, args.scope)
        print(json.dumps({"workspace": workspace["displayName"], "connection": connection["displayName"],
                          "catalog": args.name, "scope": args.scope, "mountedTables": mounted,
                          "apply": args.apply}, indent=2), flush=True)
    catalogs_path = workspace_path + "/mirroredCatalogs"
    print("Checking for existing mirrored catalogs...", flush=True)
    catalogs = list_pages(client, catalogs_path)
    matching = []
    for catalog in catalogs:
        properties = catalog.get("properties") or {}
        name_matches = str(catalog.get("displayName", "")).casefold() == args.name.casefold()
        listed_connection = properties.get("connectionId")
        if (not name_matches and listed_connection
                and str(listed_connection).lower() != args.connection_id.lower()):
            continue
        catalog_id = bootstrap.uuid_argument(catalog["id"])
        if production:
            if (catalog.get("displayName") != args.name
                    or str(listed_connection).lower() != args.connection_id):
                raise bootstrap.FabricError("Conflicting catalog name or connection. Refusing to overwrite or duplicate.")
            verify_aiops_catalog(client, f"{catalogs_path}/{catalog_id}", catalog_id, args, mounted)
            matching.append(catalog)
            continue
        definition = read_definition(client, f"{catalogs_path}/{catalog_id}")
        is_match = matches_root(definition, args.connection_id)
        if name_matches and not is_match:
            raise bootstrap.FabricError("An item with the requested name has a different source or scope.")
        if is_match:
            matching.append(catalog)
    if len(matching) > 1:
        raise bootstrap.FabricError("Multiple mirrored catalogs match the binding; review them manually.")
    if matching:
        print(f"Success: existing mirrored catalog verified: {matching[0]['displayName']} ({matching[0]['id']})",
              flush=True)
        return bootstrap.uuid_argument(matching[0]["id"])

    if not restricted:
        print("Discovering source tables...", flush=True)
        connection_query = urllib.parse.urlencode({"connectionId": args.connection_id, "recursive": "true"})
        scopes = list_pages(client, workspace_path + "/catalogmirroring/scopes?" + connection_query)
        root = [scope for scope in scopes
                if scope.get("fullyQualifiedScope") == [] and scope.get("isSelectable") == "Selectable"]
        if len(root) != 1:
            raise bootstrap.FabricError("The connection does not expose a selectable root scope.")
        tables = root_tables(client, workspace_path, args.connection_id)
        setup_attempt = getattr(args, "setup_attempt", None)
        if not tables and args.apply and setup_attempt != "final":
            print("No Log Analytics tables visible yet. Retrying discovery in 30 seconds...", flush=True)
            client.sleep(30)
            tables = root_tables(client, workspace_path, args.connection_id)
        if not tables:
            reason = "Fabric returned no Log Analytics tables; no catalog was created."
            if not setup_attempt:
                reason += (
                    " Only tables with recent streaming data appear in discovery. "
                    "Verify the connection identity has Reader on the selected Log Analytics workspace. "
                    "Allow time for role changes to propagate before retrying. "
                    "The demo sends OpenTelemetry directly to Eventhouse, not to Log Analytics."
                )
            raise EmptyRootDiscovery(reason)
        print(json.dumps({
            "workspace": workspace["displayName"],
            "connection": connection["displayName"],
            "catalog": args.name,
            "scope": "root (all current and future tables)",
            "discoveredTables": sorted(tables_by_name(tables)),
            "apply": args.apply,
        }, indent=2), flush=True)
    if not args.apply:
        print(f"Preview complete: {args.name} was not created. Rerun with --apply to create it.", flush=True)
        return

    print("Creating mirrored catalog; waiting for Fabric...", flush=True)
    created = client.mutate("POST", catalogs_path, {
        "displayName": args.name,
        "definition": catalog_definition(args.connection_id, args.scope if production else [], mounted),
    }, result=True)
    if not created.get("id"):
        raise bootstrap.FabricError("Fabric did not return the created catalog ID; inspect the workspace before retrying.")
    catalog_id = bootstrap.uuid_argument(created["id"])
    catalog_path = f"{catalogs_path}/{catalog_id}"
    print("Verifying the created catalog...", flush=True)
    if production:
        verify_aiops_catalog(client, catalog_path, catalog_id, args, mounted)
    else:
        _, _, persisted = client.request("GET", catalog_path)
        if (persisted.get("id", "").lower() != catalog_id.lower()
                or persisted.get("displayName") != args.name
                or not matches_root(read_definition(client, catalog_path), args.connection_id)):
            raise bootstrap.FabricError("The created catalog could not be verified; inspect it before retrying.")
    print(f"Success: mirrored catalog created and verified: {args.name} ({catalog_id})", flush=True)
    print("New source data may take about 15 minutes to become queryable. The Operations Agent was not enabled.")
    return catalog_id


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    azmon.add_auth_mode(parser)
    parser.add_argument("--aiops", action="store_true",
                        help="Validate explicit IDs and name; select only AppRequests, AppTraces and ContainerLogV2 "
                             "unless --all-tables is supplied.")
    parser.add_argument("--all-tables", action="store_true",
                        help="With --aiops, mirror the root scope: all current and future tables.")
    parser.add_argument("--eventhouse-target", type=Path,
                        help="With --aiops --all-tables, preview KQL shortcuts in this bootstrap JSON target. "
                             "With --apply, create missing shortcuts and enable and verify acceleration.")
    parser.add_argument("--capacity-id", type=bootstrap.uuid_argument, help="Approved AIOps capacity UUID.")
    parser.add_argument("--workspace-name",
                        help="Expected Fabric workspace display name. Defaults to AIops Workspace with --aiops.")
    parser.add_argument("--scope", action="append", default=[],
                        help="AIOps selectable scope segment; repeat in root-first order. Omit for root.")
    parser.add_argument("--workspace-id", type=bootstrap.uuid_argument)
    parser.add_argument("--connection-id", type=bootstrap.uuid_argument,
                        help="Existing connection ID; resolves ambiguity when looking up a workspace by name.")
    parser.add_argument("--source-workspace-id", type=bootstrap.uuid_argument,
                        help="Log Analytics workspace ID; validated against the name when both are supplied.")
    parser.add_argument("--log-analytics-workspace", help="Resolve this Log Analytics workspace by name.")
    parser.add_argument("--resource-group", default=os.environ.get("LOG_ANALYTICS_RESOURCE_GROUP"),
                        help="Source resource group, required for workspace-name lookup.")
    parser.add_argument("--subscription", default=os.environ.get("AZURE_SUBSCRIPTION_ID"),
                        help="Source subscription ID or name, required for workspace-name lookup.")
    parser.add_argument("--app-id", type=bootstrap.uuid_argument)
    parser.add_argument("--tenant-id", type=bootstrap.uuid_argument)
    parser.add_argument("--name", help="Mirrored catalog name.")
    parser.add_argument("--apply", action="store_true",
                        help="Create the catalog if absent. Without --aiops, or with --all-tables, "
                             "this mirrors all current and future tables.")
    parser.add_argument("--setup-attempt", choices=("initial", "final"),
                        help="For setup.sh: exit 3 on empty discovery or 4 while the catalog or tables are starting. "
                             "The final attempt checks once.")
    parser.add_argument("--output-to-stderr", action="store_true",
                        help="Write progress and results to standard error instead of standard output.")
    if "--aiops" in sys.argv[1:]:
        parser.set_defaults(resource_group=None, subscription=None)
    args = parser.parse_args()
    workspace_auth = args.auth_mode == azmon.WORKSPACE
    if workspace_auth and args.app_id:
        parser.error("--app-id is only valid for ServicePrincipal.")
    if args.workspace_name is not None and not args.workspace_name.strip():
        parser.error("--workspace-name must not be blank.")
    if args.all_tables and (not args.aiops or args.scope):
        parser.error("--all-tables requires --aiops and cannot be combined with --scope.")
    if args.eventhouse_target and not args.all_tables:
        parser.error("--eventhouse-target requires --aiops --all-tables.")
    if args.setup_attempt and not (args.all_tables and args.apply):
        parser.error("--setup-attempt requires --aiops --all-tables --apply.")
    if args.aiops:
        if not (args.workspace_id and args.capacity_id and (args.app_id or workspace_auth) and args.tenant_id
                and args.connection_id and args.source_workspace_id and args.name and args.name.strip()):
            parser.error("--aiops requires --workspace-id, --capacity-id, --tenant-id, --connection-id, "
                         "--source-workspace-id, --name and (for ServicePrincipal) --app-id.")
        if args.log_analytics_workspace is not None or args.subscription is not None or args.resource_group is not None:
            parser.error("--aiops uses explicit IDs only, not workspace-name lookup.")
    elif args.capacity_id or args.scope:
        parser.error("--capacity-id and --scope require --aiops.")
    if not workspace_auth and os.environ.get("FABRIC_SP_PROFILE"):
        os.environ["AZURE_CONFIG_DIR"] = os.environ["FABRIC_SP_PROFILE"]
    try:
        if not args.aiops:
            if workspace_auth:
                if not args.log_analytics_workspace and not (args.source_workspace_id and args.connection_id):
                    parser.error("WorkspaceIdentity requires --log-analytics-workspace or explicit source and connection IDs.")
                args.workspace_id = args.workspace_id or bootstrap.uuid_argument(os.environ["FABRIC_WORKSPACE_ID"])
                args.tenant_id = args.tenant_id or bootstrap.uuid_argument(os.environ["AZURE_TENANT_ID"])
            else:
                args.workspace_id = args.workspace_id or bootstrap.uuid_argument(
                    os.environ.get("FABRIC_WORKSPACE_ID", "52f07f91-f730-473a-8117-b7bb61ecdcd2"))
                args.tenant_id = args.tenant_id or bootstrap.uuid_argument(
                    os.environ.get("AZURE_TENANT_ID", "0e3a70ba-c59d-43d2-b4d0-91f9cb142532"))
                args.app_id = args.app_id or bootstrap.uuid_argument(
                    os.environ.get("AZURE_DEPLOYMENT_APP_ID", "4e319d9a-1e92-47a6-9660-feacd92f87a9"))
        output = contextlib.redirect_stdout(sys.stderr) if args.output_to_stderr else contextlib.nullcontext()
        with output:
            caller = "user" if workspace_auth else "service principal"
            print(f"Checking Azure CLI {caller} sign-in...", flush=True)
            verify_identity(args.app_id, args.tenant_id)
            if workspace_auth and args.log_analytics_workspace and args.subscription:
                source = bootstrap.azure_json("account", "show", "--subscription", args.subscription)
                if source["tenantId"].lower() != args.tenant_id:
                    raise bootstrap.FabricError("WorkspaceIdentity requires the same tenant for both workspaces.")
            client = bootstrap.FabricClient(request_headers=azmon.SKILL_HEADER)
            if not args.aiops:
                resolve_target(args, client)
            pending = deploy(args, client)
    except (bootstrap.FabricError, argparse.ArgumentTypeError, KeyError, TypeError, ValueError, OSError) as exc:
        if args.setup_attempt and isinstance(exc, (EmptyRootDiscovery, FirstSyncPending)):
            print(f"{exc} No external tables were registered.", file=sys.stderr)
            return 3 if isinstance(exc, EmptyRootDiscovery) else 4
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if pending:
        print("Log Analytics tables still materializing: " + ", ".join(pending), file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
