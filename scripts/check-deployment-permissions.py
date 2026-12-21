#!/usr/bin/env python3
"""Read-only checks for the stages selected by setup.sh."""

import argparse
from fnmatch import fnmatchcase
import os
import sys
import uuid

from azure_deployment import ArmReader, Error, account, bootstrap, fabric_client, load_script, reader_id, resource_name


identity = load_script("setup-azmon-deployment-identity")
ASSIGN = "Microsoft.Authorization/roleAssignments/write"
DEPLOY = {"Microsoft.Resources/deployments/read", "Microsoft.Resources/deployments/write"}


def enabled(name):
    return os.environ[name] == "true"


def allowed(permissions, action):
    def matches(patterns):
        return any(fnmatchcase(action.lower(), pattern.lower()) for pattern in patterns)

    # NotActions subtracts from this grant, not from other role assignments.
    return any(matches(entry["actions"]) and not matches(entry.get("notActions", []))
               for entry in permissions)


class Checks:
    def __init__(self):
        self.blockers = 0
        self.unverified = 0

    def block(self, message):
        self.blockers += 1
        print("BLOCKED: " + message, file=sys.stderr)

    def unknown(self, message):
        self.unverified += 1
        print("UNVERIFIED: " + message)

    def actions(self, arm, scope, actions, *, existing_group=False):
        if not actions:
            return
        label = ("FABRIC_SP_PROFILE: " if arm.profile else "") + scope
        try:
            permissions = arm.list(scope + "/providers/Microsoft.Authorization/permissions", "2022-04-01")
        except Error as exc:
            self.unknown(f"{label}: {exc} Required: {', '.join(sorted(actions))}.")
            return
        if any(not isinstance(p.get("actions"), list) or not isinstance(p.get("notActions", []), list)
               or not all(isinstance(a, str) and a for a in p["actions"] + p.get("notActions", []))
               for p in permissions):
            self.unknown(f"Invalid Azure permissions response for {label}.")
            return
        unconditional = [p for p in permissions if not p.get("condition")]
        missing = {action for action in actions if not allowed(permissions, action)}
        conditional = {a for a in actions - missing if not allowed(unconditional, a)}
        if conditional:
            self.unknown(f"Conditional grant at {label}: {', '.join(sorted(conditional))}.")
        if existing_group and missing - DEPLOY:
            # A role can be scoped to an existing child rather than its resource group.
            try:
                types = {item["type"].lower() for item in arm.list(scope + "/resources", "2021-04-01")}
                narrower = {a for a in missing - DEPLOY if
                            (a == ASSIGN and not enabled("ENABLE_SRE_AGENT") and
                             types.intersection({"microsoft.dashboard/grafana", "microsoft.eventhub/namespaces",
                                                 "microsoft.containerservice/managedclusters"}))
                            or any(a.lower().startswith(t + "/") for t in types)}
            except Error as exc:
                self.unknown(str(exc))
                narrower = missing - DEPLOY
            if narrower:
                self.unknown(f"Not granted at {label}; check resource-scoped grants: {', '.join(sorted(narrower))}.")
                missing = missing - narrower
        if missing:
            self.block(f"Missing at {label}: {', '.join(sorted(missing))}.")
        elif not conditional and all(allowed(unconditional, a) for a in actions):
            print(f"PASS: Azure actions at {label}.")


def group_actions(checks):
    monitoring = DEPLOY | {
        "Microsoft.ManagedIdentity/userAssignedIdentities/write",
        "Microsoft.ManagedIdentity/userAssignedIdentities/assign/action",
        "Microsoft.OperationalInsights/workspaces/write",
        "Microsoft.App/managedEnvironments/write", "Microsoft.App/containerApps/write",
        "Microsoft.Insights/diagnosticSettings/write",
    }
    demo = DEPLOY | {"Microsoft.App/jobs/write"}
    if enabled("RUN_DEMO"):
        demo.add("Microsoft.App/jobs/start/action")
    if enabled("DEPLOY_GRAFANA"):
        monitoring.update({"Microsoft.Dashboard/grafana/write", ASSIGN})
        checks.unknown("Grafana Admin data-plane access for the dashboard importer.")
    if enabled("ENABLE_AKS"):
        if enabled("PROVISION_AKS"):
            demo.update({"Microsoft.Resources/deployments/whatIf/action",
                         "Microsoft.ContainerService/managedClusters/write", ASSIGN})
            monitoring.add("Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials/write")
        checks.unknown("AKS credentials, Kubernetes authorization and API server connectivity.")
    if enabled("ENABLE_EVENT_HUBS") or enabled("ENABLE_RUM"):
        monitoring.update({"Microsoft.EventHub/namespaces/write", "Microsoft.EventHub/namespaces/eventhubs/write",
                           "Microsoft.EventHub/namespaces/eventhubs/consumerGroups/write", ASSIGN})
    if enabled("ENABLE_RUM"):
        monitoring.update({"Microsoft.Insights/components/write", "Microsoft.EventHub/namespaces/authorizationRules/write",
                           "Microsoft.EventHub/namespaces/eventhubs/authorizationRules/write"})
    if enabled("ENABLE_SRE_AGENT"):
        monitoring.update({"Microsoft.App/agents/write", ASSIGN})
    return {"RESOURCE_GROUP": monitoring, "DEMO_RESOURCE_GROUP": demo}


def check_azure(checks, arm, providers):
    subscription = set()
    for provider in providers:
        state = arm.get(arm.root + "/providers/" + provider, "2021-04-01")["registrationState"]
        if state != "Registered":
            subscription.add(provider + "/register/action")
    if not subscription:
        print("PASS: Required Azure providers are registered.")
    for key, actions in group_actions(checks).items():
        group = arm.group(os.environ[key])
        if arm.get(group, "2022-09-01", optional=True) is None:
            subscription.add("Microsoft.Resources/subscriptions/resourceGroups/write")
            subscription.update(actions)
            checks.unknown(f"{group} does not exist; checking inherited subscription actions only. "
                           "An administrator can pre-create the group and grant narrower access.")
        else:
            checks.actions(arm, group, actions, existing_group=True)
    checks.actions(arm, arm.root, subscription)


def check_workspace(checks, client, principal):
    env = os.environ
    args = argparse.Namespace(
        workspace_id=env.get("WORKSPACE_ID"), workspace_name=env["WORKSPACE_NAME"],
        capacity_id=env["FABRIC_CAPACITY_ID"],
        workspace_identity_principal_id=env["FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID"]
        if enabled("ENABLE_EVENT_HUBS") else None,
    )
    workspace_id = bootstrap.find_workspace_id(client, args)
    if not workspace_id:
        capacities = [c for c in client.list_all("/capacities") if c["id"].lower() == args.capacity_id.lower()]
        if len(capacities) != 1 or capacities[0].get("state") != "Active":
            raise Error("New workspace requires Contributor or Admin on the selected active Fabric capacity.")
        print("PASS: Selected Fabric capacity is active and accessible for workspace assignment.")
        checks.unknown("No matching accessible workspace. Check tenant permission to create workspaces; "
                       "workspace roles and Database Admin can only be checked after creation.")
        return

    bootstrap.verify_workspace(client, workspace_id, args)
    base = "/workspaces/" + workspace_id
    try:
        changes, _, _ = bootstrap.workspace_role_plan(
            client, workspace_id, principal, env["FABRIC_ADMIN_PRINCIPAL_ID"].lower(), env["FABRIC_ADMIN_PRINCIPAL_TYPE"])
    except Error as exc:
        raise Error(f"Workspace role listing requires Member or Admin, not Contributor alone. {exc}") from exc
    if any(method == "PATCH" or body["role"] == "Admin" for method, _, body in changes):
        if not any(w["id"].lower() == workspace_id.lower() for w in client.list_all("/workspaces?roles=Admin")):
            raise Error("Fabric workspace Admin is required to add an Admin or upgrade an existing role.")
    print(f"PASS: Fabric workspace matches and caller can list roles; {len(changes)} grant change(s) planned.")

    database = env["KUSTO_DATABASE"]
    item = bootstrap.unique_named(client.list_all(base + "/kqlDatabases"), database, case_sensitive=False)
    if not item:
        checks.unknown(f"Database Admin on {database} cannot be checked before database creation.")
        return
    house = bootstrap.unique_named(client.list_all(base + "/eventhouses"), env["EVENTHOUSE_NAME"])
    _, _, detail = client.request("GET", base + "/kqlDatabases/" + item["id"])
    properties = detail["properties"]
    if not house or properties["parentEventhouseItemId"] != house["id"]:
        raise Error("The selected KQL database does not belong to the target Eventhouse.")
    uri = properties["queryServiceUri"]
    if not bootstrap.has_database_admin(client, uri, database):
        raise Error(f"Database Admin on {database} is required to grant collector and app access.")
    print(f"PASS: Deployment identity has Database Admin on {database}.")
    if enabled("ENABLE_AZMON_CATALOG"):
        if any(body["role"] == "Contributor" for _, _, body in changes):
            checks.unknown("Check the catalog SP's Database Admin after workspace Contributor is granted.")
        elif not bootstrap.has_database_admin(fabric_client(env["FABRIC_SP_PROFILE"]), uri, database):
            raise Error(f"FABRIC_SP_PROFILE requires Database Admin on {database} for query acceleration.")
        else:
            print(f"PASS: Catalog service principal has Database Admin on {database}.")


def check_monitor(checks, arm, principal):
    env = os.environ
    setup = enabled("ENABLE_AZMON_IDENTITY")
    connection = enabled("ENABLE_AZMON_CONNECTION")
    if not (setup or connection or enabled("ENABLE_AZMON_CATALOG")):
        return
    group = arm.group(env["LOG_ANALYTICS_RESOURCE_GROUP"])
    source = group + "/providers/Microsoft.OperationalInsights/workspaces/" + resource_name(env["LOG_ANALYTICS_WORKSPACE"])
    profile = env.get("FABRIC_SP_PROFILE")
    if connection or enabled("ENABLE_AZMON_CATALOG"):
        sp = account(profile)
        if (sp.get("type") != "servicePrincipal"
                or sp.get("name", "").lower() != env["AZURE_DEPLOYMENT_APP_ID"].lower()):
            raise Error("FABRIC_SP_PROFILE must be signed in as AZURE_DEPLOYMENT_APP_ID.")
        print("PASS: Fabric service-principal profile and tenant match.")
    if setup:
        app = arm.cli("ad", "app", "show", "--id", env["AZURE_DEPLOYMENT_APP_ID"])
        if app["signInAudience"] != "AzureADMyOrg":
            raise Error("Azure Monitor identity setup requires a single-tenant app registration.")
        role = identity.find_role(arm.cli, group, identity.role_definition(group))
        if not role:
            checks.actions(arm, group, {"Microsoft.Authorization/roleDefinitions/write"})
        if not role or not bootstrap.has_assignment(arm.cli, principal, source, role):
            checks.actions(arm, source, {ASSIGN})
            checks.unknown("Log Analytics SP access will change during Azure Monitor identity setup.")
    source_id = env.get("LOG_ANALYTICS_WORKSPACE_ID")
    if setup or connection:
        source_access = arm if setup else ArmReader(profile)
        source_info = source_access.get(source, "2023-09-01")
        customer = source_info["properties"]["customerId"]
        if connection and source_id and source_id.lower() != customer.lower():
            raise Error("LOG_ANALYTICS_WORKSPACE_ID does not match the selected source.")
        source_id = customer
        if connection and not setup and not env.get("AZMON_CONNECTION_ID"):
            checks.actions(source_access, source, identity.ACTIONS)
    if not connection and not enabled("ENABLE_AZMON_CATALOG"):
        return
    user = reader_id() if connection else None
    connection_id = env.get("AZMON_CONNECTION_ID")
    if not connection_id:
        checks.unknown("Tenant permission to create Fabric connections and private Key Vault secret read access. "
                       "No secret value is retrieved by this check.")
        return
    path = "/connections/" + str(uuid.UUID(connection_id))
    client = fabric_client(profile)
    _, _, item = client.request("GET", path)
    details = item["connectionDetails"]
    roles = {"Owner", "UserWithReshare"} if connection else {"Owner", "UserWithReshare", "User"}
    if (item.get("myRole") not in roles or details["type"] != "AzureMonitorMirroredCatalog"
            or details["path"].split(";", 1)[0].lower() != source_id.lower()
            or item["credentialDetails"]["credentialType"] != "ServicePrincipal"):
        raise Error("Azure Monitor connection source, credentials or service-principal role do not match.")
    if connection and item["myRole"] != "Owner":
        if not any(a["principal"]["id"].lower() == user and a["role"] == "Owner"
                   for a in client.list_all(path + "/roleAssignments")):
            raise Error("The service principal needs connection Owner to grant the reader user Owner.")
    print("PASS: Existing Azure Monitor connection and required access match.")


def main(providers):
    checks = Checks()
    try:
        arm = ArmReader()
        caller = account()
        print(f"PASS: Azure CLI {caller['type']} in the configured tenant and subscription.")
        if enabled("ENABLE_OPS_AGENT") and caller["type"] != "user":
            checks.block("ENABLE_OPS_AGENT requires a signed-in user. Disable it for service-principal deployment.")
        if enabled("ENABLE_APPS"):
            checks.unknown("Rayfin requires its own user login. Graph permission to configure the SPA is not tested.")
        checks.unknown("Tenant-level Fabric policies, Azure Policy, deny assignments and actual writes are not tested.")
        check_azure(checks, arm, providers)
        principal = bootstrap.deployment_principal(arm.cli, os.environ["AZURE_DEPLOYMENT_APP_ID"].lower(),
                                                   os.environ["FABRIC_ADMIN_PRINCIPAL_ID"].lower())
        print("PASS: Deployment service principal resolved in Entra.")
        check_monitor(checks, arm, principal)
        check_workspace(checks, fabric_client(), principal)
    except (Error, identity.bootstrap.FabricError, OSError, KeyError, TypeError, ValueError) as exc:
        checks.block(f"Cannot complete a required read: {exc}")
    print(f"Permission check: {checks.blockers} blocker(s), {checks.unverified} unverified. No resources changed.")
    return int(bool(checks.blockers))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
