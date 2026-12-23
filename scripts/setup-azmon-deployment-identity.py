#!/usr/bin/env python3
"""Prepare an identity for Azure Monitor mirroring into an existing Fabric workspace."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

import azmon
from azure_deployment import bootstrap

azure = bootstrap.azure_json

READER = "acdd72a7-3385-48ef-bd42-f606fba81ae7"
ACTIONS = {
    "Microsoft.Authorization/roleAssignments/write",
    "Microsoft.OperationalInsights/workspaces/query/read",
    "Microsoft.OperationalInsights/workspaces/read",
}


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


def find_role(lookup, group_scope, definition):
    roles = lookup("role", "definition", "list", "--name", definition["Name"], "--scope", group_scope)
    if not isinstance(roles, list) or len(roles) > 1:
        raise bootstrap.FabricError("Cannot uniquely determine the existing custom role; review it manually.")
    return verify_role(roles[0], definition) if roles else None


def missing_source_roles(lookup, principal_id, source_id, creator_id):
    # Keep discovery access separate so upgrading one workspace never widens the shared custom role.
    roles = {"connection-creation": creator_id, "Reader": READER}
    if not principal_id or not source_id:
        return roles
    return {name: role_id for name, role_id in roles.items()
            if not role_id or not bootstrap.has_assignment(lookup, principal_id, source_id, role_id)}


def deployment_principal(args, client, fabric_path):
    fabric_roles = client.list_all(fabric_path + "/roleAssignments")
    if args.app_id:
        app = azure("ad", "app", "show", "--id", args.app_id)
        if app.get("appId", "").lower() != args.app_id.lower() or app.get("signInAudience") != "AzureADMyOrg":
            raise bootstrap.FabricError("The selected application must be the specified single-tenant registration.")
    else:
        matches = azure("ad", "app", "list", "--display-name", args.name)
        if any(app.get("displayName") == args.name for app in matches):
            raise bootstrap.FabricError("An app with this name exists. Specify its client ID with --app-id to reuse it.")
        app = None

    print("Fabric Contributor for application:", app["appId"] if app else f"new: {args.name}", flush=True)
    if not args.apply:
        return

    if app is None:
        app = azure("ad", "app", "create", "--display-name", args.name, "--sign-in-audience", "AzureADMyOrg")
        print(f"Created app {app['appId']}; use --app-id {app['appId']} if resuming.", flush=True)
    app_id = str(uuid.UUID(app["appId"]))
    principal_id = bootstrap.find_service_principal_id(azure, app_id)
    if principal_id is None:
        principal = azure("ad", "sp", "create", "--id", app_id)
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
    return principal_id


def workspace_principal(args, client, fabric_path, workspace):
    principal_id = azmon.workspace_principal(workspace, args.fabric_workspace_id)
    if not principal_id:
        if not any(w["id"].lower() == args.fabric_workspace_id.lower()
                   for w in client.list_all("/workspaces?roles=Admin")):
            raise bootstrap.FabricError("Fabric workspace Admin is required to provision the workspace identity.")
        print("Provision the missing Fabric workspace identity.", flush=True)
        if not args.apply:
            return
        # Wait for any long-running operation and verify the identity on the pinned workspace.
        try:
            created = client.mutate("POST", fabric_path + "/provisionIdentity", None)
        except bootstrap.FabricError as exc:
            raise bootstrap.FabricError(
                f"Could not provision the Fabric workspace identity for {args.fabric_workspace_id}: {exc} "
                "Verify the workspace display name and identity status before retrying."
            ) from exc
        _, _, workspace = client.request("GET", fabric_path)
        principal_id = azmon.workspace_principal(workspace, args.fabric_workspace_id)
        if not principal_id or (created and created.get("servicePrincipalId", "").lower() != principal_id):
            raise bootstrap.FabricError("Fabric did not confirm the provisioned workspace identity. Check it and retry.")
    print(f"Workspace identity application ID: {workspace['workspaceIdentity']['applicationId']}; "
          f"service principal object ID: {principal_id}", flush=True)
    return principal_id


def configure(args, client):
    account = azure("account", "show", "--subscription", args.subscription)
    current_account = azure("account", "show")
    if account["tenantId"].lower() != current_account["tenantId"].lower():
        raise bootstrap.FabricError("Select the source subscription's tenant in Azure CLI before continuing.")
    workspace_auth = args.auth_mode == azmon.WORKSPACE
    if workspace_auth:
        azmon.verify_user(current_account["user"])
        if args.app_id:
            raise bootstrap.FabricError("--app-id is only valid for ServicePrincipal.")
        if os.environ.get("AZURE_TENANT_ID", account["tenantId"]).lower() != account["tenantId"].lower():
            raise bootstrap.FabricError("WorkspaceIdentity requires the configured tenant for both workspaces.")
    subscription = str(uuid.UUID(account["id"]))
    source = azure(
        "monitor", "log-analytics", "workspace", "show",
        "--subscription", subscription, "--resource-group", args.resource_group,
        "--workspace-name", args.log_analytics_workspace,
    )
    source_id = source["id"]
    group_scope = f"/subscriptions/{subscription}/resourceGroups/{args.resource_group}"
    expected = group_scope + "/providers/Microsoft.OperationalInsights/workspaces/" + args.log_analytics_workspace
    if source_id.lower() != expected.lower():
        raise bootstrap.FabricError("The returned Log Analytics workspace has an unexpected resource ID.")
    fabric_path = f"/workspaces/{args.fabric_workspace_id}"
    _, _, workspace = client.request("GET", fabric_path)
    bootstrap.validate_workspace_name(workspace.get("displayName"))
    definition = role_definition(group_scope)
    creator_id = find_role(azure, group_scope, definition)
    print(json.dumps({
        "fabricWorkspace": workspace["displayName"],
        "authentication": args.auth_mode,
        "azureRoleActions": sorted(ACTIONS),
        "roleDefinitionAssignableScope": group_scope,
        "tableDiscoveryRole": "Reader",
        "roleAssignmentScope": source_id,
        "apply": args.apply,
    }, indent=2), flush=True)
    if workspace_auth:
        principal_id = workspace_principal(args, client, fabric_path, workspace)
    else:
        principal_id = deployment_principal(args, client, fabric_path)
    if not args.apply:
        return

    def assignment_cli(*options):
        return azure(*options, "--subscription", subscription)

    if not creator_id:
        creator_id = verify_role(create_role(definition), definition)
    missing = missing_source_roles(assignment_cli, principal_id, source_id, creator_id)
    if not missing:
        print("Existing Log Analytics connection-creation and Reader roles retained.", flush=True)
    for name, role_id in missing.items():
        granted = assignment_cli(
            "role", "assignment", "create", "--assignee-object-id", principal_id,
            "--assignee-principal-type", "ServicePrincipal", "--role", role_id, "--scope", source_id,
        )
        if (not isinstance(granted, dict) or granted.get("condition")
                or str(granted.get("principalId")).lower() != principal_id.lower()
                or str(granted.get("scope")).lower() != source_id.lower()
                or not str(granted.get("roleDefinitionId")).lower().endswith(
                    "/" + role_id.rsplit("/", 1)[-1].lower())):
            raise bootstrap.FabricError(f"Azure did not confirm the {name} role; inspect the workspace before retrying.")
        for attempt in range(4):
            if bootstrap.has_assignment(assignment_cli, principal_id, source_id, role_id):
                break
            if attempt < 3:
                client.sleep(5)
        else:
            raise bootstrap.FabricError(f"Log Analytics {name} role not confirmed. Check RBAC propagation before retrying.")
        print(f"Log Analytics {name} role granted and verified.", flush=True)
    if not workspace_auth:
        print("No credentials were created; provision authentication separately.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    azmon.add_auth_mode(parser)
    parser.add_argument("--subscription", required=True, help="Azure subscription ID or name.")
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--log-analytics-workspace", required=True)
    parser.add_argument("--fabric-workspace-id", required=True, type=bootstrap.uuid_argument)
    parser.add_argument("--name", default="sp-rti-aiops-deployment", help="Name for a new app registration.")
    parser.add_argument("--app-id", type=bootstrap.uuid_argument, help="Explicitly reuse an existing app registration.")
    parser.add_argument("--apply", action="store_true", help="Create the identity and grant the displayed permissions.")
    args = parser.parse_args()
    try:
        configure(args, bootstrap.FabricClient(request_headers=azmon.SKILL_HEADER))
    except (bootstrap.FabricError, KeyError, TypeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
