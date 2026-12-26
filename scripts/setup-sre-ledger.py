#!/usr/bin/env python3
"""Seed missing ledger, Eventhouse and mirror access settings on the deployed RTI AIOps Rayfin item."""

import argparse
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid

from azure_deployment import Error, account, bootstrap, required_env


APP = Path(__file__).resolve().parents[1] / "apps" / "rti-aiops"
DEFAULT_ITEM = "rti-aiops-app"
SECRET = "SRE_LEDGER_CLIENT_SECRET"
GRAPH = "https://graph.microsoft.com"
MIRROR_LISTS = ("AIOPS_MIRROR_REFRESH_OPERATORS", "AIOPS_MIRROR_SHORTCUT_OPERATORS")
EMAIL = re.compile(r"[A-Za-z0-9._%+'#-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\.[A-Za-z]{2,}")


def active_deployment(workspace_id, tenant_id):
    # Rayfin secret commands use the active registry entry, not the workspace flag from `up`.
    try:
        registry = json.loads((APP / "rayfin/.deployments.json").read_text(encoding="utf-8"))
        entry = registry["deployments"][registry["active"]]
        item_id = str(uuid.UUID(entry["fabricItemId"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Error("Cannot verify the active Rayfin deployment. Deploy RTI AIOps first.") from exc
    if (entry.get("itemName") not in (DEFAULT_ITEM, f"{DEFAULT_ITEM}-{workspace_id[:8]}")
            or str(entry.get("fabricWorkspaceId")).lower() != workspace_id
            or str(entry.get("fabricTenantId")).lower() != tenant_id):
        raise Error("The active Rayfin item is not the expected RTI AIOps app in the selected workspace and tenant.")
    return entry["itemName"], item_id


def active_item(workspace_id, tenant_id, item_name):
    name, item_id = active_deployment(workspace_id, tenant_id)
    if name != item_name:
        raise Error("The active RTI AIOps item name does not match the selected deployment.")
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
        raise Error(f"Graph {action} failed (HTTP {exc.code}). Check app ownership, "
                    "credential permissions and the tenant's secret lifetime policy.") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise Error(f"Graph {action} was not confirmed. Inspect the Entra app before retrying.") from exc
    raise Error(f"Unexpected Graph {action} status. Inspect the Entra app before retrying.")


def upload_credential(object_id, setting, store):
    label = {SECRET: "ledger", "SRE_CALLER_CLIENT_SECRET": "caller"}[setting]
    display_name = f"SRE_{label.upper()}_RAYFIN"
    start = datetime.now(timezone.utc).replace(microsecond=0)
    end = start + timedelta(days=365)
    credential = password_request(object_id, "addPassword", {"passwordCredential": {
        "displayName": display_name, "startDateTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endDateTime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }})
    try:
        key_id = str(uuid.UUID(credential["keyId"]))
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise Error(f"No valid credential ID returned. Inspect {display_name} in Entra before retrying.") from exc
    try:
        value = credential.get("secretText")
        if not isinstance(value, str) or not 8 <= len(value.strip()) <= 1024 or any(c in value for c in "\r\n\0"):
            raise Error(f"Graph returned no usable {label} secret.")
        store(setting, value)
        confirmed = secret_names()
        if setting not in confirmed:
            raise Error(f"Rayfin did not list the new {label} secret after upload.")
    except (Error, KeyboardInterrupt) as exc:
        try:
            password_request(object_id, "removePassword", {"keyId": key_id})
        except Error as cleanup:
            raise Error(f"Revoke the new Entra {label} credential {key_id} manually. {cleanup}") from exc
        raise Error(f"New {label} credential revoked. Check Rayfin before retrying. {exc}") from exc
    print(f"Created the {label} credential; rotate before {end.date()} UTC.")
    return confirmed


def eventhouse_settings(workspace_id):
    if required_env("FABRIC_WORKSPACE_ID").lower() != workspace_id:
        raise Error("The bootstrapped Eventhouse and the selected Rayfin app must share a workspace.")
    uri = required_env("KUSTO_CLUSTER_URI")
    database = required_env("KUSTO_DATABASE")
    bootstrap.kusto_management_url(uri)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,127}", database):
        raise Error("Invalid Eventhouse database name in KUSTO_DATABASE.")
    return {"AIOPS_KQL_QUERY_URI": uri.rstrip("/"), "AIOPS_KQL_DATABASE": database}


def mirror_settings():
    settings = {}
    for key in MIRROR_LISTS:
        raw = os.environ.pop(key, "")
        if not raw:
            continue
        if key == "AIOPS_MIRROR_REFRESH_OPERATORS" and raw == "authenticated":
            settings[key] = raw
            continue
        emails = [entry.strip().lower() for entry in raw.split(",")]
        if (len(emails) > 200 or "\r" in raw or "\n" in raw
                or not all(len(email) <= 320 and EMAIL.fullmatch(email) for email in emails)):
            raise Error(f"{key} requires 1 to 200 comma-separated Fabric sign-in emails, not domains or wildcards.")
        settings[key] = ",".join(dict.fromkeys(emails))
    if not settings:
        raise Error("Provide at least one nonempty mirror operator list or omit --mirror-operators.")
    return settings


def seed(workspace_id, client_id, item_name=DEFAULT_ITEM, *, with_eventhouse=False, with_mirror_operators=False):
    operators = mirror_settings() if with_mirror_operators else {}
    if not client_id and not operators:
        raise Error("Select a ledger registration or supply mirror operators.")
    if client_id and client_id.lower() in (required_env("AZURE_DEPLOYMENT_APP_ID").lower(),
                                           os.environ.get("SRE_CALLER_CLIENT_ID", "").lower(),
                                           os.environ.get("SRE_AGENT_IDENTITY_CLIENT_ID", "").lower()):
        raise Error("Use a dedicated ledger registration, not the deployment app, trigger caller or SRE Agent identity.")
    account()
    tenant_id = os.environ["AZURE_TENANT_ID"].lower()
    settings = {"SRE_TENANT_ID": tenant_id, "SRE_LEDGER_CLIENT_ID": client_id} if client_id else {}
    if with_eventhouse:
        settings.update(eventhouse_settings(workspace_id))
    settings.update(operators)
    requested = settings.keys() | ({SECRET} if client_id else set())
    item_id = active_item(workspace_id, tenant_id, item_name)
    names = secret_names()
    if requested <= names:
        print(f"All requested Rayfin settings already present on {item_name}. No values read or credentials rotated.")
        return

    def store(name, value):
        if active_item(workspace_id, tenant_id, item_name) != item_id:
            raise Error("The active Rayfin item changed during RTI AIOps setup.")
        set_secret(name, value)

    object_id = ledger_object_id(client_id) if client_id and SECRET not in names else None
    for name, value in settings.items():
        if name not in names:
            store(name, value)

    confirmed = upload_credential(object_id, SECRET, store) if object_id else secret_names()
    if not requested <= confirmed:
        raise Error("Rayfin did not confirm all requested settings. Check the item and Entra before retrying.")
    print(f"Verified the requested Rayfin setting names on {item_name}. Existing values were retained.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--workspace-id", type=bootstrap.uuid_argument)
    parser.add_argument("--item-name", default=DEFAULT_ITEM, help="Expected RTI AIOps item selected by setup.")
    parser.add_argument("--ledger-client-id", type=bootstrap.uuid_argument)
    parser.add_argument("--mirror-operators", action="store_true",
                        help="Use the separate mirror operator lists from the environment. Without --apply, validate only.")
    parser.add_argument("--with-eventhouse", action="store_true",
                        help="Fill missing KQL settings from the workspace and Eventhouse exported by setup.sh.")
    args = parser.parse_args()
    try:
        if not args.apply:
            if not args.mirror_operators or args.ledger_client_id or args.with_eventhouse:
                parser.error("Use --apply for deployment or --mirror-operators alone to validate operator lists.")
            mirror_settings()
            print("Validated RTI AIOps mirror operator input. No changes made.")
            return
        if not args.workspace_id:
            parser.error("--apply requires --workspace-id.")
        seed(args.workspace_id, args.ledger_client_id, args.item_name, with_eventhouse=args.with_eventhouse,
             with_mirror_operators=args.mirror_operators)
    except Error as exc:
        parser.exit(1, f"RTI AIOps settings stopped: {exc}\n")
    except (KeyError, ValueError, TypeError) as exc:
        parser.exit(1, f"Invalid RTI AIOps deployment settings or app metadata ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
