#!/usr/bin/env python3
"""Apply selected RTI AIOps agent settings from a secure terminal, never from command-line values."""

import argparse
import getpass
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
import warnings

from azure_deployment import Error, bootstrap, load_script


rayfin = load_script("setup-sre-ledger")
setup = load_script("setup-sre-agent")
required, optional = setup.declared_secrets()
SETTINGS = [name for name in required + optional if name not in rayfin.MIRROR_LISTS]
TRIGGER = "SRE_TRIGGER_URL"
REVIEW = "SRE_TRIGGER_REVIEW_VERIFIED"


def masked(name):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            value = getpass.getpass(f"{name} (hidden): ")
        except (getpass.GetPassWarning, OSError) as exc:
            raise Error("Secure input unavailable. Run from an interactive terminal.") from exc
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


def configure(tenant_id, workspace_id, item_id, settings):
    def check_target():
        name, active_id = rayfin.active_deployment(workspace_id, tenant_id)
        if active_id != item_id:
            raise Error("The active Rayfin item does not match the app that generated this command.")
        return name

    if not sys.stdin.isatty():
        raise Error("Use an interactive terminal. Piped input is not accepted.")
    name = check_target()
    existing = rayfin.secret_names()
    print(f"Target: {name} ({item_id}) in workspace {workspace_id}, tenant {tenant_id}.")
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
        try:
            url = urlsplit(values[TRIGGER])
        except ValueError as exc:
            raise Error("Invalid SRE_TRIGGER_URL. No changes made.") from exc
        print("In the SRE Agent portal, check Automation > HTTP triggers. Confirm that the exact agent host "
              "and trigger you entered are enabled and in Review mode.")
        if input("Type REVIEW only after verifying this in the portal: ") != "REVIEW":
            raise Error("Review not confirmed. No changes made.")
        values[REVIEW] = f"review-verified:{url.hostname}:{url.path.rsplit('/', 1)[-1]}"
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
    parser.add_argument("--settings", required=True, nargs="+", choices=SETTINGS, metavar="NAME")
    parser.add_argument("--apply", action="store_true", help="Prompt for masked values and confirm before writing.")
    args = parser.parse_args(argv)
    if len(set(args.settings)) != len(args.settings):
        parser.error("Select each setting only once.")
    if TRIGGER in args.settings and REVIEW not in args.settings:
        parser.error("A trigger URL change requires SRE_TRIGGER_REVIEW_VERIFIED and separate portal confirmation.")
    if not args.apply:
        print("Offline preview only. Masked setup would request:", ", ".join(args.settings))
        return
    try:
        configure(args.tenant_id, args.workspace_id, args.item_id, args.settings)
    except (EOFError, KeyboardInterrupt):
        parser.exit(1, "\nSetup interrupted. Check the active item before retrying.\n")
    except Error as exc:
        parser.exit(1, f"Agent setup stopped: {exc}\n")


if __name__ == "__main__":
    main()
