#!/usr/bin/env python3
"""Create or reuse an Azure Monitor connection with the selected Fabric credential."""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import uuid

import azmon
from azure_deployment import ArmReader, Error, account, bootstrap, fabric_client, load_script, reader_identity, required_env


def service_principal_credentials():
    vault = required_env("AZURE_KEY_VAULT_NAME")
    secret_name = required_env("AZURE_KEY_VAULT_SECRET_NAME")
    az_command = shutil.which("az")
    if not az_command:
        raise Error("Azure CLI was not found on PATH.")
    result = subprocess.run(
        [az_command, "keyvault", "secret", "show", "--vault-name", vault,
         "--name", secret_name, "--query", "value", "-o", "tsv", "--only-show-errors"],
        env={**os.environ, "AZURE_CONFIG_DIR": os.environ["KEY_VAULT_READER_PROFILE"],
             "AZURE_LOGGING_ENABLE_LOG_FILE": "false", "AZURE_CORE_COLLECT_TELEMETRY": "false"},
        text=True, capture_output=True,
    )
    secret = result.stdout.strip()
    if result.returncode or not secret:
        raise Error("Cannot read a nonempty Key Vault secret. Check reader access, RBAC propagation and private DNS.")
    return {
        "credentialType": azmon.SP, "tenantId": os.environ["AZURE_TENANT_ID"],
        "servicePrincipalClientId": os.environ["AZURE_DEPLOYMENT_APP_ID"],
        "servicePrincipalSecret": secret,
    }


def create_connection(client, source_id, mode, reader, grant_private_secret):
    print("No matching connection visible. If one already exists, grant this caller a connection role "
          "and set AZMON_CONNECTION_ID to avoid duplication.", flush=True)
    name = os.environ.get("AZMON_CONNECTION_NAME", "")
    if not name.strip():
        raise Error("Set AZMON_CONNECTION_NAME to allow creation of a new connection.")

    details = azmon.connection_details(client, source_id, mode)
    if mode == azmon.SP:
        if grant_private_secret:
            load_script("setup-key-vault").grant_reader(ArmReader(), reader[1])
        credentials = service_principal_credentials()
    else:
        credentials = {"credentialType": azmon.WORKSPACE}
    body = {
        "connectivityType": "ShareableCloud",
        "displayName": name,
        "connectionDetails": details,
        "privacyLevel": "Organizational",
        "credentialDetails": {
            "singleSignOnType": "None", "connectionEncryption": "NotEncrypted",
            "skipTestConnection": False, "credentials": credentials,
        },
    }
    created = client.mutate("POST", "/connections", body, result=True)
    try:
        return str(uuid.UUID(str(created["id"])))
    except (KeyError, TypeError, ValueError) as exc:
        raise Error("Fabric returned no valid connection ID. Check existing connections before retrying.") from exc


def share_connection(client, connection, owners):
    changes = azmon.connection_owner_plan(client, connection, owners)
    for method, path, body in changes.values():
        client.mutate(method, path, body)
    if changes:
        # Verify the saved principals and roles, not the write response. Never replay grants while waiting.
        for attempt in range(4):
            missing = azmon.connection_owner_plan(client, connection, owners)
            if not missing:
                break
            if attempt < 3:
                client.sleep(5)
        else:
            labels = ", ".join(owners[principal_id][1] for principal_id in missing)
            raise Error(f"Fabric did not confirm connection Owner access for {labels}.")
    for principal_id, (_, label) in owners.items():
        if principal_id in changes:
            print(f"Connection Owner access granted to {label}.")
        else:
            print(f"Existing connection Owner access retained for {label}.")


def setup_connection(mode, grant_private_secret, grant_setup_owners):
    if mode == azmon.WORKSPACE:
        if grant_private_secret:
            raise Error("WorkspaceIdentity does not use a Key Vault credential.")
        azmon.verify_user(account())
    elif grant_setup_owners:
        # Resolve the app under the deployment login, not the separate Fabric SP profile.
        account()
    deployment_id = ArmReader().deployment_principal() if grant_setup_owners else None
    profile = azmon.service_principal_profile() if mode == azmon.SP else None
    customer_id = bootstrap.azure_json(
        "monitor", "log-analytics", "workspace", "show", "--subscription", os.environ["AZURE_SUBSCRIPTION_ID"],
        "--resource-group", required_env("LOG_ANALYTICS_RESOURCE_GROUP"),
        "--workspace-name", required_env("LOG_ANALYTICS_WORKSPACE"),
        "--query", "customerId", profile=profile,
    )
    source_id = azmon.source_workspace_id(customer_id)

    client = fabric_client(profile, azmon=True)
    if mode == azmon.WORKSPACE:
        workspace_id = str(uuid.UUID(required_env("FABRIC_WORKSPACE_ID")))
        _, _, workspace = client.request("GET", "/workspaces/" + workspace_id)
        if not azmon.workspace_principal(workspace, workspace_id):
            raise Error("No Fabric workspace identity. Enable ENABLE_AZMON_IDENTITY or provision it first.")
    reader = reader_identity() if mode == azmon.SP else None
    owners = azmon.connection_owners(deployment_id, reader)
    existing = azmon.resolve_connection(client, source_id, mode)
    connection_id = existing["id"] if existing else create_connection(
        client, source_id, mode, reader, grant_private_secret)
    try:
        connection = existing or azmon.get_connection(client, connection_id, source_id, mode)
        label = f"{connection['displayName']} ({connection_id})"
        if owners:
            share_connection(client, connection, owners)
    except (Error, OSError, ValueError, KeyError, TypeError) as error:
        raise Error(
            f"Connection {connection_id} could not be verified: {error}\n"
            f"After resolving the error, set AZMON_CONNECTION_ID={connection_id} before retrying."
        ) from error
    print(f"Connection setup succeeded: {label} [{'reused' if existing else 'created'}]. "
          "Use the separate mirrored catalog ID for status and refresh.")
    return {"connectionId": connection_id, "sourceWorkspaceId": source_id}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    azmon.add_auth_mode(parser)
    parser.add_argument("--grant-setup-owners", action="store_true",
                        help="Ensure connection Owner for the service principal of AZURE_DEPLOYMENT_APP_ID "
                             "and the user or group in FABRIC_ADMIN_PRINCIPAL_ID.")
    parser.add_argument("--grant-private-secret", action="store_true",
                        help="Grant the reader access to the setup-managed private secret only for a new SP connection.")
    parser.add_argument("--json", action="store_true", help="Print only verified IDs as JSON; send progress to stderr.")
    args = parser.parse_args()
    try:
        with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
            result = setup_connection(args.auth_mode, args.grant_private_secret, args.grant_setup_owners)
    except (Error, KeyError, TypeError, ValueError, OSError) as exc:
        raise SystemExit(f"Connection setup failed: {exc}") from exc
    if args.json:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
