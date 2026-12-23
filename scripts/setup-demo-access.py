#!/usr/bin/env python3
"""Verify and grant the selected demo resource group or AKS cluster access."""

import argparse
import os
import time
import uuid

from azure_deployment import ArmReader, Error, account, bootstrap, required_env, resource_name

ASSIGN = "Microsoft.Authorization/roleAssignments/write"
CONTRIBUTOR = "b24988ac-6180-42a0-ab88-20f7382dd24c"
OWNER = "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
AKS_ROLES = {
    "b1ff04bb-8a4e-4dc4-8eb5-8693973ce19b": "Azure Kubernetes Service RBAC Cluster Admin",
    "4abbcc35-e782-43d8-92c5-2d3f1bd2253f": "Azure Kubernetes Service Cluster User Role",
}


def demo_group(arm):
    group = arm.group(os.environ["DEMO_RESOURCE_GROUP"])
    if group.lower() == arm.group(os.environ["RESOURCE_GROUP"]).lower():
        raise Error("Monitoring and demo resource groups must be different.")
    return group


def grant_and_verify(arm, principal, kind, scope, role, label, *, managed_by_bicep=False):
    if not managed_by_bicep:
        print(f"Granting {label} on {scope} to {kind} {principal}.", flush=True)
        try:
            arm.cli("role", "assignment", "create", "--assignee-object-id", principal,
                    "--assignee-principal-type", kind, "--role", role, "--scope", scope)
        except Error as exc:
            raise Error(f"Cannot grant {label}. The setup login needs {ASSIGN} at {scope}. {exc}") from exc
    for delay in (0, 2, 4, 8):
        if delay:
            time.sleep(delay)
        if bootstrap.has_assignment(arm.cli, principal, scope, role):
            print(f"Verified {label} on {scope} for {principal}.")
            return
    raise Error(f"{label} on {scope} for {principal} not confirmed. Check RBAC propagation and retry.")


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
    group = demo_group(arm)
    if arm.get(group, "2022-09-01")["id"].lower() != group.lower():
        raise Error(f"Azure did not return the expected demo resource group {group}.")
    principal = arm.deployment_principal()
    if has_access(arm, principal, group):
        print(f"Retaining existing deployment service principal access on {group}.")
        return

    grant_and_verify(arm, principal, "ServicePrincipal", group, CONTRIBUTOR, "Azure Contributor")


def aks_principals(arm, caller, deployment_id):
    if caller["type"] == "user":
        value = arm.cli("ad", "signed-in-user", "show", "--query", "id")
        kind = "User"
    elif caller["type"] == "servicePrincipal":
        value = caller.get("name")
        kind = "ServicePrincipal"
    else:
        raise Error("AKS setup requires an Azure CLI user or service principal login.")
    try:
        identifier = str(uuid.UUID(str(value)))
    except ValueError as exc:
        raise Error("Cannot identify the Azure CLI login for AKS access.") from exc
    if kind == "ServicePrincipal":
        if identifier == os.environ["AZURE_DEPLOYMENT_APP_ID"].lower():
            identifier = deployment_id
        else:
            identifier = bootstrap.find_service_principal_id(arm.cli, identifier)
            if not identifier:
                raise Error("Cannot resolve the Azure CLI service principal in the selected tenant.")
    elif identifier == deployment_id:
        raise Error("The Azure CLI user and deployment service principal have conflicting object IDs.")
    return {identifier: kind, deployment_id: "ServicePrincipal"}


def aks_access_plan(arm, caller, deployment_id, *, lookup=True):
    name = resource_name(required_env("AKS_CLUSTER"))
    scope = demo_group(arm) + "/providers/Microsoft.ContainerService/managedClusters/" + name
    cluster = arm.get(scope, "2026-07-01", optional=True) if lookup else None
    provision = os.environ["PROVISION_AKS"] == "true"
    if cluster is None:
        if not provision:
            raise Error(f"Cannot reuse missing AKS cluster {scope}. Check AKS_CLUSTER and DEMO_RESOURCE_GROUP.")
    else:
        if str(cluster.get("id", "")).lower() != scope.lower():
            raise Error(f"Azure did not return the selected AKS cluster {scope}.")
        aad = cluster["properties"].get("aadProfile") or {}
        if (aad.get("enableAzureRBAC") is not True or
                str(aad.get("tenantID", "")).lower() != os.environ["AZURE_TENANT_ID"].lower()):
            raise Error(f"AKS cluster {scope} must use Azure RBAC for Kubernetes in the selected tenant.")

    admin = os.environ.get("AKS_ADMIN_PRINCIPAL_ID", "").lower() if provision else None
    missing = []
    for principal, kind in aks_principals(arm, caller, deployment_id).items():
        if principal == admin and kind != os.environ.get("AKS_ADMIN_PRINCIPAL_TYPE", "User"):
            raise Error("AKS_ADMIN_PRINCIPAL_TYPE does not match the setup principal's Entra object type.")
        roles = set()
        if cluster is not None:
            for item in bootstrap.role_assignments(arm.cli, principal, scope, "--fill-role-definition-name", "false"):
                role = item["roleDefinitionId"].rsplit("/", 1)[-1].lower()
                if item["scope"].lower() == scope.lower() and role in AKS_ROLES:
                    if item.get("condition"):
                        raise Error(f"Review conditional {AKS_ROLES[role]} access at {scope} before granting access.")
                    roles.add(role)
        missing.extend((principal, kind, role, principal == admin) for role in AKS_ROLES if role not in roles)
    return scope, cluster is not None, missing


def ensure_aks_access(arm, caller):
    scope, exists, missing = aks_access_plan(arm, caller, arm.deployment_principal())
    if not exists:
        raise Error(f"Cannot grant access before AKS cluster {scope} exists.")
    for principal, kind, role, managed in missing:
        # A just-deployed administrator assignment may not be visible yet. Never create a second one.
        grant_and_verify(arm, principal, kind, scope, role, AKS_ROLES[role], managed_by_bicep=managed)
    print(f"Verified AKS Cluster Admin and Cluster User for the setup login and deployment app on {scope}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--aks", action="store_true", help="Grant only the selected AKS cluster roles.")
    args = parser.parse_args()
    try:
        caller = account()
        if args.aks:
            ensure_aks_access(ArmReader(), caller)
        else:
            ensure_access(ArmReader())
    except (Error, KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(1, f"Demo access setup stopped: {exc}\n")


if __name__ == "__main__":
    main()
