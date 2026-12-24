#!/usr/bin/env python3
"""Seed missing ledger settings on the deployed RTI AIOps Rayfin item."""

import argparse
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid

from azure_deployment import Error, account, bootstrap


APP = Path(__file__).resolve().parents[1] / "apps" / "rti-aiops"
DEFAULT_ITEM = "rti-aiops-app"
SECRET = "SRE_LEDGER_CLIENT_SECRET"
GRAPH = "https://graph.microsoft.com"


def active_item(workspace_id, tenant_id, item_name):
    # Rayfin secret commands use the active registry entry, not the workspace flag from `up`.
    try:
        registry = json.loads((APP / "rayfin/.deployments.json").read_text(encoding="utf-8"))
        entry = registry["deployments"][registry["active"]]
        item_id = str(uuid.UUID(entry["fabricItemId"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Error("Cannot verify the active Rayfin deployment. Deploy RTI AIOps first.") from exc
    if (item_name not in (DEFAULT_ITEM, f"{DEFAULT_ITEM}-{workspace_id[:8]}")
            or entry.get("itemName") != item_name
            or str(entry.get("fabricWorkspaceId")).lower() != workspace_id
            or str(entry.get("fabricTenantId")).lower() != tenant_id):
        raise Error("The active Rayfin item is not the expected RTI AIOps app in the selected workspace and tenant.")
    return item_id


def rayfin(*args, value=""):
    executable = shutil.which("npx")
    if not executable:
        raise Error("npx was not found on PATH.")
    # Use the CLI cached by `up`. Never relay command output: even errors can echo input.
    try:
        result = subprocess.run(
            [executable, "--offline", "--no-install", "@microsoft/rayfin-cli@2.1.0", "--json", "secret", *args],
            cwd=APP, input=value.encode("utf-8"), capture_output=True, timeout=120,
            env={**os.environ, "RAYFIN_TELEMETRY_OPTOUT": "1"},
        )
        response = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise Error(f"Cannot confirm Rayfin secret {args[0]}. Check the CLI, login and connectivity.") from exc
    if not isinstance(response, dict) or response.get("status") != "success":
        raise Error(f"Rayfin secret {' '.join(args)} failed. Check Rayfin sign-in and item permissions.")
    return response


def secret_names():
    result = rayfin("list")
    entries = result.get("secrets")
    if (not isinstance(entries, list) or result.get("count") != len(entries)
            or not all(isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"] for s in entries)):
        raise Error("Rayfin returned an invalid secret list. Refusing to overwrite existing settings.")
    return {s["name"] for s in entries}


def set_secret(name, value):
    if rayfin("set", name, "--stdin", value=value).get("name") != name:
        raise Error(f"Rayfin did not confirm setting {name}.")


def ledger_object_id(client_id):
    app = bootstrap.azure_json("ad", "app", "show", "--id", client_id,
                               "--query", "{id:id,appId:appId,signInAudience:signInAudience}")
    if (not isinstance(app, dict) or str(app.get("appId")).lower() != client_id
            or app.get("signInAudience") != "AzureADMyOrg"):
        raise Error("SRE_LEDGER_CLIENT_ID must identify the selected tenant's single-tenant ledger registration.")
    try:
        return str(uuid.UUID(str(app.get("id"))))
    except ValueError as exc:
        raise Error("Entra did not return a valid ledger application object ID.") from exc


def password_request(object_id, action, body):
    token = bootstrap.azure_cli_token(GRAPH + "/", subscription=os.environ["AZURE_SUBSCRIPTION_ID"])
    request = urllib.request.Request(
        f"{GRAPH}/v1.0/applications/{object_id}/{action}", method="POST", data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(bootstrap.NoRedirect).open(request, timeout=60) as response:
            if action == "addPassword" and response.status == 200:
                return json.load(response)
            if action == "removePassword" and response.status == 204:
                return None
    except urllib.error.HTTPError as exc:
        exc.close()
        raise Error(f"Graph {action} failed (HTTP {exc.code}). Check ledger app ownership, "
                    "credential permissions and the tenant's secret lifetime policy.") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise Error(f"Graph {action} was not confirmed. Inspect SRE_LEDGER_RAYFIN in Entra before retrying.") from exc
    raise Error(f"Unexpected Graph {action} status. Inspect SRE_LEDGER_RAYFIN in Entra before retrying.")


def seed(workspace_id, client_id, item_name=DEFAULT_ITEM):
    account()
    tenant_id = os.environ["AZURE_TENANT_ID"].lower()
    if client_id in (os.environ["AZURE_DEPLOYMENT_APP_ID"].lower(), os.environ.get("SRE_CALLER_CLIENT_ID", "").lower()):
        raise Error("Use a dedicated ledger registration, not the deployment or trigger caller app.")
    item_id = active_item(workspace_id, tenant_id, item_name)
    names = secret_names()
    settings = {"SRE_TENANT_ID": tenant_id, "SRE_LEDGER_CLIENT_ID": client_id}
    if SECRET in names and settings.keys() <= names:
        print("Rayfin ledger settings already present. Kept all three without reading values or rotating credentials.")
        return

    object_id = ledger_object_id(client_id) if SECRET not in names else None
    for name, value in settings.items():
        if name not in names:
            set_secret(name, value)

    if object_id:
        start = datetime.now(timezone.utc).replace(microsecond=0)
        end = start + timedelta(days=365)
        credential = password_request(object_id, "addPassword", {"passwordCredential": {
            "displayName": "SRE_LEDGER_RAYFIN", "startDateTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endDateTime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }})
        try:
            key_id = str(uuid.UUID(credential["keyId"]))
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise Error("No valid credential ID returned. Inspect SRE_LEDGER_RAYFIN in Entra before retrying.") from exc
        try:
            value = credential.get("secretText")
            if not isinstance(value, str) or not 8 <= len(value.strip()) <= 1024 or any(c in value for c in "\r\n\0"):
                raise Error("Graph returned no usable ledger secret.")
            if active_item(workspace_id, tenant_id, item_name) != item_id:
                raise Error("The active Rayfin item changed during ledger setup.")
            set_secret(SECRET, value)
            confirmed = secret_names()
            if SECRET not in confirmed:
                raise Error("Rayfin did not list the new ledger secret after upload.")
        except (Error, KeyboardInterrupt) as exc:
            try:
                password_request(object_id, "removePassword", {"keyId": key_id})
            except Error as cleanup:
                raise Error(f"Ledger upload failed. Revoke the new Entra credential {key_id} manually. {cleanup}") from exc
            raise Error(f"New ledger credential revoked. Check Rayfin before retrying. {exc}") from exc
        print(f"Created the ledger credential; rotate before {end.date()} UTC.")
    else:
        confirmed = secret_names()

    if not (settings.keys() | {SECRET}) <= confirmed:
        raise Error("Rayfin did not confirm all three ledger settings. Check the item and Entra before retrying.")
    print(f"Verified the three Rayfin ledger setting names on {item_name}. Existing values were retained.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--workspace-id", type=bootstrap.uuid_argument, required=True)
    parser.add_argument("--item-name", default=DEFAULT_ITEM, help="Expected RTI AIOps item selected by setup.")
    parser.add_argument("--ledger-client-id", type=bootstrap.uuid_argument, required=True)
    args = parser.parse_args()
    try:
        seed(args.workspace_id, args.ledger_client_id, args.item_name)
    except Error as exc:
        parser.exit(1, f"SRE ledger setup stopped: {exc}\n")
    except (KeyError, ValueError, TypeError) as exc:
        parser.exit(1, f"Invalid ledger deployment settings or app metadata ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
