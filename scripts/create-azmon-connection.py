#!/usr/bin/env python3
"""Create or reuse an Azure Monitor connection and grant the signed-in user Owner."""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid


def setup_connection():
    defaults = {
        "AZURE_TENANT_ID": "0e3a70ba-c59d-43d2-b4d0-91f9cb142532",
        "AZURE_SUBSCRIPTION_ID": "c291f59f-68e3-4b6c-9081-84af376d50d1",
        "LOG_ANALYTICS_RESOURCE_GROUP": "rg-aiops",
        "LOG_ANALYTICS_WORKSPACE": "law-logs",
        "AZURE_DEPLOYMENT_APP_ID": "4e319d9a-1e92-47a6-9660-feacd92f87a9",
        "AZURE_KEY_VAULT_NAME": "kv-aiops-vault",
        "AZURE_KEY_VAULT_SECRET_NAME": "rti-aiops-deployment-client-secret",
        "FABRIC_SP_PROFILE": os.environ.get("AZURE_CONFIG_DIR", ""),
        "KEY_VAULT_READER_PROFILE": os.path.expanduser("~/.azure"),
        "AZMON_CONNECTION_NAME": "azmon-law-logs-mirror",
    }
    for name, value in defaults.items():
        os.environ.setdefault(name, value)
    if not os.environ["FABRIC_SP_PROFILE"]:
        raise SystemExit("Set FABRIC_SP_PROFILE to the signed-in service-principal Azure CLI profile.")

    az_command = shutil.which("az")
    if not az_command:
        raise SystemExit("Azure CLI was not found on PATH.")

    def az(profile, *args):
        env = {**os.environ, "AZURE_CONFIG_DIR": profile}
        result = subprocess.run(
            [az_command, *args], env=env, text=True, capture_output=True
        )
        if result.returncode:
            raise SystemExit(f"Azure CLI {args[0]} failed (exit {result.returncode}): {result.stderr.strip()}")
        return result.stdout.strip()

    sp_profile = os.environ["FABRIC_SP_PROFILE"]
    identity = json.loads(az(sp_profile, "account", "show", "-o", "json"))
    if (identity["user"]["type"] != "servicePrincipal"
            or identity["user"]["name"].lower() != os.environ["AZURE_DEPLOYMENT_APP_ID"].lower()
            or identity["tenantId"].lower() != os.environ["AZURE_TENANT_ID"].lower()):
        raise SystemExit("The Fabric profile is not signed in as the expected service principal.")

    workspace_id = az(
        sp_profile, "monitor", "log-analytics", "workspace", "show",
        "--subscription", os.environ["AZURE_SUBSCRIPTION_ID"],
        "--resource-group", os.environ["LOG_ANALYTICS_RESOURCE_GROUP"],
        "--workspace-name", os.environ["LOG_ANALYTICS_WORKSPACE"],
        "--query", "customerId", "-o", "tsv",
    )
    try:
        workspace_id = str(uuid.UUID(workspace_id))
    except ValueError:
        raise SystemExit("The Log Analytics workspace ID is not a valid UUID.")
    expected_source = os.environ.get("LOG_ANALYTICS_WORKSPACE_ID")
    if expected_source and expected_source.lower() != workspace_id:
        raise SystemExit("LOG_ANALYTICS_WORKSPACE_ID does not match the selected Log Analytics workspace.")

    reader_profile = os.environ["KEY_VAULT_READER_PROFILE"]
    reader = json.loads(az(reader_profile, "account", "show", "-o", "json"))
    if reader["user"]["type"] != "user":
        raise SystemExit("The Key Vault reader profile must be signed in as the user to grant access.")
    try:
        reader_id = str(uuid.UUID(az(reader_profile, "ad", "signed-in-user", "show", "--query", "id", "-o", "tsv")))
    except ValueError:
        raise SystemExit("The signed-in user's object ID is not a valid UUID.")

    token = az(
        sp_profile, "account", "get-access-token", "--resource",
        "https://api.fabric.microsoft.com", "--query", "accessToken", "-o", "tsv",
    )

    def fabric(method, path, body=None):
        request = urllib.request.Request(
            "https://api.fabric.microsoft.com/v1/" + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers={
                "Authorization": "Bearer " + token, "Content-Type": "application/json",
                "x-ms-fabric-skill": "azmon-mirroredcatalogs-operations-cli",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                details = json.load(error)
            except (ValueError, UnicodeDecodeError):
                details = {}
            if not isinstance(details, dict):
                details = {}
            raise SystemExit(
                f"Fabric request failed: HTTP {error.code}, "
                f"code {details.get('errorCode', 'unknown')}, request ID {details.get('requestId', 'unknown')}."
            )

    existing_id = os.environ.get("AZMON_CONNECTION_ID", "")
    if existing_id:
        try:
            connection_id = str(uuid.UUID(existing_id))
        except ValueError:
            raise SystemExit("AZMON_CONNECTION_ID must be a valid UUID.")
        connection = fabric("GET", "connections/" + connection_id)
        if (connection["connectionDetails"]["type"] != "AzureMonitorMirroredCatalog"
                or connection["connectionDetails"]["path"].split(";", 1)[0].lower() != workspace_id.lower()
                or connection["credentialDetails"]["credentialType"] != "ServicePrincipal"
                or connection.get("myRole") not in ("Owner", "UserWithReshare")):
            raise SystemExit("The existing connection does not match the source, credential, or required sharing role.")
        print(f"Using existing connection: {connection['displayName']} ({connection_id})", flush=True)
    else:
        secret = az(
            reader_profile, "keyvault", "secret", "show",
            "--vault-name", os.environ["AZURE_KEY_VAULT_NAME"],
            "--name", os.environ["AZURE_KEY_VAULT_SECRET_NAME"], "--query", "value", "-o", "tsv",
        )
        if not secret:
            raise SystemExit("The Key Vault secret was empty.")
        body = {
            "connectivityType": "ShareableCloud",
            "displayName": os.environ["AZMON_CONNECTION_NAME"],
            "connectionDetails": {
                "type": "AzureMonitorMirroredCatalog",
                "creationMethod": "AzureMonitorMirroredCatalog.Contents",
                "parameters": [{"name": "workspaceId", "dataType": "Text", "value": workspace_id}],
            },
            "privacyLevel": "Organizational",
            "credentialDetails": {
                "singleSignOnType": "None", "connectionEncryption": "NotEncrypted",
                "skipTestConnection": False,
                "credentials": {
                    "credentialType": "ServicePrincipal", "tenantId": os.environ["AZURE_TENANT_ID"],
                    "servicePrincipalClientId": os.environ["AZURE_DEPLOYMENT_APP_ID"],
                    "servicePrincipalSecret": secret,
                },
            },
        }
        connection = fabric("POST", "connections", body)
        connection_id = str(uuid.UUID(connection["id"]))
        print(f"Connection created: {connection['displayName']} ({connection_id})", flush=True)

    try:
        path = f"connections/{connection_id}/roleAssignments"
        continuation = None
        seen = set()
        existing_assignment = None
        while True:
            page = fabric("GET", path + ("?" + urllib.parse.urlencode({"continuationToken": continuation}) if continuation else ""))
            for assignment in page["value"]:
                principal = assignment["principal"]
                if principal.get("type") == "User" and principal.get("id", "").lower() == reader_id.lower():
                    existing_assignment = assignment
                    break
            if existing_assignment:
                break
            continuation = page.get("continuationToken")
            if not continuation:
                break
            if continuation in seen:
                raise SystemExit("Connection role listing repeated a continuation token.")
            seen.add(continuation)
        existing_role = existing_assignment["role"] if existing_assignment else None
        if existing_role == "Owner":
            print(f"Existing connection Owner access retained for {reader['user']['name']}.")
        else:
            if existing_role == "PendingOwner":
                raise SystemExit("The user's connection ownership is pending; credentials must be updated before it becomes effective.")
            if existing_role not in (None, "User", "UserWithReshare"):
                raise SystemExit(f"The user has connection role {existing_role}; review it before retrying.")
            caller_role = connection.get("myRole")
            if caller_role is None:
                caller_role = fabric("GET", "connections/" + connection_id).get("myRole")
            if caller_role != "Owner":
                raise SystemExit("The service principal must be a connection Owner to grant or update Owner access.")
            if existing_assignment:
                try:
                    assignment_id = str(uuid.UUID(existing_assignment["id"]))
                except (KeyError, ValueError, AttributeError, TypeError):
                    raise SystemExit("The existing connection role assignment has no valid ID.")
                grant = fabric("PATCH", f"{path}/{assignment_id}", {"role": "Owner"})
            else:
                grant = fabric("POST", path, {"principal": {"id": reader_id, "type": "User"}, "role": "Owner"})
            if grant.get("role") == "PendingOwner":
                raise SystemExit("The user's connection ownership is pending; credentials must be updated before it becomes effective.")
            if (grant.get("principal", {}).get("id", "").lower() != reader_id.lower()
                    or grant.get("principal", {}).get("type") != "User" or grant.get("role") != "Owner"):
                raise SystemExit("Fabric did not confirm the requested connection Owner role.")
            print(f"Connection Owner access granted to {reader['user']['name']}.")
    except (SystemExit, urllib.error.URLError, OSError, ValueError, KeyError) as error:
        raise SystemExit(
            f"Connection {connection_id} exists, but access was not confirmed: {error}\n"
            f"After resolving the error, set AZMON_CONNECTION_ID={connection_id} before retrying."
        )
    print(f"Connection setup succeeded: {connection['displayName']} ({connection_id})")
    return {"connectionId": connection_id, "sourceWorkspaceId": workspace_id}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print only verified IDs as JSON; send progress to stderr.")
    args = parser.parse_args()
    with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
        result = setup_connection()
    if args.json:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
