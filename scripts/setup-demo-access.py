#!/usr/bin/env python3
"""Ensure the deployment service principal can manage the demo resource group."""

import argparse
import os
import time

from azure_deployment import ArmReader, Error, account, bootstrap

CONTRIBUTOR = "b24988ac-6180-42a0-ab88-20f7382dd24c"
OWNER = "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"


def has_access(arm, principal, scope):
    assignments = bootstrap.role_assignments(arm.cli, principal, scope, "--include-inherited",
                                              "--fill-role-definition-name", "false")
    conditional = False
    for item in assignments:
        parent = item["scope"].lower()
        if (parent not in (scope.lower(), arm.root, "/")
                and not parent.startswith("/providers/microsoft.management/managementgroups/")):
            continue
        if item["roleDefinitionId"].rsplit("/", 1)[-1].lower() in (CONTRIBUTOR, OWNER):
            if not item.get("condition"):
                return True
            conditional = True
    if conditional:
        raise Error(f"Review conditional Contributor or Owner access at {scope} before granting demo access.")
    return False


def ensure_access(arm):
    group = arm.group(os.environ["DEMO_RESOURCE_GROUP"])
    if group.lower() == arm.group(os.environ["RESOURCE_GROUP"]).lower():
        raise Error("Monitoring and demo resource groups must be different.")
    if arm.get(group, "2022-09-01")["id"].lower() != group.lower():
        raise Error(f"Azure did not return the expected demo resource group {group}.")
    principal = arm.deployment_principal()
    if has_access(arm, principal, group):
        print(f"Retaining existing deployment service principal access on {group}.")
        return

    print(f"Granting Azure Contributor on {group} to the deployment service principal.", flush=True)
    arm.cli("role", "assignment", "create", "--assignee-object-id", principal,
            "--assignee-principal-type", "ServicePrincipal", "--role", CONTRIBUTOR, "--scope", group)
    for delay in (0, 2, 4, 8):
        if delay:
            time.sleep(delay)
        if bootstrap.has_assignment(arm.cli, principal, group, CONTRIBUTOR):
            print(f"Verified Azure Contributor on {group}.")
            return
    raise Error(f"Azure Contributor on {group} not confirmed. Check RBAC propagation and retry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.parse_args()
    try:
        account()
        ensure_access(ArmReader())
    except (Error, KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(1, f"Demo resource group access setup stopped: {exc}\n")


if __name__ == "__main__":
    main()
