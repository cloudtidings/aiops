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
from azure_deployment import ArmReader, Error, account, bootstrap, fabric_client, load_script, reader_identity


def service_principal_profile():
    defaults = {
        "AZURE_TENANT_ID": "0e3a70ba-c59d-43d2-b4d0-91f9cb142532",
        "AZURE_SUBSCRIPTION_ID": "c291f59f-68e3-4b6c-9081-84af376d50d1",
        "LOG_ANALYTICS_RESOURCE_GROUP": "rg-observability",
        "LOG_ANALYTICS_WORKSPACE": "law-centralised",
        "AZURE_DEPLOYMENT_APP_ID": "4e319d9a-1e92-47a6-9660-feacd92f87a9",
        "AZURE_KEY_VAULT_NAME": "kv-observability-vault",
        "AZURE_KEY_VAULT_SECRET_NAME": "rti-aiops-deployment-client-secret",
        "FABRIC_SP_PROFILE": os.environ.get("AZURE_CONFIG_DIR", ""),
        "KEY_VAULT_READER_PROFILE": os.path.expanduser("~/.azure"),
        "AZMON_CONNECTION_NAME": "law-centralised-mirror",
    }
    for name, value in defaults.items():
        os.environ.setdefault(name, value)
    if not os.environ["FABRIC_SP_PROFILE"]:
        raise Error("Set FABRIC_SP_PROFILE to the signed-in service-principal Azure CLI profile.")
    profile = os.environ["FABRIC_SP_PROFILE"]
    user = account(profile)
    if (user.get("type") != "servicePrincipal"
            or user.get("name", "").lower() != os.environ["AZURE_DEPLOYMENT_APP_ID"].lower()):
        raise Error("The Fabric profile is not signed in as the expected service principal.")
    return profile


def service_principal_credentials():
    az_command = shutil.which("az")
    if not az_command:
        raise Error("Azure CLI was not found on PATH.")
    result = subprocess.run(
        [az_command, "keyvault", "secret", "show", "--vault-name", os.environ["AZURE_KEY_VAULT_NAME"],
         "--name", os.environ["AZURE_KEY_VAULT_SECRET_NAME"], "--query", "value", "-o", "tsv", "--only-show-errors"],
        env={**os.environ, "AZURE_CONFIG_DIR": os.environ["KEY_VAULT_READER_PROFILE"],
             "AZURE_LOGGING_ENABLE_LOG_FILE": "false", "AZURE_CORE_COLLECT_TELEMETRY": "false"},
        text=True, capture_output=True,
    )
    if result.returncode or not result.stdout.strip():
        raise Error("Cannot read a nonempty Key Vault secret. Check reader access, RBAC propagation and private DNS.")
    return {
        "credentialType": azmon.SP, "tenantId": os.environ["AZURE_TENANT_ID"],
        "servicePrincipalClientId": os.environ["AZURE_DEPLOYMENT_APP_ID"],
        "servicePrincipalSecret": result.stdout.strip(),
    }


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
    env = os.environ
    reader = None
    if mode == azmon.WORKSPACE:
        if grant_private_secret:
            raise Error("WorkspaceIdentity does not use a Key Vault credential.")
        azmon.verify_user(account())
    elif grant_setup_owners:
        # Resolve the app under the deployment login, not the separate Fabric SP profile.
        account()
    deployment_id = ArmReader().deployment_principal() if grant_setup_owners else None
    profile = service_principal_profile() if mode == azmon.SP else None
    source_id = bootstrap.azure_json(
        "monitor", "log-analytics", "workspace", "show", "--subscription", env["AZURE_SUBSCRIPTION_ID"],
        "--resource-group", env["LOG_ANALYTICS_RESOURCE_GROUP"], "--workspace-name", env["LOG_ANALYTICS_WORKSPACE"],
        "--query", "customerId", profile=profile,
    )
    source_id = str(uuid.UUID(str(source_id)))
    if env.get("LOG_ANALYTICS_WORKSPACE_ID") and env["LOG_ANALYTICS_WORKSPACE_ID"].lower() != source_id:
        raise Error("LOG_ANALYTICS_WORKSPACE_ID does not match the selected Log Analytics workspace.")

    client = fabric_client(profile, azmon=True)
    if mode == azmon.WORKSPACE:
        workspace_id = str(uuid.UUID(env["FABRIC_WORKSPACE_ID"]))
        _, _, workspace = client.request("GET", "/workspaces/" + workspace_id)
        if not azmon.workspace_principal(workspace, workspace_id):
            raise Error("No Fabric workspace identity. Enable ENABLE_AZMON_IDENTITY or provision it first.")
    else:
        reader = reader_identity()
    owners = azmon.connection_owners(deployment_id, reader)
    connection = azmon.resolve_connection(client, source_id, mode)
    if connection:
        connection_id = connection["id"]
        print(f"Using existing connection: {connection['displayName']} ({connection_id})", flush=True)
    else:
        print("No matching connection visible. If one already exists, grant this caller a connection role "
              "and set AZMON_CONNECTION_ID to avoid duplication.", flush=True)
        details = azmon.connection_details(client, source_id, mode)
        name = env["AZMON_CONNECTION_NAME"]
        if not name.strip():
            raise Error("AZMON_CONNECTION_NAME must not be blank.")
        if reader:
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
        connection_id = str(uuid.UUID(created["id"]))
        connection = azmon.get_connection(client, connection_id, source_id, mode)
        print(f"Connection created: {connection['displayName']} ({connection_id})", flush=True)

    if owners:
        try:
            share_connection(client, connection, owners)
        except (Error, OSError, ValueError, KeyError, TypeError) as error:
            raise Error(
                f"Connection {connection_id} exists, but access was not confirmed: {error}\n"
                f"After resolving the error, set AZMON_CONNECTION_ID={connection_id} before retrying."
            ) from error
    print(f"Connection setup succeeded: {connection['displayName']} ({connection_id})")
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
