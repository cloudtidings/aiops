#!/usr/bin/env python3
"""Apply selected RTI AIOps agent settings from a secure terminal, never from command-line values."""

import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
import warnings

from azure_deployment import ArmReader, Error, account, bootstrap, load_script, required_env


rayfin = load_script("setup-sre-ledger")
setup = load_script("setup-sre-agent")
provision = load_script("provision-sre-agent")
required, optional = setup.declared_secrets()
SETTINGS = [name for name in required + optional if name not in rayfin.MIRROR_LISTS]
CALLER = "SRE_CALLER_CLIENT_ID"
PASSWORD = "SRE_CALLER_CLIENT_SECRET"
OPERATORS = "SRE_OPERATORS"
TRIGGER = "SRE_TRIGGER_URL"
REVIEW = "SRE_TRIGGER_REVIEW_VERIFIED"
AGENT_SETTINGS = {CALLER, PASSWORD, OPERATORS, TRIGGER, REVIEW}


class Pending(Error):
    """An integration check or operator approval is still outstanding."""


def masked(name, *, optional=False):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            value = getpass.getpass(f"{name} (hidden{', Enter to skip' if optional else ''}): ")
        except (getpass.GetPassWarning, OSError) as exc:
            raise Error("Secure input unavailable. Run from an interactive terminal.") from exc
    if optional and not value:
        return None
    if not value.strip() or value != value.strip() or any(c in value for c in "\r\n\0"):
        raise Error(f"Enter a nonempty, single-line {name} without surrounding spaces. No changes made.")
    return value


def validate(values):
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("validate-aiops-settings.mjs"))],
            input=json.dumps(values).encode(), capture_output=True, timeout=30,
        )
        invalid = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise Error("Cannot validate the settings. Check Node.js 24+ and the RTI AIOps checkout.") from exc
    if not isinstance(invalid, list) or not all(name in SETTINGS for name in invalid):
        raise Error("Settings validation failed. Check Node.js 24+ and the RTI AIOps checkout.")
    if invalid:
        raise Error(f"Invalid settings: {', '.join(invalid)}. Check the formats in Agent setup. No changes made.")


def review_value(trigger):
    validate({TRIGGER: trigger})
    try:
        url = urlsplit(trigger)
    except ValueError as exc:
        raise Error("Invalid SRE_TRIGGER_URL. No changes made.") from exc
    return f"review-verified:{url.hostname}:{url.path.rsplit('/', 1)[-1]}"


def confirm_review(trigger):
    value = review_value(trigger)
    print("In the SRE Agent portal, check Automation > HTTP triggers. Confirm that the exact agent host "
          "and trigger you entered are enabled and in Review mode.")
    if input("Type REVIEW only after verifying this in the portal: ") != "REVIEW":
        raise Error("Review not confirmed. No changes made.")
    return value


def reviewed_trigger(agent_name):
    arm = ArmReader()
    scope = arm.group(required_env("RESOURCE_GROUP")) + provision.AGENT_PATH + agent_name
    try:
        agent = arm.get(scope, provision.API_AGENT)
    except Error as exc:
        print(f"UNVERIFIED: Cannot check the selected SRE Agent. Trigger settings skipped. {exc}")
        return {}
    expected = provision.report_http_trigger(arm, scope, agent, lambda message: print("UNVERIFIED: " + message))
    if not expected:
        return {}
    print("After testing the Eventhouse connector and all six Kusto tools, copy the exact Trigger URL "
          "from the portal. Skip to leave investigations disabled.")
    trigger = masked(TRIGGER, optional=True)
    if not trigger:
        return {}
    if trigger != expected:
        raise Error("The URL does not match the selected agent and named HTTP trigger. No changes made.")
    return {TRIGGER: trigger, REVIEW: confirm_review(trigger)}


def find_caller(agent_name):
    client_id = os.environ.get(CALLER, "").lower()
    if client_id:
        return client_id
    name = agent_name + "-trigger-caller"
    matches = bootstrap.azure_json("ad", "app", "list", "--display-name", name, "--all",
                                   "--query", "[].{name:displayName,appId:appId}")
    if not isinstance(matches, list) or not all(isinstance(app, dict) and app.get("name") == name for app in matches):
        raise Error("Cannot verify caller registration search. Specify SRE_CALLER_CLIENT_ID.")
    if len(matches) > 1:
        raise Error("Several caller registrations match. Specify SRE_CALLER_CLIENT_ID to select one.")
    return str(matches[0].get("appId")).lower() if matches else None


def verified_caller(client_id, reserved):
    if not provision.GUID.fullmatch(client_id) or client_id in reserved:
        raise Error("SRE_CALLER_CLIENT_ID must be a dedicated application client ID, not the deployment, ledger or agent identity.")
    app = bootstrap.azure_json("ad", "app", "show", "--id", client_id, "--query",
                               "{id:id,appId:appId,audience:signInAudience,public:isFallbackPublicClient,"
                               "redirects:[web.redirectUris,spa.redirectUris,publicClient.redirectUris]}")
    if (not isinstance(app, dict) or str(app.get("appId")).lower() != client_id
            or not provision.GUID.fullmatch(str(app.get("id"))) or app.get("audience") != "AzureADMyOrg"
            or app.get("public") or app.get("redirects") != [[], [], []]):
        raise Error("Expected a single-tenant caller registration without interactive redirects.")
    sp = bootstrap.azure_json("ad", "sp", "show", "--id", client_id,
                              "--query", "{id:id,appId:appId,enabled:accountEnabled,type:servicePrincipalType}")
    if (not isinstance(sp, dict) or str(sp.get("appId")).lower() != client_id
            or not provision.GUID.fullmatch(str(sp.get("id"))) or sp.get("enabled") is not True or sp.get("type") != "Application"):
        raise Error("Confirm an enabled application service principal for SRE_CALLER_CLIENT_ID in this tenant.")
    return app["id"], sp["id"]


def select_caller(agent_name, interactive, reserved):
    client_id = find_caller(agent_name) if interactive else os.environ.get(CALLER, "").lower()
    if not client_id:
        name = agent_name + "-trigger-caller"
        if not interactive or input(f"Type CREATE to register {name} and its service principal, or Enter to skip: ") != "CREATE":
            return None
        app = bootstrap.azure_json("ad", "app", "create", "--display-name", name,
                                   "--sign-in-audience", "AzureADMyOrg")
        if (not isinstance(app, dict) or app.get("displayName") != name
                or not provision.GUID.fullmatch(str(app.get("appId")))):
            raise Error("Cannot confirm the new caller. Inspect Entra before retrying.")
        client_id = app["appId"].lower()
        print(f"Created caller {client_id}. Verify its agent-scoped thread permissions before use.")
        bootstrap.azure_json("ad", "sp", "create", "--id", client_id)
    object_id, _ = verified_caller(client_id, reserved)
    if interactive and input(f"Verify dedicated caller {client_id} in Entra. Type USE to add a 365-day credential, "
                             "or Enter to skip: ") != "USE":
        return None
    return client_id, object_id


def seed_missing(tenant_id, check_target, interactive, *, integration=None):
    operators = integration.operators if integration else os.environ.pop(OPERATORS, "")
    for key in (PASSWORD, TRIGGER, REVIEW):
        os.environ.pop(key, None)
    existing = rayfin.secret_names()
    if AGENT_SETTINGS <= existing:
        print("All SRE Agent setting names are present. No credentials rotated. Verify values in Agent setup.")
        return
    if required_env("AZURE_TENANT_ID").lower() != tenant_id:
        raise Error("The selected Azure tenant does not match the RTI AIOps item.")
    user = account()
    agent = integration.sre_agent if integration else required_env("SRE_AGENT_NAME")
    if not provision.AGENT_NAME.fullmatch(agent):
        raise Error("Invalid SRE_AGENT_NAME.")
    values = {}
    if OPERATORS not in existing:
        if not operators and interactive:
            print("Approved Fabric sign-in emails, comma-separated. An @domain entry allows its entire domain.")
            operators = masked(OPERATORS, optional=True)
        if operators:
            if any(c in operators for c in "\r\n\0"):
                raise Error("SRE_OPERATORS must be a single line.")
            values[OPERATORS] = operators
            validate(values)
    if not integration and interactive and REVIEW not in existing and user.get("type") == "user":
        values.update(reviewed_trigger(agent))
        if TRIGGER in existing:
            values.pop(TRIGGER, None)
    elif REVIEW in existing and TRIGGER not in existing:
        print("Missing trigger URL: use Settings > Agent setup to replace the URL and confirm Review together.")
    caller = None
    if not existing.intersection({CALLER, PASSWORD}) and (interactive or os.environ.get(CALLER)):
        check_target()
        ledger = integration.ledger_client_id if integration else required_env("SRE_LEDGER_CLIENT_ID")
        reader = integration.agent_identity_client_id if integration else required_env("SRE_AGENT_IDENTITY_CLIENT_ID")
        caller = select_caller(agent, interactive, {ledger.lower(), reader.lower(), required_env("AZURE_DEPLOYMENT_APP_ID").lower()})
        if caller:
            values[CALLER] = caller[0]
    elif len(existing.intersection({CALLER, PASSWORD})) == 1:
        print("Incomplete caller pair: use Settings > Agent setup to repair it. No credential issued.")
    if values or caller:
        existing = save_missing(check_target, existing, values, interactive, caller)
    print("Remaining SRE Agent settings:", ", ".join(sorted(AGENT_SETTINGS - existing)) or "none missing by name")
    print("No roles granted by this step. The integration check verifies the caller separately.")
    return caller[0] if caller else None


def save_missing(check_target, existing, values, interactive, caller=None):
    requested = set(values) | ({PASSWORD} if caller else set())
    print("Add missing settings:", ", ".join(sorted(requested)))
    if interactive and input("Type SAVE to add these settings to the active item, or Enter to leave pending: ") != "SAVE":
        raise Pending("No Rayfin settings saved in this step. Check any newly registered Entra app before retrying.")

    def store(key, value):
        check_target()
        if key in rayfin.secret_names():
            raise Error(f"{key} appeared during setup. Refusing to overwrite it.")
        check_target()
        rayfin.set_secret(key, value)
        check_target()

    check_target()
    if existing.intersection(AGENT_SETTINGS) != rayfin.secret_names().intersection(AGENT_SETTINGS):
        raise Error("Agent settings changed during setup. Check again before retrying.")
    for key, value in values.items():
        if key != REVIEW:
            store(key, value)
    confirmed = rayfin.upload_credential(caller[1], PASSWORD, store) if caller else rayfin.secret_names()
    if not (requested - {REVIEW}) <= confirmed or (REVIEW in values and TRIGGER not in confirmed):
        raise Error("Rayfin did not confirm the requested settings. Review the item before retrying.")
    if REVIEW in values:
        store(REVIEW, values[REVIEW])
        confirmed = rayfin.secret_names()
        if REVIEW not in confirmed:
            raise Error("Rayfin did not confirm the Review setting. Check the item before retrying.")
    check_target()
    return confirmed


def configure(tenant_id, workspace_id, item_id, settings, *, setup_mode=None):
    def check_target():
        name, active_id = rayfin.active_deployment(workspace_id, tenant_id)
        if active_id != item_id:
            raise Error("The active Rayfin item does not match the app that generated this command.")
        return name

    if setup_mode != "unattended" and not sys.stdin.isatty():
        raise Error("Use an interactive terminal. Piped input is not accepted.")
    name = check_target()
    print(f"Target: {name} ({item_id}) in workspace {workspace_id}, tenant {tenant_id}.")
    if setup_mode:
        return seed_missing(tenant_id, check_target, setup_mode == "interactive")
    existing = rayfin.secret_names()
    print("Add:", ", ".join(key for key in settings if key not in existing) or "none")
    print("Replace:", ", ".join(key for key in settings if key in existing) or "none")
    print("Use separate caller and ledger registrations. Ctrl+C cancels before saving.")
    values = {key: masked(key) for key in settings if key != REVIEW}
    if "SRE_TENANT_ID" in values and values["SRE_TENANT_ID"].lower() != tenant_id:
        raise Error("SRE_TENANT_ID must match the app tenant. No changes made.")
    if REVIEW in settings:
        if TRIGGER not in values:
            print("Re-enter the current trigger URL for verification only. The stored URL will not be replaced.")
            values[TRIGGER] = masked(TRIGGER)
        values[REVIEW] = confirm_review(values[TRIGGER])
    validate(values)
    if input("Type SAVE to apply the listed changes to this Rayfin item: ") != "SAVE":
        raise Error("Cancelled. No changes made.")

    check_target()
    if set(settings) & existing != set(settings) & rayfin.secret_names():
        raise Error("The selected settings changed during setup. Check again before retrying.")
    for key in sorted(settings, key=lambda key: key == REVIEW):
        check_target()
        rayfin.set_secret(key, values[key])
        print(f"Saved {key}.")
    check_target()
    if not set(settings) <= rayfin.secret_names():
        raise Error("Rayfin did not confirm all selected names. Check the item before retrying.")
    print("Rayfin confirmed the selected names. Allow a few minutes for caching, then use Check again in Agent setup.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", required=True, type=bootstrap.uuid_argument)
    parser.add_argument("--workspace-id", required=True, type=bootstrap.uuid_argument)
    parser.add_argument("--item-id", required=True, type=bootstrap.uuid_argument)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--settings", nargs="+", choices=SETTINGS, metavar="NAME", default=[])
    selection.add_argument("--setup-missing", choices=("interactive", "unattended"),
                           help="Installer only: add missing caller and operator settings; Review requires an interactive portal check.")
    parser.add_argument("--apply", action="store_true", help="Prompt for masked values and confirm before writing.")
    args = parser.parse_args(argv)
    if len(set(args.settings)) != len(args.settings):
        parser.error("Select each setting only once.")
    if TRIGGER in args.settings and REVIEW not in args.settings:
        parser.error("A trigger URL change requires SRE_TRIGGER_REVIEW_VERIFIED and separate portal confirmation.")
    if not args.apply:
        print("Offline preview only. Candidate settings:", ", ".join(args.settings or sorted(AGENT_SETTINGS)))
        return
    try:
        configure(args.tenant_id, args.workspace_id, args.item_id, args.settings, setup_mode=args.setup_missing)
    except (EOFError, KeyboardInterrupt):
        parser.exit(1, "\nSetup interrupted. Check the active item before retrying.\n")
    except Pending as exc:
        parser.exit(3, f"Agent setup pending: {exc}\n")
    except Error as exc:
        parser.exit(1, f"Agent setup stopped: {exc}\n")


if __name__ == "__main__":
    main()
