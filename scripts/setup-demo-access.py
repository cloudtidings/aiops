#!/usr/bin/env python3
"""Prepare the selected demo AKS cluster and verify or grant demo access."""

import argparse
import os
import shlex
import time
import uuid

from azure_deployment import ArmReader, Error, account, bootstrap, grant_and_verify, required_env, resource_name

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

    grant_and_verify(arm.cli, principal, "ServicePrincipal", group, CONTRIBUTOR, "Azure Contributor")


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


def aks_state(arm, scope, *, waiting=False):
    cluster = arm.get(scope, "2026-07-01", optional=not waiting)
    if cluster is None and not waiting:
        return None
    if not isinstance(cluster, dict) or str(cluster.get("id", "")).lower() != scope.lower():
        raise Error(f"Azure did not return the selected AKS cluster {scope}.")
    properties = cluster.get("properties")
    if not isinstance(properties, dict):
        raise Error(f"Cannot verify AKS cluster properties for {scope}.")
    aad = properties.get("aadProfile")
    if (not isinstance(aad, dict) or aad.get("enableAzureRBAC") is not True or
            str(aad.get("tenantID", "")).lower() != os.environ["AZURE_TENANT_ID"].lower()):
        raise Error(f"AKS cluster {scope} must use Azure RBAC for Kubernetes in the selected tenant.")

    power = properties.get("powerState")
    code = power.get("code") if isinstance(power, dict) else None
    provisioning = properties.get("provisioningState")
    if waiting and provisioning == "Starting":
        return "Starting"
    if code not in ("Running", "Stopped") or provisioning != "Succeeded":
        raise Error(f"AKS cluster {scope} is not ready (powerState.code={code}, provisioningState={provisioning}). "
                    "Check the cluster and wait for any operation to finish before retrying.")
    return code


def aks_start_args():
    return ("aks", "start", "--resource-group", os.environ["DEMO_RESOURCE_GROUP"], "--name", os.environ["AKS_CLUSTER"])


def aks_target(arm, *, lookup=True):
    name = resource_name(required_env("AKS_CLUSTER"))
    scope = demo_group(arm) + "/providers/Microsoft.ContainerService/managedClusters/" + name
    state = aks_state(arm, scope) if lookup else None
    if state is None and os.environ["PROVISION_AKS"] != "true":
        raise Error(f"Cannot reuse missing AKS cluster {scope}. Check AKS_CLUSTER and DEMO_RESOURCE_GROUP.")
    if state == "Stopped" and os.environ.get("START_AKS_IF_STOPPED") != "true":
        command = shlex.join(("az", *aks_start_args(), "--subscription", arm.subscription))
        raise Error(f"AKS cluster {scope} is Stopped. Starting it resumes compute charges. "
                    f"If approved, set START_AKS_IF_STOPPED=true for setup or start it manually before retrying:\n  {command}")
    return scope, state


def prepare_aks(arm):
    if os.environ.get("ENABLE_AKS") != "true":
        raise Error("AKS preparation requires ENABLE_AKS=true.")
    scope, state = aks_target(arm)
    if state != "Stopped":
        return
    print(f"Starting AKS cluster {scope}; compute charges resume. Waiting for Running...", flush=True)
    arm.cli(*aks_start_args(), "--no-wait")
    for attempt in range(1, 61):
        time.sleep(15)
        state = aks_state(arm, scope, waiting=True)
        if state == "Running":
            print(f"Verified AKS cluster {scope} is Running.")
            return
        if attempt % 4 == 0:
            print(f"Waiting for AKS cluster {scope} to start (state: {state})...", flush=True)
    raise Error(f"Timed out waiting for AKS cluster {scope} to start. "
                "The start may still complete and incur charges. Check its state before retrying.")


def aks_access_plan(arm, caller, deployment_id, *, lookup=True):
    scope, state = aks_target(arm, lookup=lookup)
    provision = os.environ["PROVISION_AKS"] == "true"
    admin = os.environ.get("AKS_ADMIN_PRINCIPAL_ID", "").lower() if provision else None
    missing = []
    for principal, kind in aks_principals(arm, caller, deployment_id).items():
        if principal == admin and kind != os.environ.get("AKS_ADMIN_PRINCIPAL_TYPE", "User"):
            raise Error("AKS_ADMIN_PRINCIPAL_TYPE does not match the setup principal's Entra object type.")
        roles = set()
        if state is not None:
            for item in bootstrap.role_assignments(arm.cli, principal, scope, "--fill-role-definition-name", "false"):
                role = item["roleDefinitionId"].rsplit("/", 1)[-1].lower()
                if item["scope"].lower() == scope.lower() and role in AKS_ROLES:
                    if item.get("condition"):
                        raise Error(f"Review conditional {AKS_ROLES[role]} access at {scope} before granting access.")
                    roles.add(role)
        missing.extend((principal, kind, role, principal == admin) for role in AKS_ROLES if role not in roles)
    return scope, state, missing


def ensure_aks_access(arm, caller):
    scope, state, missing = aks_access_plan(arm, caller, arm.deployment_principal())
    if state != "Running":
        raise Error(f"Cannot grant access to AKS cluster {scope} until it is Running (state: {state or 'missing'}).")
    for principal, kind, role, managed in missing:
        # A just-deployed administrator assignment may not be visible yet. Never create a second one.
        grant_and_verify(arm.cli, principal, kind, scope, role, AKS_ROLES[role], managed_by_bicep=managed)
    print(f"Verified AKS Cluster Admin and Cluster User for the setup login and deployment app on {scope}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", required=True)
    stage = parser.add_mutually_exclusive_group()
    stage.add_argument("--prepare-aks", action="store_true", help="Check AKS power and start only with START_AKS_IF_STOPPED=true.")
    stage.add_argument("--aks", action="store_true", help="Grant only the selected AKS cluster roles.")
    args = parser.parse_args()
    try:
        caller = account()
        if args.prepare_aks:
            prepare_aks(ArmReader())
        elif args.aks:
            ensure_aks_access(ArmReader(), caller)
        else:
            ensure_access(ArmReader())
    except (Error, KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(1, f"Demo access setup stopped: {exc}\n")


if __name__ == "__main__":
    main()
