#!/usr/bin/env python3
"""Prepare an identity for Azure Monitor mirroring into an existing Fabric workspace."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid


SPEC = importlib.util.spec_from_file_location(
    "bootstrap_fabric", Path(__file__).with_name("bootstrap-fabric.py")
)
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)

SKILL_HEADER = {"x-ms-fabric-skill": "azmon-mirroredcatalogs-operations-cli"}
ACTIONS = {
    "Microsoft.Authorization/roleAssignments/write",
    "Microsoft.OperationalInsights/workspaces/query/read",
    "Microsoft.OperationalInsights/workspaces/read",
}


def azure(*args):
    executable = shutil.which("az")
    if not executable:
        raise bootstrap.FabricError("Azure CLI was not found on PATH.")
    try:
        result = subprocess.run(
            [executable, *args, "--output", "json", "--only-show-errors"],
            check=True, capture_output=True, text=True,
        )
    except OSError as exc:
        raise bootstrap.FabricError("Cannot start Azure CLI.") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip()
        raise bootstrap.FabricError(
            f"Azure CLI {' '.join(args[:3])} failed (exit {exc.returncode}): {detail}"
        ) from exc
    try:
        return json.loads(result.stdout) if result.stdout.strip() else None
    except ValueError as exc:
        raise bootstrap.FabricError("Azure CLI returned invalid JSON.") from exc


def role_definition(group_scope):
    suffix = hashlib.sha256(group_scope.lower().encode()).hexdigest()[:12]
    return {
        "Name": f"Fabric AzMon Connection Creator {suffix}",
        "Description": "Create Azure Monitor connections for Fabric mirroring.",
        "Actions": sorted(ACTIONS),
        "NotActions": [],
        "DataActions": [],
        "NotDataActions": [],
        "AssignableScopes": [group_scope],
    }


def verify_role(role, expected):
    permissions = role.get("permissions") or []
    actions = {action.lower() for entry in permissions for action in entry.get("actions", [])}
    if (role.get("roleType", "").lower() != "customrole"
            or actions != {action.lower() for action in ACTIONS}
            or any(entry.get(key) for entry in permissions
                   for key in ("notActions", "dataActions", "notDataActions"))
            or {scope.lower() for scope in role.get("assignableScopes", [])}
            != {expected["AssignableScopes"][0].lower()}):
        raise bootstrap.FabricError("Existing custom role differs from the required definition; review it manually.")
    if not role.get("id"):
        raise bootstrap.FabricError("The custom role has no role definition ID.")
    return role["id"]


def create_role(definition):
    with tempfile.TemporaryDirectory(prefix="azmon-role-") as directory:
        path = Path(directory) / "role.json"
        path.write_text(json.dumps(definition), encoding="utf-8")
        return azure("role", "definition", "create", "--role-definition", f"@{path}")


def configure(args, client):
    account = azure("account", "show", "--subscription", args.subscription)
    current_account = azure("account", "show")
    if account["tenantId"].lower() != current_account["tenantId"].lower():
        raise bootstrap.FabricError("Select the source subscription's tenant in Azure CLI before continuing.")
    subscription = str(uuid.UUID(account["id"]))
    source = azure(
        "monitor", "log-analytics", "workspace", "show",
        "--subscription", subscription, "--resource-group", args.resource_group,
        "--workspace-name", args.log_analytics_workspace,
    )
    source_id = source["id"]
    group_scope = f"/subscriptions/{subscription}/resourceGroups/{source['resourceGroup']}"
    expected_prefix = group_scope + "/providers/Microsoft.OperationalInsights/workspaces/"
    if (not source_id.lower().startswith(expected_prefix.lower())
            or "/" in source_id[len(expected_prefix):]
            or not source_id[len(expected_prefix):]):
        raise bootstrap.FabricError("The returned Log Analytics workspace has an unexpected resource ID.")
    fabric_path = f"/workspaces/{args.fabric_workspace_id}"
    _, _, workspace = client.request("GET", fabric_path)
    fabric_roles = client.list_all(fabric_path + "/roleAssignments")
    definition = role_definition(group_scope)
    roles = azure("role", "definition", "list", "--name", definition["Name"], "--scope", group_scope)
    if len(roles) > 1:
        raise bootstrap.FabricError("Multiple matching custom roles exist; review them manually.")
    role_id = verify_role(roles[0], definition) if roles else None

    if args.app_id:
        app = azure("ad", "app", "show", "--id", args.app_id)
        if app.get("appId", "").lower() != args.app_id.lower() or app.get("signInAudience") != "AzureADMyOrg":
            raise bootstrap.FabricError("The selected application must be the specified single-tenant registration.")
    else:
        matches = azure("ad", "app", "list", "--display-name", args.name)
        if any(app.get("displayName") == args.name for app in matches):
            raise bootstrap.FabricError("An app with this name exists. Specify its client ID with --app-id to reuse it.")
        app = None

    print(json.dumps({
        "fabricWorkspace": workspace["displayName"],
        "logAnalyticsWorkspace": source_id,
        "fabricRole": "Contributor",
        "azureRoleActions": sorted(ACTIONS),
        "roleDefinitionAssignableScope": group_scope,
        "roleAssignmentScope": source_id,
        "application": app["appId"] if app else f"new: {args.name}",
        "apply": args.apply,
    }, indent=2), flush=True)
    if not args.apply:
        return

    if app is None:
        app = azure("ad", "app", "create", "--display-name", args.name, "--sign-in-audience", "AzureADMyOrg")
        print(f"Created app {app['appId']}; use --app-id {app['appId']} if resuming.", flush=True)
    app_id = str(uuid.UUID(app["appId"]))
    principals = azure("ad", "sp", "list", "--filter", f"appId eq '{app_id}'")
    if len(principals) > 1:
        raise bootstrap.FabricError("Multiple service principals match the app; review them manually.")
    principal = principals[0] if principals else azure("ad", "sp", "create", "--id", app_id)
    principal_id = str(uuid.UUID(principal["id"]))
    print(f"Service principal object ID: {principal_id}", flush=True)

    existing = [role for role in fabric_roles
                if role.get("principal", {}).get("id", "").lower() == principal_id.lower()]
    if existing:
        if not any(role.get("role") in ("Contributor", "Member", "Admin") for role in existing):
            raise bootstrap.FabricError("The service principal has a lower Fabric role; upgrade it manually before retrying.")
        print("Existing Fabric role retained.", flush=True)
    else:
        granted = client.mutate("POST", fabric_path + "/roleAssignments", {
            "principal": {"id": principal_id, "type": "ServicePrincipal"},
            "role": "Contributor",
        })
        if (granted.get("principal", {}).get("id", "").lower() != principal_id.lower()
                or granted.get("role") != "Contributor"):
            raise bootstrap.FabricError("Fabric did not confirm the requested role; inspect the workspace before retrying.")
        print("Fabric Contributor granted.", flush=True)

    if not role_id:
        role_id = verify_role(create_role(definition), definition)
    assignments = azure(
        "role", "assignment", "list", "--assignee-object-id", principal_id,
        "--scope", source_id, "--role", role_id, "--all", "--fill-principal-name", "false",
    )
    existing_assignments = [
        item for item in assignments
        if item.get("scope", "").lower() == source_id.lower()
        and item.get("roleDefinitionId", "").lower().endswith("/" + role_id.rsplit("/", 1)[-1].lower())
        and not item.get("condition")
    ]
    if not existing_assignments:
        granted = azure(
            "role", "assignment", "create", "--assignee-object-id", principal_id,
            "--assignee-principal-type", "ServicePrincipal", "--role", role_id, "--scope", source_id,
        )
        if (granted.get("principalId", "").lower() != principal_id.lower()
                or granted.get("scope", "").lower() != source_id.lower()
                or not granted.get("roleDefinitionId", "").lower().endswith(
                    "/" + role_id.rsplit("/", 1)[-1].lower())):
            raise bootstrap.FabricError("Azure did not confirm the requested role; inspect the workspace before retrying.")
        print("Log Analytics connection-creation role granted.", flush=True)
    else:
        print("Existing Log Analytics role retained.", flush=True)
    print("No credentials were created; provision authentication separately.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subscription", required=True, help="Azure subscription ID or name.")
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--log-analytics-workspace", required=True)
    parser.add_argument("--fabric-workspace-id", required=True, type=bootstrap.uuid_argument)
    parser.add_argument("--name", default="sp-rti-aiops-deployment", help="Name for a new app registration.")
    parser.add_argument("--app-id", type=bootstrap.uuid_argument, help="Explicitly reuse an existing app registration.")
    parser.add_argument("--apply", action="store_true", help="Create the identity and grant the displayed permissions.")
    args = parser.parse_args()
    try:
        configure(args, bootstrap.FabricClient(request_headers=SKILL_HEADER))
    except (bootstrap.FabricError, KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
