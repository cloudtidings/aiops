"""Shared Azure Monitor credential, workspace identity and connection checks."""

import argparse
import os
import uuid

from azure_deployment import Error


SP = "ServicePrincipal"
WORKSPACE = "WorkspaceIdentity"
DEFAULT_AUTH_MODE = WORKSPACE
SOURCE_TYPE = "AzureMonitorMirroredCatalog"
SKILL_HEADER = {"x-ms-fabric-skill": "azmon-mirroredcatalogs-operations-cli"}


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


def workspace_principal(workspace, workspace_id):
    if workspace.get("id", "").lower() != workspace_id.lower():
        raise Error("Fabric returned a different workspace for the requested identity.")
    identity = workspace.get("workspaceIdentity")
    if identity is None:
        return None
    try:
        principal = str(uuid.UUID(str(identity["servicePrincipalId"])))
        uuid.UUID(str(identity["applicationId"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise Error("Incomplete Fabric workspace identity. Check provisioning before retrying.") from exc
    return principal


def connection_matches(item, source_id, mode):
    details = item.get("connectionDetails") or {}
    return (details.get("type") == SOURCE_TYPE
            and (details.get("path") or "").split(";", 1)[0].lower() == source_id.lower()
            and (item.get("credentialDetails") or {}).get("credentialType") == mode
            and item.get("myRole") in ("User", "UserWithReshare", "Owner"))


def matching_connection(items, source_id, mode):
    matches = [item for item in items if connection_matches(item, source_id, mode)]
    if len(matches) > 1:
        raise Error("Multiple matching connections are visible; specify AZMON_CONNECTION_ID or --connection-id.")
    return matches[0] if matches else None


def get_connection(client, connection_id, source_id, mode):
    connection_id = str(uuid.UUID(connection_id))
    _, _, item = client.request("GET", "/connections/" + connection_id)
    if item.get("id", "").lower() != connection_id or not connection_matches(item, source_id, mode):
        raise Error(f"The connection does not match the requested ID, source, {mode} credential or required access.")
    return item


def resolve_connection(client, source_id, mode):
    connection_id = os.environ.get("AZMON_CONNECTION_ID")
    if not connection_id:
        match = matching_connection(client.list_all("/connections"), source_id, mode)
        if not match:
            return None
        # Changing ownership of a differently named connection needs an explicit target.
        name = os.environ.get("AZMON_CONNECTION_NAME")
        if mode == SP and name and match.get("displayName") != name:
            raise Error("An existing SP connection has a different name. Review it and set AZMON_CONNECTION_ID to share it.")
        connection_id = match["id"]
    return get_connection(client, connection_id, source_id, mode)


def reader_assignment(client, connection, reader_id):
    if connection["myRole"] not in ("Owner", "UserWithReshare"):
        raise Error("The service principal needs a connection sharing role.")
    path = f"/connections/{connection['id']}/roleAssignments"
    existing = next((item for item in client.list_all(path)
                     if item["principal"].get("type") == "User"
                     and item["principal"]["id"].lower() == reader_id), None)
    role = existing["role"] if existing else None
    if role == "PendingOwner":
        raise Error("The user's connection ownership is pending; credentials must be updated before it becomes effective.")
    if role not in (None, "User", "UserWithReshare", "Owner"):
        raise Error(f"The user has connection role {role}; review it before retrying.")
    if role != "Owner" and connection["myRole"] != "Owner":
        raise Error("The service principal must be a connection Owner to grant or update Owner access.")
    return existing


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
