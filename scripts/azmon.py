"""Shared Azure Monitor credential, workspace identity and connection checks."""

import argparse
import os
import sys
import uuid

from azure_deployment import Error, account, bootstrap, required_env


SP = "ServicePrincipal"
WORKSPACE = "WorkspaceIdentity"
DEFAULT_AUTH_MODE = WORKSPACE
SOURCE_TYPE = "AzureMonitorMirroredCatalog"
CONNECTION_ROLES = ("User", "UserWithReshare", "Owner")
SKILL_HEADER = {"x-ms-fabric-skill": "azmon-mirroredcatalogs-operations-cli"}
workspace_principal = bootstrap.workspace_principal


def auth_mode(value):
    if value not in (SP, WORKSPACE):
        raise argparse.ArgumentTypeError("AZMON_AUTH_MODE must be ServicePrincipal or WorkspaceIdentity.")
    return value


def add_auth_mode(parser):
    parser.add_argument("--auth-mode", type=auth_mode, choices=(SP, WORKSPACE),
                        default=os.environ.get("AZMON_AUTH_MODE", DEFAULT_AUTH_MODE),
                        help="Azure Monitor credential (AZMON_AUTH_MODE, default %(default)s).")


def verify_user(user):
    if user.get("type") != "user":
        raise Error("WorkspaceIdentity requires a signed-in Azure CLI user in the Fabric and Log Analytics tenant. "
                    "For service principal mirroring, set AZMON_AUTH_MODE=ServicePrincipal.")


def service_principal_profile():
    profile = os.environ.get("FABRIC_SP_PROFILE", os.environ.get("AZURE_CONFIG_DIR", ""))
    if not profile.strip():
        raise Error("Set FABRIC_SP_PROFILE to the signed-in service-principal Azure CLI profile.")
    app_id = required_env("AZURE_DEPLOYMENT_APP_ID")
    user = account(profile)
    if user.get("type") != "servicePrincipal" or user.get("name", "").lower() != app_id.lower():
        raise Error("FABRIC_SP_PROFILE must be signed in as AZURE_DEPLOYMENT_APP_ID.")
    return profile


def source_workspace_id(customer_id):
    try:
        source_id = str(uuid.UUID(str(customer_id)))
    except ValueError as exc:
        raise Error("Log Analytics did not return a valid workspace customer ID.") from exc
    expected = os.environ.get("LOG_ANALYTICS_WORKSPACE_ID")
    if expected and expected.lower() != source_id:
        raise Error("LOG_ANALYTICS_WORKSPACE_ID does not match the selected Log Analytics workspace.")
    return source_id


def connection_target_matches(item, source_id, mode):
    details = item.get("connectionDetails") or {}
    return (details.get("type") == SOURCE_TYPE
            and (details.get("path") or "").split(";", 1)[0].lower() == source_id.lower()
            and (item.get("credentialDetails") or {}).get("credentialType") == mode)


def matching_connection(items, source_id, mode, *, for_setup=False):
    # Setup verifies candidates by ID before reuse. A name collision or unconfirmed
    # access must not be mistaken for permission to create a second connection.
    name = os.environ.get("AZMON_CONNECTION_NAME") if for_setup else None
    matches = {}
    for item in items:
        named = name and (item.get("displayName") or "").casefold() == name.casefold()
        if named or (connection_target_matches(item, source_id, mode)
                     and (for_setup or item.get("myRole") in CONNECTION_ROLES)):
            connection_id = item.get("id")
            if not isinstance(connection_id, str) or not connection_id:
                raise Error("The matching connection has no valid ID.")
            matches[connection_id.lower()] = item
    if len(matches) > 1:
        raise Error("Multiple matching connections are visible; specify AZMON_CONNECTION_ID or --connection-id.")
    return next(iter(matches.values()), None)


def get_connection(client, connection_id, source_id, mode):
    connection_id = str(uuid.UUID(connection_id))
    status, _, item = client.request("GET", "/connections/" + connection_id)
    if (status != 200 or not isinstance(item, dict) or str(item.get("id")).lower() != connection_id
            or not connection_target_matches(item, source_id, mode) or item.get("myRole") not in CONNECTION_ROLES):
        raise Error(f"The connection does not match the requested ID, source, {mode} credential or required access.")
    return item


def resolve_connection(client, source_id, mode):
    connection_id = os.environ.get("AZMON_CONNECTION_ID")
    if not connection_id:
        match = matching_connection(client.list_all("/connections"), source_id, mode, for_setup=True)
        if not match:
            return None
        connection_id = match["id"]
    return get_connection(client, connection_id, source_id, mode)


def connection_owners(deployment_id, reader):
    owners = {}
    if deployment_id:
        admin_id = str(uuid.UUID(os.environ["FABRIC_ADMIN_PRINCIPAL_ID"]))
        admin_type = os.environ.get("FABRIC_ADMIN_PRINCIPAL_TYPE", "User")
        if admin_type not in ("User", "Group"):
            raise Error("FABRIC_ADMIN_PRINCIPAL_TYPE must be User or Group.")
        owners[deployment_id] = (SP, "the service principal for AZURE_DEPLOYMENT_APP_ID")
        owners[admin_id] = (admin_type, "FABRIC_ADMIN_PRINCIPAL_ID")
    if reader:
        user, reader_id = reader
        if reader_id in owners and owners[reader_id][0] != "User":
            raise Error("The Key Vault reader user cannot also be a service principal or group.")
        owners.setdefault(reader_id, ("User", user.get("name") or "the Key Vault reader"))
    return owners


def connection_assignment_id(assignment, label):
    try:
        return str(uuid.UUID(str(assignment.get("id"))))
    except ValueError as exc:
        raise Error(f"Cannot verify or upgrade {label} without a valid connection role assignment ID.") from exc


def check_deployment_principal(principal, principal_id):
    if not isinstance(principal, dict) or str(principal.get("id")).lower() != principal_id:
        raise Error("The connection role does not match the Entra object ID resolved for AZURE_DEPLOYMENT_APP_ID.")
    reported = principal.get("type")
    if reported is not None and (not isinstance(reported, str) or reported.casefold() not in ("", "user", SP.casefold())):
        raise Error("Conflicting connection principal type for AZURE_DEPLOYMENT_APP_ID; expected ServicePrincipal.")
    details = principal.get("servicePrincipalDetails")
    if (any(principal.get(key) for key in ("userDetails", "groupDetails", "servicePrincipalProfileDetails"))
            or (details is not None and not isinstance(details, dict))):
        raise Error("Fabric returned conflicting connection identity details for AZURE_DEPLOYMENT_APP_ID.")
    if details and "aadAppId" in details and str(details["aadAppId"]).lower() != os.environ["AZURE_DEPLOYMENT_APP_ID"].lower():
        raise Error("The application ID in the connection role does not match AZURE_DEPLOYMENT_APP_ID.")


def connection_role(client, path, assignment, principal_id, kind, label):
    role = assignment.get("role")
    if role == "PendingOwner":
        raise Error(f"Connection ownership is pending for {label}; update the connection credentials before retrying.")
    if role not in CONNECTION_ROLES:
        raise Error(f"Unknown connection role for {label}; review it before retrying.")
    principal = assignment["principal"]
    if kind == SP:
        check_deployment_principal(principal, principal_id)
    if principal.get("type") == kind:
        return role
    if kind != SP or role != "Owner":
        raise Error(f"The saved connection role for {label} does not match the expected {kind}. "
                    "Setup will not change a mismatched principal.")

    # Only retain an existing Owner: the list and the individual assignment must
    # independently match the deployment object ID resolved by Microsoft Graph.
    assignment_id = connection_assignment_id(assignment, label)
    status, _, detail = client.request("GET", f"{path}/{assignment_id}")
    if (status != 200 or not isinstance(detail, dict) or str(detail.get("id")).lower() != assignment_id
            or detail.get("role") != "Owner"):
        raise Error("Fabric did not confirm the same active Owner assignment for AZURE_DEPLOYMENT_APP_ID.")
    check_deployment_principal(detail.get("principal"), principal_id)
    reported = principal.get("type") or "unspecified"
    print(f"Warning: Fabric lists principal type {reported} (expected {SP}), but the connection role is Owner. "
          "Setup verified the assignment ID and the Entra service principal object ID for AZURE_DEPLOYMENT_APP_ID. "
          "No action needed for this grant.", file=sys.stderr)
    return role


def connection_owner_plan(client, connection, owners):
    name = os.environ.get("AZMON_CONNECTION_NAME")
    if not os.environ.get("AZMON_CONNECTION_ID") and name and connection.get("displayName") != name:
        raise Error("The connection has a different name. Review it and set AZMON_CONNECTION_ID to share it.")

    path = f"/connections/{connection['id']}/roleAssignments"
    current = {}
    for assignment in client.list_all(path):
        principal = assignment.get("principal")
        if not isinstance(principal, dict) or not isinstance(principal.get("id"), str) or not principal["id"]:
            raise Error("Fabric returned a connection role assignment without a principal ID.")
        principal_id = principal["id"].lower()
        if principal_id not in owners:
            continue
        if principal_id in current:
            raise Error(f"Multiple connection role assignments for {owners[principal_id][1]}. Review connection access.")
        current[principal_id] = assignment

    changes = {}
    for principal_id, (kind, label) in owners.items():
        existing = current.get(principal_id)
        if existing is None:
            changes[principal_id] = ("POST", path, {"principal": {"id": principal_id, "type": kind}, "role": "Owner"})
        elif connection_role(client, path, existing, principal_id, kind, label) != "Owner":
            assignment_id = connection_assignment_id(existing, label)
            changes[principal_id] = ("PATCH", f"{path}/{assignment_id}", {"role": "Owner"})
    if changes and connection["myRole"] != "Owner":
        caller = "service principal" if connection["credentialDetails"]["credentialType"] == SP else "signed-in user"
        raise Error(f"The {caller} must be a connection Owner to grant or update Owner access. "
                    "Ask an existing connection Owner to grant access before retrying.")
    return changes


def connection_details(client, source_id, mode):
    types = client.list_all("/connections/supportedConnectionTypes?showAllCreationMethods=true")
    connectors = [entry for entry in types if entry.get("type") == SOURCE_TYPE]
    if (len(connectors) != 1 or not isinstance(connectors[0].get("supportedCredentialTypes"), list)
            or mode not in connectors[0]["supportedCredentialTypes"]):
        raise Error(f"Fabric does not advertise {mode} for Azure Monitor. Check connector availability or select another mode.")
    connector = connectors[0]
    methods = []
    for method in connector["creationMethods"]:
        parameters = method["parameters"]
        source = [p for p in parameters if p["name"].lower() == "workspaceid" and p["dataType"] == "Text"]
        if (method.get("name") and len(source) == 1
                and all(p == source[0] or p.get("required") is False for p in parameters)):
            methods.append((method["name"], source[0]))
    if len(methods) != 1:
        raise Error("Cannot uniquely resolve the Azure Monitor creation method and workspaceId parameter.")
    name, parameter = methods[0]
    return {
        "type": connector["type"], "creationMethod": name,
        "parameters": [{"name": parameter["name"], "dataType": parameter["dataType"], "value": source_id}],
    }
