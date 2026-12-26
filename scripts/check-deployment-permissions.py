#!/usr/bin/env python3
"""Read-only checks for the stages selected by setup.sh."""

import argparse
import os
import sys

import azmon
from azure_deployment import ASSIGN, ArmReader, Error, account, bootstrap, fabric_client, load_script, reader_identity, resource_name


identity = load_script("setup-azmon-deployment-identity")
demo_access = load_script("setup-demo-access")
DEPLOY = {"Microsoft.Resources/deployments/read", "Microsoft.Resources/deployments/write"}
WORKSPACE_READ = "Microsoft.OperationalInsights/workspaces/read"
TABLES_READ = "Microsoft.OperationalInsights/workspaces/tables/read"


def enabled(name):
    return os.environ[name] == "true"


def progress(stage):
    # setup.sh captures stdout to extract the verified settings after preflight.
    print(f"Checking {stage}...", file=sys.stderr, flush=True)


class Checks:
    def __init__(self):
        self.blockers = []
        self.unverified = 0

    def block(self, message):
        self.blockers.append(message)

    def unknown(self, message):
        self.unverified += 1
        print("UNVERIFIED: " + message)

    def actions(self, arm, scope, actions, *, resource_scoped=()):
        if not actions:
            return
        label = ("FABRIC_SP_PROFILE: " if arm.profile else "") + scope
        try:
            statuses = arm.action_statuses(scope, actions)
        except Error as exc:
            self.unknown(f"{label}: {exc} Required: {', '.join(sorted(actions))}.")
            return
        missing = {a for a, status in statuses.items() if status == "not granted"}
        conditional = {a for a, status in statuses.items() if status == "conditional"}
        if conditional:
            self.unknown(f"Conditional grant at {label}: {', '.join(sorted(conditional))}.")
        candidates = missing.intersection(resource_scoped)
        if candidates:
            # A role can be scoped to an existing child rather than its resource group.
            try:
                types = {item["type"].lower() for item in arm.list(scope + "/resources", "2021-04-01")}
                narrower = {a for a in candidates if
                            (a == ASSIGN and not enabled("ENABLE_SRE_AGENT") and
                             types.intersection({"microsoft.dashboard/grafana", "microsoft.eventhub/namespaces"}))
                            or any(a.lower().startswith(t + "/") for t in types)}
            except Error as exc:
                self.unknown(str(exc))
                narrower = candidates
            if narrower:
                self.unknown(f"Not granted at {label}; check resource-scoped grants: {', '.join(sorted(narrower))}.")
                missing = missing - narrower
        if missing:
            self.block(f"Missing at {label}: {', '.join(sorted(missing))}.")
        elif all(status == "granted" for status in statuses.values()):
            print(f"PASS: Azure actions at {label}.")


def group_actions(checks):
    monitoring = DEPLOY | {
        "Microsoft.ManagedIdentity/userAssignedIdentities/write",
        "Microsoft.ManagedIdentity/userAssignedIdentities/assign/action",
        "Microsoft.App/managedEnvironments/write", "Microsoft.App/containerApps/write",
    }
    platform_dcr = os.environ.get("PLATFORM_DCR_NAME")
    if platform_dcr:
        monitoring.add("Microsoft.Insights/dataCollectionRuleAssociations/write")
    if not platform_dcr or enabled("ENABLE_RUM"):
        monitoring.add("Microsoft.Insights/diagnosticSettings/write")
    if not os.environ.get("LOG_ANALYTICS_WORKSPACE"):
        monitoring.add("Microsoft.OperationalInsights/workspaces/write")
        if platform_dcr:
            monitoring.add(WORKSPACE_READ)
    demo = DEPLOY | {"Microsoft.App/jobs/write"}
    if enabled("RUN_DEMO"):
        demo.add("Microsoft.App/jobs/start/action")
    if enabled("DEPLOY_GRAFANA"):
        monitoring.update({"Microsoft.Dashboard/grafana/write", ASSIGN})
        checks.unknown("Grafana Admin data-plane access for the dashboard importer.")
    if enabled("ENABLE_AKS") and enabled("PROVISION_AKS"):
        demo.update({"Microsoft.Resources/deployments/whatIf/action", "Microsoft.ContainerService/managedClusters/write"})
        monitoring.add("Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials/write")
        if enabled("ENABLE_AKS_CONTAINER_INSIGHTS"):
            demo.update({"Microsoft.Insights/dataCollectionRules/read",
                         "Microsoft.Insights/dataCollectionRules/write",
                         "Microsoft.Insights/dataCollectionRuleAssociations/write"})
            if not os.environ.get("LOG_ANALYTICS_WORKSPACE"):
                monitoring.add(WORKSPACE_READ)
    if enabled("ENABLE_EVENT_HUBS") or enabled("ENABLE_RUM"):
        monitoring.update({"Microsoft.EventHub/namespaces/write", "Microsoft.EventHub/namespaces/eventhubs/write",
                           "Microsoft.EventHub/namespaces/eventhubs/consumerGroups/write", ASSIGN})
    if enabled("ENABLE_RUM"):
        monitoring.update({"Microsoft.Insights/components/write", "Microsoft.EventHub/namespaces/authorizationRules/write",
                           "Microsoft.EventHub/namespaces/eventhubs/authorizationRules/write"})
    if enabled("ENABLE_SRE_AGENT"):
        monitoring.update({"Microsoft.App/agents/write", ASSIGN})
    return {"RESOURCE_GROUP": monitoring, "DEMO_RESOURCE_GROUP": demo}


def registration_actions(arm, providers):
    progress("Azure provider registrations")
    entries = arm.list(arm.root + "/providers", "2021-04-01")
    actions = set()
    for provider in providers:
        matches = [item for item in entries if isinstance(item.get("namespace"), str)
                   and item["namespace"].casefold() == provider.casefold()]
        if len(matches) != 1:
            raise Error(f"ARM returned {len(matches)} matches for {provider}. "
                        "Verify provider availability and access in the selected subscription.")
        state = matches[0].get("registrationState")
        if state == "Registered":
            continue
        if state not in ("NotRegistered", "Registering", "Unregistering"):
            raise Error(f"ARM returned no valid registration state for {provider}.")
        actions.add(provider + "/register/action")
    if not actions:
        print("PASS: Required Azure providers are registered.")
    return actions


def check_azure(checks, arm, providers, caller, principal):
    subscription = registration_actions(arm, providers)
    progress("Azure resource groups and permissions")
    groups = {}
    for key, actions in group_actions(checks).items():
        group = arm.group(os.environ[key])
        groups[key] = arm.get(group, "2022-09-01", optional=True) is not None
        if not groups[key]:
            subscription.add("Microsoft.Resources/subscriptions/resourceGroups/write")
            print(f"PLAN: Create resource group {group} on apply. Checking inherited subscription actions.")
        resource_scoped = actions - DEPLOY
        if key == "DEMO_RESOURCE_GROUP":
            if demo_access.has_access(arm, principal, group if groups[key] else arm.root):
                print(f"PASS: Deployment service principal already has Azure Contributor or Owner on {group}.")
            else:
                print(f"PLAN: Grant Azure Contributor on {group} to the deployment service principal.")
                # Only that SP can rely on the planned grant for job and AKS writes.
                if (caller["type"] == "servicePrincipal"
                        and caller.get("name", "").lower() == os.environ["AZURE_DEPLOYMENT_APP_ID"].lower()):
                    actions = {ASSIGN}
                else:
                    actions.add(ASSIGN)
                resource_scoped.discard(ASSIGN)
            if enabled("ENABLE_AKS"):
                scope, state, missing = demo_access.aks_access_plan(
                    arm, caller, principal, lookup=groups[key] and "Microsoft.ContainerService/register/action" not in subscription)
                for oid, kind, role, managed in missing:
                    source = "Bicep" if managed else "Setup"
                    print(f"PLAN: {source} grants {demo_access.AKS_ROLES[role]} to {kind} {oid} on {scope}.")
                if not missing:
                    print(f"PASS: Setup login and deployment app already have both AKS roles on {scope}.")
                if state is None:
                    # The grant will be cluster-scoped, but must be authorized by inheritance until the cluster exists.
                    actions.add(ASSIGN)
                    resource_scoped.discard(ASSIGN)
                else:
                    cluster_actions = {ASSIGN} if missing or enabled("PROVISION_AKS") else set()
                    if state == "Stopped":
                        print(f"PLAN: Start stopped AKS cluster {scope} on apply. This resumes compute charges.")
                        cluster_actions.add("Microsoft.ContainerService/managedClusters/start/action")
                    checks.actions(arm, scope, cluster_actions)
                checks.unknown("AKS credential download, Kubernetes authorization and API server connectivity on apply.")
        if not groups[key]:
            subscription.update(actions)
        else:
            checks.actions(arm, group, actions, resource_scoped=resource_scoped)
    checks.actions(arm, arm.root, subscription)
    if enabled("ENABLE_SRE_AGENT") and caller.get("type") == "user":
        sre = load_script("provision-sre-agent")
        name = os.environ.get("SRE_AGENT_NAME", "")
        if not sre.AGENT_NAME.fullmatch(name):
            checks.unknown("SRE Agent portal: check SRE_AGENT_NAME before retrying.")
        elif not groups["RESOURCE_GROUP"] or "Microsoft.App/register/action" in subscription:
            checks.unknown("SRE Agent portal: check user permissions after provisioning.")
        else:
            scope = arm.group(os.environ["RESOURCE_GROUP"]) + sre.AGENT_PATH + name
            sre.report_portal_access(arm, scope, checks.unknown)
    return groups["RESOURCE_GROUP"], "Microsoft.KeyVault/register/action" not in subscription


def check_vault(checks, arm, group_exists, vault_registered, reader):
    vault = load_script("setup-key-vault")
    plan = vault.VaultPlan(arm, group_exists=group_exists, vault_registered=vault_registered, reader=reader)
    for scope, actions in plan.required_actions().items():
        if not group_exists and scope == plan.group:
            scope = arm.root
        checks.actions(arm, scope, actions)
    print("PASS: Selected VNet and subnet checked. No Key Vault secret value retrieved.")
    if not plan.ready:
        checks.unknown("Private endpoint approval, available IP addresses, vault name availability and DNS propagation.")
    if not plan.secret_exists:
        checks.unknown("Missing private vault secret will require secure input on apply.")


def check_workspace(checks, client, principal, mode):
    env = os.environ
    broker = enabled("ENABLE_EVENT_HUBS")
    args = argparse.Namespace(
        workspace_id=env.get("WORKSPACE_ID"), workspace_name=env["WORKSPACE_NAME"],
        capacity_id=env["FABRIC_CAPACITY_ID"],
        workspace_identity_principal_id=env.get("FABRIC_WORKSPACE_IDENTITY_PRINCIPAL_ID") if broker else None,
    )
    workspace_id = bootstrap.find_workspace_id(client, args)
    workspace_principal = None
    if workspace_id:
        workspace = bootstrap.verify_workspace(client, workspace_id, args)
        if broker or mode == azmon.WORKSPACE:
            workspace_principal = bootstrap.workspace_principal(workspace, workspace_id)
    provision = mode == azmon.WORKSPACE and not workspace_principal and enabled("ENABLE_AZMON_IDENTITY")
    if broker:
        if workspace_principal:
            print(f"PASS: Event Hubs receiver is the Fabric workspace identity ({workspace_principal}).")
        elif provision:
            print("PLAN: Event Hubs will use the workspace identity provisioned by Azure Monitor setup.")
        else:
            raise Error("Event Hubs needs a Fabric workspace identity. Use AZMON_AUTH_MODE=WorkspaceIdentity with "
                        "ENABLE_AZMON_IDENTITY=true to provision it, or set ENABLE_EVENT_HUBS=false.")
    if not workspace_id:
        capacities = [c for c in client.list_all("/capacities") if c["id"].lower() == args.capacity_id.lower()]
        if len(capacities) != 1 or capacities[0].get("state") != "Active":
            raise Error("New workspace requires Contributor or Admin on the selected active Fabric capacity.")
        print("PASS: Selected Fabric capacity is active and accessible for workspace assignment.")
        checks.unknown("No matching accessible workspace. Check tenant permission to create workspaces; "
                       "workspace roles and Database Admin can only be checked after creation.")
        return

    base = "/workspaces/" + workspace_id
    changes, _, _ = bootstrap.workspace_role_plan(
        client, workspace_id, principal, env["FABRIC_ADMIN_PRINCIPAL_ID"].lower(), env["FABRIC_ADMIN_PRINCIPAL_TYPE"])
    if provision or any(method == "PATCH" or body["role"] == "Admin" for method, _, body in changes):
        if not any(w["id"].lower() == workspace_id.lower() for w in client.list_all("/workspaces?roles=Admin")):
            raise Error("Fabric workspace Admin is required to provision an identity, add an Admin or upgrade a role.")
    print(f"PASS: Fabric workspace matches and caller can list roles; {len(changes)} grant change(s) planned.")

    database = env["KUSTO_DATABASE"]
    item = bootstrap.unique_named(client.list_all(base + "/kqlDatabases"), database, case_sensitive=False)
    if not item:
        checks.unknown(f"Database Admin on {database} cannot be checked before database creation.")
        return workspace_principal
    house = bootstrap.unique_named(client.list_all(base + "/eventhouses"), env["EVENTHOUSE_NAME"])
    _, _, detail = client.request("GET", base + "/kqlDatabases/" + item["id"])
    properties = detail["properties"]
    if not house or properties["parentEventhouseItemId"] != house["id"]:
        raise Error("The selected KQL database does not belong to the target Eventhouse.")
    uri = properties["queryServiceUri"]
    if not bootstrap.has_database_admin(client, uri, database):
        raise Error(f"Database Admin on {database} is required to grant collector and app access.")
    print(f"PASS: Deployment identity has Database Admin on {database}.")
    if enabled("ENABLE_AZMON_CATALOG") and mode == azmon.SP:
        if any(body["role"] == "Contributor" for _, _, body in changes):
            checks.unknown("Check the catalog SP's Database Admin after workspace Contributor is granted.")
        elif not bootstrap.has_database_admin(fabric_client(env["FABRIC_SP_PROFILE"]), uri, database):
            raise Error(f"FABRIC_SP_PROFILE requires Database Admin on {database} for query acceleration.")
        else:
            print(f"PASS: Catalog service principal has Database Admin on {database}.")
    return workspace_principal


def check_platform_dcr(checks, arm, group, group_exists, workspace_id=None):
    name = resource_name(os.environ["PLATFORM_DCR_NAME"])
    rule_id = group + "/providers/Microsoft.Insights/dataCollectionRules/" + name
    rule = arm.get(rule_id, "2024-03-11", optional=True)
    if rule is None:
        checks.actions(arm, group if group_exists else arm.root, DEPLOY | {
            "Microsoft.Insights/dataCollectionRules/read", "Microsoft.Insights/dataCollectionRules/write"})
        print(f"PLAN: Create platform DCR {rule_id} in the Log Analytics workspace region.")
    else:
        if str(rule.get("id", "")).lower() != rule_id.lower() or rule.get("kind") != "PlatformTelemetry":
            raise Error(f"Expected a PlatformTelemetry DCR at {rule_id}.")
        properties = rule["properties"]
        if "provisioningState" in properties and properties["provisioningState"] != "Succeeded":
            raise Error(f"Platform DCR {name} is not ready: {properties['provisioningState']}.")
        destinations = properties["destinations"]["logAnalytics"]
        if len(destinations) != 1:
            raise Error(f"Platform DCR {name} must have a single Log Analytics destination.")
        destination = destinations[0]
        target = str(destination["workspaceResourceId"]).lower()
        if (not target.startswith(group.lower() + "/providers/microsoft.operationalinsights/workspaces/")
                or workspace_id and target != workspace_id.lower()):
            raise Error(f"Platform DCR {name} does not target the selected Log Analytics workspace.")
        sources = {str(s).lower() for source in properties["dataSources"]["platformTelemetry"]
                   for s in source["streams"]}
        routed = {str(s).lower() for flow in properties["dataFlows"] if flow["destinations"] == [destination["name"]]
                  for s in flow["streams"]}
        streams = sources & routed
        prefix = "microsoft.app/managedenvironments:logs-"
        required = {prefix + "containerappconsolelogs", prefix + "containerappsystemlogs"}
        if prefix + "group-all" not in streams and not required.issubset(streams):
            raise Error(f"Platform DCR {name} must route Container Apps console and system logs to the workspace.")
        if not workspace_id:
            checks.unknown("Bicep will verify the generated workspace ID before associating the platform DCR.")
        print(f"PLAN: Reuse platform DCR {rule_id} without modifying it.")
    print("PLATFORM_DCR_EXISTS=" + ("true" if rule is not None else "false"))
    print("Before switching to a DCR, disable overlapping Container Apps diagnostic logs to avoid duplicate ingestion.")


def check_log_workspace(checks, arm, group, source):
    """Return the customer ID (not the ARM ID) and the scope for checking access."""
    env = os.environ
    destination_actions = {WORKSPACE_READ}
    if not env.get("PLATFORM_DCR_NAME"):
        destination_actions.add("Microsoft.OperationalInsights/workspaces/sharedKeys/action")
    workspace = arm.get(source, "2023-09-01", optional=True)
    if workspace is not None:
        if str(workspace.get("id", "")).lower() != source.lower():
            raise Error("Unexpected Log Analytics workspace resource ID.")
        customer = azmon.source_workspace_id(workspace["properties"]["customerId"])
        checks.actions(arm, source, destination_actions)
        print(f"PLAN: Reuse Log Analytics workspace {source} for platform diagnostics.")
        return customer, source

    use_connection = enabled("ENABLE_AZMON_CONNECTION") or enabled("ENABLE_AZMON_CATALOG")
    if env.get("LOG_ANALYTICS_WORKSPACE_ID") or (use_connection and env.get("AZMON_CONNECTION_ID")):
        raise Error("Cannot create a new Log Analytics workspace with a pinned LOG_ANALYTICS_WORKSPACE_ID or "
                    "AZMON_CONNECTION_ID. Verify the selected workspace and group.")
    scope = group
    target_group = arm.get(group, "2022-09-01", optional=True)
    if target_group is None:
        if group.lower() not in {arm.group(env[key]).lower() for key in ("RESOURCE_GROUP", "DEMO_RESOURCE_GROUP")}:
            raise Error("LOG_ANALYTICS_RESOURCE_GROUP does not exist. Create it or select an existing group.")
        scope = arm.root
    elif str(target_group.get("id", "")).lower() != group.lower():
        raise Error("Cannot verify LOG_ANALYTICS_RESOURCE_GROUP: unexpected resource group ID.")
    checks.actions(arm, scope, DEPLOY | destination_actions | {"Microsoft.OperationalInsights/workspaces/write"})
    print(f"PLAN: Create Log Analytics workspace {source} for platform diagnostics.")
    return None, scope


def check_monitor(checks, arm, deployment_id, workspace_principal, mode):
    env = os.environ
    principal = workspace_principal if mode == azmon.WORKSPACE else deployment_id
    setup = enabled("ENABLE_AZMON_IDENTITY")
    connection = enabled("ENABLE_AZMON_CONNECTION")
    catalog = enabled("ENABLE_AZMON_CATALOG")
    group = arm.group(env["LOG_ANALYTICS_RESOURCE_GROUP"])
    source = group + "/providers/Microsoft.OperationalInsights/workspaces/" + resource_name(env["LOG_ANALYTICS_WORKSPACE"])
    profile = None
    if mode == azmon.WORKSPACE:
        if not principal and not setup:
            raise Error("No Fabric workspace identity. Enable ENABLE_AZMON_IDENTITY to provision it.")
        if not principal:
            checks.unknown("Fabric workspace identity will be provisioned; source grant requires its new object ID.")
        else:
            print("PASS: Fabric workspace identity exists.")
    elif connection or catalog:
        profile = azmon.service_principal_profile()
        print("PASS: Fabric service-principal profile and tenant match.")
    source_id, scope = check_log_workspace(checks, arm, group, source)
    print("LOG_ANALYTICS_WORKSPACE_EXISTS=" + ("true" if source_id else "false"))
    if env.get("PLATFORM_DCR_NAME"):
        check_platform_dcr(checks, arm, group, scope != arm.root, source)
    source_access = ArmReader(profile) if connection and profile and not setup else arm
    if source_id and source_access is not arm:
        customer = source_access.get(source, "2023-09-01")["properties"]["customerId"]
        if str(customer).lower() != source_id:
            raise Error("FABRIC_SP_PROFILE did not confirm the same Log Analytics workspace.")
    if setup:
        if mode == azmon.SP:
            app = arm.cli("ad", "app", "show", "--id", env["AZURE_DEPLOYMENT_APP_ID"])
            if app["signInAudience"] != "AzureADMyOrg":
                raise Error("Azure Monitor identity setup requires a single-tenant app registration.")
        role = identity.find_role(arm.cli, group, identity.role_definition(group)) if scope != arm.root else None
        if not role:
            checks.actions(arm, group if scope != arm.root else arm.root, {"Microsoft.Authorization/roleDefinitions/write"})
        missing = identity.missing_source_roles(arm.cli, principal, source if source_id else None, role)
        if missing:
            checks.actions(arm, scope, {ASSIGN})
            checks.unknown(f"Azure Monitor identity setup will grant missing Log Analytics roles for {mode}: "
                           f"{', '.join(missing)}.")
        else:
            print(f"PASS: Verified {mode} roles (connection-creation and Reader) on the selected Log Analytics workspace.")
    if not connection and not catalog:
        return
    if not connection and (not env.get("AZMON_CONNECTION_ID") or not env.get("LOG_ANALYTICS_WORKSPACE_ID")):
        raise Error("Catalog reuse requires AZMON_CONNECTION_ID and LOG_ANALYTICS_WORKSPACE_ID.")
    reader = reader_identity() if connection and mode == azmon.SP else None
    owners = azmon.connection_owners(deployment_id, reader) if connection else {}
    if source_id:
        client = fabric_client(profile, azmon=True)
        item = azmon.resolve_connection(client, source_id, mode)
        if item:
            if owners:
                changes = azmon.connection_owner_plan(client, item, owners)
                print(f"PASS: Existing Azure Monitor {mode} connection verified; {len(changes)} Owner grant change(s) planned.")
                print(f"AZMON_CONNECTION_LOOKUP={item['id']}")
            else:
                print(f"PASS: Existing Azure Monitor {mode} connection and Fabric access match.")
            if not setup and catalog:
                checks.unknown("Identity setup is disabled. Verify the existing connection identity has Reader "
                               "on the Log Analytics workspace for table discovery.")
            return
        azmon.connection_details(client, source_id, mode)
        print(f"PASS: Fabric advertises {mode} for Azure Monitor.")
        checks.unknown("No matching connection visible. Check tenant creation policy or grant the caller access "
                       "to an existing connection and provide AZMON_CONNECTION_ID.")
    else:
        checks.unknown("Fabric connection lookup requires the new Log Analytics workspace's customer ID on apply.")
    if not setup:
        if mode == azmon.WORKSPACE:
            role = identity.find_role(arm.cli, group, identity.role_definition(group)) if source_id else None
            missing = identity.missing_source_roles(arm.cli, principal, source if source_id else None, role)
            if missing:
                raise Error(f"Missing verified workspace identity source roles: {', '.join(missing)}. "
                            "Set ENABLE_AZMON_IDENTITY=true to grant them.")
        else:
            checks.actions(source_access, scope, identity.ACTIONS | {TABLES_READ})
    if reader:
        checks.unknown("Key Vault reader access and network reachability. No secret value is retrieved by this check.")
    if connection:
        print("AZMON_CONNECTION_LOOKUP=" + ("none" if source_id else "deferred"))
    return reader[1] if reader else None


def check_ops_agent(checks, caller):
    profile = os.environ.get("OPS_AGENT_PROFILE")
    source = "OPS_AGENT_PROFILE" if profile else "deployment login"
    sre = load_script("setup-sre-agent")
    try:
        user = account(profile) if profile else caller
        if user.get("type") != "user":
            raise Error("ENABLE_OPS_AGENT requires a signed-in user. Set OPS_AGENT_PROFILE to a user Azure CLI "
                        "directory in the configured tenant or set ENABLE_OPS_AGENT=false.")
        sre.require_delegated_user(fabric_client(profile))
    except (Error, sre.Error) as exc:
        checks.block(f"Operations Agent ({source}): {exc}")
        return
    print(f"PASS: Operations Agent has a delegated user login in the configured tenant ({source}).")
    if profile:
        checks.unknown("Operations Agent user's access to the target workspace and KQL database.")


def main(providers):
    checks = Checks()
    try:
        progress("Azure login and deployment identity")
        arm = ArmReader()
        caller = account()
        print(f"Azure CLI profile: {caller['type']} in the configured tenant and subscription.")
        mode = None
        if any(enabled(flag) for flag in ("ENABLE_AZMON_IDENTITY", "ENABLE_AZMON_CONNECTION", "ENABLE_AZMON_CATALOG")):
            mode = azmon.auth_mode(os.environ.get("AZMON_AUTH_MODE", azmon.DEFAULT_AUTH_MODE))
            if mode == azmon.WORKSPACE:
                azmon.verify_user(caller)
                if enabled("DEPLOY_KEY_VAULT"):
                    raise Error("WorkspaceIdentity cannot be combined with private SP secret deployment.")
            print("Azure Monitor mirroring credential: " + mode)
        if enabled("ENABLE_OPS_AGENT"):
            check_ops_agent(checks, caller)
        if enabled("ENABLE_APPS"):
            checks.unknown("Rayfin requires its own user login. Graph permission to configure the SPA and Rayfin "
                           "secret list/set access for optional mirror operators are not tested.")
            if enabled("ENABLE_SRE_GRANTS"):
                checks.unknown("Rayfin secret list/set access and Microsoft Graph addPassword permission on the "
                               "ledger and selected caller registrations if their client secrets are missing. "
                               "Optional caller registration, service principal creation and agent roles are not tested.")
        checks.unknown("Tenant-level Fabric policies, Azure Policy, deny assignments and actual writes are not tested.")
        principal = arm.deployment_principal()
        print("PASS: Microsoft Graph resolved the deployment service principal in Entra.")
        group_exists, vault_registered = check_azure(checks, arm, providers, caller, principal)
        progress("Fabric workspace and database access")
        workspace_principal = check_workspace(checks, fabric_client(azmon=mode == azmon.WORKSPACE), principal, mode)
        reader = None
        if mode or os.environ.get("LOG_ANALYTICS_WORKSPACE"):
            progress("Azure Monitor access")
            reader = check_monitor(checks, arm, principal, workspace_principal, mode)
        elif os.environ.get("PLATFORM_DCR_NAME"):
            check_platform_dcr(checks, arm, arm.group(os.environ["RESOURCE_GROUP"]), group_exists)
        if enabled("DEPLOY_KEY_VAULT"):
            progress("private Key Vault prerequisites")
            check_vault(checks, arm, group_exists, vault_registered, reader)
    except KeyboardInterrupt:
        print("Permission check cancelled. No cloud resources changed.", file=sys.stderr)
        return 130
    except Error as exc:
        checks.block(str(exc))
    except (argparse.ArgumentTypeError, OSError, KeyError, TypeError, ValueError) as exc:
        checks.block(f"Cannot complete a required read: {exc}")
    # setup.sh captures stdout. Keep each reason with its summary in the same report.
    print(f"Permission check: {len(checks.blockers)} blocker(s), {checks.unverified} unverified. No resources changed.")
    for message in checks.blockers:
        print("BLOCKED: " + message)
    return int(bool(checks.blockers))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
