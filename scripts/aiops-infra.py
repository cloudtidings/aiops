#!/usr/bin/env python3
"""Offline preview by default. Run one approved AIOps infrastructure phase at a time."""

import argparse
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
TF = ROOT / "infra" / "terraform"
GROUP = "rg-aiops"
REGION = "australiaeast"
WORKSPACE = "AIops Workspace"
DATABASE = "AIops"
PAID_SKUS = {"F2", "F4", "F8", "F16", "F32", "F64", "F128", "F256", "F512", "F1024", "F2048",
             "F4096", "F8192", "P1", "P2", "P3", "P4", "P5"}


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bootstrap = load_script("bootstrap-fabric")
Error = bootstrap.FabricError


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        raise Error("Expected an explicit UUID for each identity or item.")
    if not uuid.UUID(value).int:
        raise Error("Empty UUIDs are not deployment targets.")
    return value.lower()


def group_id(settings):
    return f"/subscriptions/{settings['subscription_id']}/resourceGroups/{GROUP}"


def backend(settings):
    for key, pattern in (("state_resource_group", r"[\w.()-]{1,90}"),
                         ("state_storage_account", r"[a-z0-9]{3,24}"),
                         ("state_container", r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")):
        if not isinstance(settings.get(key), str) or not re.fullmatch(pattern, settings[key]):
            raise Error(f"Invalid {key}. Use approved Entra-accessible storage.")
    return {
        "subscription_id": settings["subscription_id"],
        "tenant_id": settings["tenant_id"],
        "resource_group_name": settings["state_resource_group"],
        "storage_account_name": settings["state_storage_account"],
        "container_name": settings["state_container"],
        "key": "aiops/prod/infrastructure.tfstate",
        "use_azuread_auth": True,
    }


def approved_collector(settings):
    def private_file(key, suffix):
        raw = settings.get(key)
        if not isinstance(raw, str) or not Path(raw).is_absolute() or not raw.endswith(suffix):
            raise Error(f"Supply an absolute private {key} (*{suffix}) outside the checkout.")
        path = Path(raw).resolve()
        if ROOT in path.parents or not path.name.endswith(suffix) or not path.is_file():
            raise Error(f"Expected an existing private {key} (*{suffix}) outside the checkout.")
        return path

    policy_path = private_file("collector_policy_path", ".local.json")
    config_path = private_file("collector_config_path", ".local.yaml")
    digest = settings.get("collector_config_sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise Error("Set collector_config_sha256 to the approved lowercase Container Apps output SHA-256.")
    renderer = load_script("render-collector-profile")
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8-sig"))
        expected = renderer.render("container-apps", policy).encode("utf-8")
    except (json.JSONDecodeError, UnicodeError, renderer.ProfileError):
        raise Error("Invalid collector policy or base. Review and re-render the Container Apps profile.") from None
    actual = config_path.read_bytes()
    if actual != expected:
        raise Error("Collector YAML differs from the rendered container-apps profile for the approved policy.")
    if hashlib.sha256(actual).hexdigest() != digest:
        raise Error("Collector YAML does not match the approved collector_config_sha256.")
    return str(config_path)


def inputs(settings, runtime):
    allowed = {"tenant_id", "subscription_id", "resource_group_name", "location", "state_resource_group",
               "state_storage_account", "state_container", "existing_workspace_id", "capacity_id", "workspace_id",
               "create_workspace", "node_count", "node_vm_size", "zones", "allow_restricted_public_api",
               "aks_authorized_ip_ranges", "collector_policy_path", "collector_config_path", "collector_config_sha256",
               "aks_admin_principal_id", "aks_admin_principal_type"}
    if not isinstance(settings, dict) or settings.keys() - allowed:
        raise Error("Unrecognized settings. Check the production input names before proceeding.")
    for key in ("tenant_id", "subscription_id", "capacity_id"):
        identifier(settings.get(key))
    if settings["resource_group_name"] != GROUP or settings["location"] != REGION:
        raise Error(f"Expected existing {GROUP} in {REGION}.")
    existing = settings.get("existing_workspace_id", "")
    prefix = group_id(settings) + "/providers/Microsoft.OperationalInsights/workspaces/"
    if existing != "" and not re.fullmatch(re.escape(prefix) + r"[a-z0-9][a-z0-9-]{2,61}[a-z0-9]", existing, re.I):
        raise Error("Existing workspace must be an ARM ID in the approved subscription and group.")
    profile = dict(tenant_id=settings["tenant_id"], existing_workspace_id=existing,
                   node_count=settings.get("node_count", 3), node_vm_size=settings.get("node_vm_size", "Standard_D4ds_v5"),
                   zones=settings.get("zones", ["1", "2", "3"]), collector_config_path="",
                   allow_restricted_public_api=settings.get("allow_restricted_public_api", False))
    if (type(profile["node_count"]) is not int or profile["node_count"] != 3
            or profile["node_vm_size"] != "Standard_D4ds_v5"):
        raise Error("The approved production scope is exactly three Standard_D4ds_v5 nodes.")
    zones = profile["zones"]
    if not isinstance(zones, list) or not set(zones) <= {"1", "2", "3"} or len(set(zones)) != len(zones):
        raise Error("Supply unique supported zones, or explicitly approve a non-zonal pool with [].")
    ranges = settings.get("aks_authorized_ip_ranges", [])
    if not isinstance(ranges, list) or profile["allow_restricted_public_api"] is not bool(ranges):
        raise Error("Public API access needs both explicit opt-in and restricted source ranges; private AKS accepts neither.")
    for cidr in ranges:
        if not isinstance(cidr, str) or "/" not in cidr:
            raise Error("Specify API administrator egress as an IPv4 CIDR.")
        network = ipaddress.IPv4Network(cidr)
        if network.prefixlen < 24 or network.network_address.packed[0] == 0:
            raise Error("Allow only specific IPv4 egress ranges (/24 to /32).")
    values = dict(subscription_id=settings["subscription_id"], resource_group_name=GROUP, location=REGION,
                  environment="prod", project="aiops", create_resource_group=False, aiops=profile,
                  deploy_managed_grafana=False, deploy_fabric_capacity=False, deploy_event_hubs=False,
                  deploy_aks=runtime, deploy_collector=runtime, aks_authorized_ip_ranges=ranges)
    if runtime:
        profile["collector_config_path"] = approved_collector(settings)
        values.update(aks_admin_principal_id=identifier(settings["aks_admin_principal_id"]),
                      aks_admin_principal_type=settings["aks_admin_principal_type"], kusto_database=DATABASE)
        if values["aks_admin_principal_type"] not in ("Group", "User", "ServicePrincipal"):
            raise Error("Specify the actual Entra administrator principal type.")
    return values


def az_read(*args):
    executable = shutil.which("az")
    if not executable:
        raise Error("Install Azure CLI before live verification.")
    result = subprocess.run([executable, *args, "--only-show-errors", "-o", "json"],
                            check=True, text=True, capture_output=True, timeout=60)
    return json.loads(result.stdout)


def verify_target(settings):
    account = az_read("account", "show")
    if (identifier(account["tenantId"]) != settings["tenant_id"].lower()
            or identifier(account["id"]) != settings["subscription_id"].lower()
            or account["state"] != "Enabled" or account["environmentName"] != "AzureCloud"):
        raise Error("Active Azure CLI tenant, subscription, state or cloud mismatch. No automatic account switching.")
    group = az_read("group", "show", "--name", GROUP, "--subscription", settings["subscription_id"])
    if (group["id"].lower() != group_id(settings).lower() or group["location"].lower() != REGION
            or group["properties"]["provisioningState"] != "Succeeded"):
        raise Error("Resource group identity, region or provisioning state mismatch.")


def terraform(folder, *args, read=False, private=False):
    executable = shutil.which("terraform")
    if not executable:
        raise Error("Install the repository's pinned Terraform toolchain.")
    # Keep demo inputs, backend selection and alternate credentials out of this run.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(("TF_", "ARM_"))}
    env.update(TF_DATA_DIR=str(folder / ".terraform"), TF_INPUT="0", ARM_USE_CLI="true", CHECKPOINT_DISABLE="1")
    # Terraform's human-readable diff and diagnostics can contain the entire OTEL_CONFIG.
    output = subprocess.DEVNULL if private else None
    result = subprocess.run([executable, *args], cwd=TF, env=env, check=True, encoding="utf-8",
                            stdout=subprocess.PIPE if read else output, stderr=output)
    if read:
        return json.loads(result.stdout)


def check_backend(folder, expected):
    workspace = folder / ".terraform" / "environment"
    if workspace.exists() and workspace.read_text(encoding="utf-8").strip() != "default":
        raise Error("Only the default Terraform workspace is allowed for the approved state key.")
    cached = json.loads((folder / ".terraform" / "terraform.tfstate").read_text(encoding="utf-8"))["backend"]
    if cached["type"] != "azurerm" or any(cached["config"].get(k) != v for k, v in expected.items()):
        raise Error("Backend mismatch. Stop and verify the approved state container and key; do not migrate or reset.")


def foundation(folder, settings):
    outputs = terraform(folder, "output", "-json", read=True)
    law = settings.get("existing_workspace_id") or (
        group_id(settings) + "/providers/Microsoft.OperationalInsights/workspaces/aiops-workspace")
    for key, expected in (("tenant_id", settings["tenant_id"]), ("resource_group_id", group_id(settings)),
                          ("platform_log_analytics_workspace_id", law)):
        if outputs[key]["value"].lower() != expected.lower():
            raise Error("Foundation outputs do not match the approved target.")
    return identifier(outputs["collector_identity_client_id"]["value"])


def capacity_client(settings):
    capacity = identifier(settings["capacity_id"])
    client = bootstrap.FabricClient(request_headers={"x-ms-fabric-skill": "azmon-mirroredcatalogs-operations-cli"})
    matches = [item for item in client.list_all("/capacities") if str(item.get("id")).lower() == capacity]
    if len(matches) != 1:
        raise Error("Expected exactly one accessible capacity with the approved ID.")
    match = matches[0]
    sku = match.get("sku")
    if match.get("state") != "Active" or not isinstance(sku, str) or sku not in PAID_SKUS:
        raise Error("An existing active paid Fabric F or Premium P capacity is required. No trial or new capacity.")
    region = match.get("region")
    if not isinstance(region, str) or not region.strip():
        raise Error("Cannot review the Fabric capacity region.")
    print(f"Existing Fabric capacity: SKU {sku}, region {region}.")
    return client


def fabric_target(settings, create=False, preview=False):
    capacity = identifier(settings["capacity_id"])
    client = capacity_client(settings)
    workspace = bootstrap.unique_named(client.list_all("/workspaces"), WORKSPACE, case_sensitive=False)
    house = None
    if workspace:
        if (workspace["displayName"] != WORKSPACE or not settings.get("workspace_id")
                or identifier(workspace["id"]) != identifier(settings["workspace_id"])):
            raise Error("Workspace does not match the approved name and ID.")
        base = "/workspaces/" + workspace["id"]
        _, _, details = client.request("GET", base)
        if details.get("capacityId", "").lower() != capacity:
            raise Error("Workspace capacity mismatch. No automatic reassignment.")
        house = bootstrap.unique_named(client.list_all(base + "/eventhouses"), DATABASE, case_sensitive=False)
        db = bootstrap.unique_named(client.list_all(base + "/kqlDatabases"), DATABASE, case_sensitive=False)
        if any(item and item["displayName"] != DATABASE for item in (house, db)):
            raise Error("Resolve case-conflicting Fabric names before provisioning.")
        if db:
            _, _, detail = client.request("GET", base + "/kqlDatabases/" + identifier(db["id"]))
            properties = detail["properties"]
            if not house or properties["parentEventhouseItemId"] != house["id"]:
                raise Error(f"{DATABASE} database is not in the approved Eventhouse.")
            uri = properties["queryServiceUri"]
            if not re.fullmatch(r"https://(?!ingest-)[a-z0-9][a-z0-9.-]*\.kusto\.fabric\.microsoft\.com/?", uri):
                raise Error("Expected the Fabric database query URI.")
            return uri
    elif "workspace_id" in settings or settings.get("create_workspace") is not True:
        raise Error("Workspace not visible. Never replace a missing workspace; creation requires explicit opt-in.")
    if preview:
        print("Fabric plan:", "reuse" if workspace else "create", WORKSPACE + ";",
              "reuse" if house else "create", f"{DATABASE} Eventhouse; create {DATABASE} database and apply fabric/schema.kql.")
        return None
    if not create:
        raise Error("Complete and verify Fabric bootstrap before granting access or planning runtime.")
    args = argparse.Namespace(workspace_id=workspace["id"] if workspace else None, workspace_name=WORKSPACE,
                              capacity_id=capacity, eventhouse_name=DATABASE, database_name=DATABASE,
                              update_schema=False, grafana_principal_id=None)
    result = bootstrap.bootstrap(client, args, (ROOT / "fabric" / "schema.kql").read_text(encoding="utf-8"))
    print("Verify and pin workspace_id privately:", result["workspaceId"])
    return result["queryServiceUri"]


def review_collector(apps, collector_sha256):
    def single(block, label):
        if not isinstance(block, list) or len(block) != 1 or not isinstance(block[0], dict):
            raise Error(f"Expected exactly one known {label} in the runtime plan.")
        return block[0]

    # Terraform's parallel after_unknown mask can mark individual fields or whole blocks.
    # Distinguish unknown from null, and permit unrelated computed values such as the identity.
    unknown = object()

    def known(value, mask):
        if mask is False:
            return value
        if isinstance(value, dict) and isinstance(mask, dict):
            return {key: known(value.get(key), mask.get(key, False)) for key in value.keys() | mask.keys()}
        if isinstance(value, list) and isinstance(mask, list) and len(value) == len(mask):
            return [known(item, flag) for item, flag in zip(value, mask)]
        return unknown

    app = single(apps, "managed Container App")
    if app.get("address") != "module.collector[0].azurerm_container_app.collector":
        raise Error("Unexpected collector resource address in the runtime plan.")
    change = app["change"]
    after = known(change.get("after"), change.get("after_unknown", False))
    if not isinstance(after, dict) or after.get("name") != "prod-ca-aiops":
        raise Error("Expected prod-ca-aiops in the runtime plan.")
    template = single(after.get("template"), "collector template")
    container = single(template.get("container"), "collector container")
    if container.get("name") != "collector":
        raise Error("Expected a container named collector in the runtime plan.")
    env = container.get("env")
    if not isinstance(env, list) or not all(isinstance(item, dict) and isinstance(item.get("name"), str)
                                            and item["name"] for item in env):
        raise Error("Missing or unknown collector environment names in the runtime plan.")
    entry = single([item for item in env if item["name"] == "OTEL_CONFIG"], "collector OTEL_CONFIG")
    config = entry.get("value")
    if (not isinstance(config, str) or not config or entry.get("secret_name") not in (None, "")
            or hashlib.sha256(config.encode("utf-8")).hexdigest() != collector_sha256):
        raise Error("Planned OTEL_CONFIG does not match the approved collector configuration.")


def review(plan, expected, collector_sha256=None):
    if plan.get("errored") or plan.get("complete") is False or plan.get("deferred_changes"):
        raise Error("Refusing incomplete or deferred Terraform plan.")
    for key, value in expected.items():
        if plan["variables"][key]["value"] != value:
            raise Error(f"Plan input mismatch: {key}. Generate a fresh plan.")
    allowed = {"azurerm_log_analytics_workspace", "azurerm_user_assigned_identity", "azurerm_application_insights"}
    if expected["deploy_aks"]:
        allowed.update({"azurerm_kubernetes_cluster", "azurerm_role_assignment", "azurerm_federated_identity_credential",
                        "azurerm_monitor_data_collection_rule", "azurerm_monitor_data_collection_rule_association",
                        "azurerm_container_app_environment", "azurerm_monitor_diagnostic_setting", "azurerm_container_app"})
    if not isinstance(plan.get("resource_changes"), list):
        raise Error("Missing Terraform resource changes. Generate a fresh plan.")
    apps = []
    for item in plan["resource_changes"]:
        change = item["change"]
        if change["actions"] not in (["read"], ["no-op"], ["create"], ["update"]) or change.get("importing"):
            raise Error("Refusing a destructive, replacement, import or unrecognized action.")
        if item["mode"] == "managed" and item["type"] not in allowed:
            raise Error("Plan includes out-of-scope infrastructure.")
        if item["mode"] == "managed" and item["type"] == "azurerm_container_app":
            apps.append(item)
    if expected["deploy_collector"]:
        review_collector(apps, collector_sha256)


def run_plan(folder, phase, values, reviewed, *, collector_sha256=None):
    path = folder / (phase + ".tfplan")
    runtime = phase == "runtime"
    if not reviewed:
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            variables = Path(tmp) / "inputs.tfvars.json"
            variables.write_text(json.dumps(values), encoding="utf-8")
            terraform(folder, "plan", "-input=false", "-var-file=" + str(variables), "-out=" + str(path),
                      private=runtime)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if reviewed and reviewed != digest:
        raise Error("Plan SHA-256 mismatch. Review a fresh saved plan.")
    plan = terraform(folder, "show", "-json", str(path), read=True, private=runtime)
    review(plan, values, collector_sha256)
    if not reviewed:
        instruction = "Review the saved runtime plan privately." if runtime else "Review the full foundation plan above."
        print(f"{instruction} Saved plan SHA-256: {digest}")
    elif not plan.get("applyable"):
        raise Error("Plan is not applyable. No changes made.")
    elif hashlib.sha256(path.read_bytes()).hexdigest() != reviewed:
        raise Error("Plan changed during review.")
    else:
        terraform(folder, "apply", "-input=false", str(path), private=runtime)
        if runtime:
            print("Runtime apply completed. Verify rollout and ingestion separately.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("phase", nargs="?", default="preview", choices=(
        "preview", "verify", "init", "plan-foundation", "apply-foundation", "plan-fabric", "fabric", "grant",
        "plan-runtime", "apply-runtime"))
    parser.add_argument("--settings", type=Path, help="Private .local.json in a dedicated folder outside this checkout.")
    parser.add_argument("--approve", action="store_true", help="Authorize only this write phase after separate approval.")
    parser.add_argument("--reviewed-sha256", help="Exact digest of the reviewed saved Terraform plan.")
    parser.add_argument("--grant-verified", action="store_true", help="Operator has confirmed database ingestor access.")
    args = parser.parse_args(argv)
    phase = args.phase
    apply = phase.startswith("apply-")
    runtime = phase.endswith("-runtime")
    if args.approve != (apply or phase in ("init", "fabric")):
        parser.error("Use --approve only and always for init, fabric or applying an approved saved plan.")
    if apply != bool(args.reviewed_sha256) or (apply and not re.fullmatch("[0-9a-f]{64}", args.reviewed_sha256)):
        parser.error("Only apply requires --reviewed-sha256 with the reviewed plan digest.")
    if runtime != args.grant_verified:
        parser.error("Only runtime phases require --grant-verified after checking the separate KQL grant.")
    if phase == "preview" and not args.settings:
        print(f"OFFLINE PLAN (no discovery or writes): existing {GROUP}/{REGION}; separate Entra backend; "
              "foundation: collector identity, aiops-workspace or explicit reuse, workspace-based Application Insights; "
              f"{WORKSPACE} > {DATABASE} Eventhouse > {DATABASE} KQL database on existing paid capacity; manual ingestor grant; "
              "runtime defaults: internal Container Apps collector, private Standard AKS, 3 x Standard_D4ds_v5, "
              "zones 1/2/3, ContainerLogV2. No demo, Grafana, mirror, workload, agent or notification deployment.")
        return
    if not args.settings or not args.settings.name.endswith(".local.json") or ROOT in args.settings.resolve().parents:
        parser.error("Use --settings with a private .local.json file outside this checkout.")
    folder = args.settings.resolve().parent
    settings = json.loads(args.settings.read_text(encoding="utf-8-sig"))
    values = inputs(settings, runtime or phase == "preview")
    if phase == "preview":
        profile = values["aiops"]
        access = "restricted public" if profile["allow_restricted_public_api"] else "private"
        law = "reuse specified LAW" if profile["existing_workspace_id"] else "create aiops-workspace"
        print(f"OFFLINE PLAN (no discovery or writes): {GROUP}/{REGION}, {law}, identity, Application Insights; "
              f"{WORKSPACE} > {DATABASE} Eventhouse and database on existing paid capacity; separate grant; internal Container Apps and "
              f"{access} Standard AKS, {profile['node_count']} x {profile['node_vm_size']}, zones {profile['zones']}.")
        return
    if phase == "verify":
        verify_target(settings)
        resources = az_read("resource", "list", "--resource-group", GROUP, "--subscription",
                            settings["subscription_id"], "--query", "[].id")
        existing = settings.get("existing_workspace_id", "").lower()
        if sorted(resource.lower() for resource in resources) != ([existing] if existing else []):
            raise Error("Initial group inventory differs from the approved empty group or explicit LAW-only target.")
        capacity_client(settings)
        print("Tenant, subscription, initial group inventory and existing paid capacity verified. No resources changed.")
        return
    expected = backend(settings)
    for pattern in ("terraform.tfvars*", "*.auto.tfvars*", "*override.tf*", "*.tfstate", "terraform.tfstate.d"):
        if any(TF.glob(pattern)):
            raise Error("Use a clean Terraform root without local state, auto-loaded inputs or overrides.")
    verify_target(settings)
    if phase == "init":
        if (folder / ".terraform" / "terraform.tfstate").exists():
            check_backend(folder, expected)
        options = [f"-backend-config={k}={v}" for k, v in expected.items() if k != "use_azuread_auth"]
        terraform(folder, "init", "-input=false", "-lockfile=readonly", *options)
    check_backend(folder, expected)
    if phase == "init":
        return
    if phase in ("plan-foundation", "apply-foundation"):
        capacity_client(settings)
    if runtime or phase in ("plan-fabric", "fabric", "grant"):
        client_id = foundation(folder, settings)
        uri = fabric_target(settings, create=phase == "fabric", preview=phase == "plan-fabric")
        if phase == "plan-fabric":
            if uri:
                print(f"Reuse existing {DATABASE} database. No schema update:", uri)
            return
        if phase == "fabric":
            print("Verify the database, schema and permissions before the separate grant:", uri)
            return
        if phase == "grant":
            print(f"Review only; run separately in the verified {DATABASE} database:", uri)
            print(f".add database ['{DATABASE}'] ingestors ('aadapp={client_id};{settings['tenant_id']}')")
            return
        values["kusto_cluster_uri"] = uri
    run_plan(folder, "runtime" if runtime else "foundation", values, args.reviewed_sha256,
             collector_sha256=settings["collector_config_sha256"] if runtime else None)


if __name__ == "__main__":
    try:
        main()
    except (Error, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"AIOps infrastructure stopped: {exc}")
