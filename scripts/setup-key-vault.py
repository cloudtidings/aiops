#!/usr/bin/env python3
"""Provision the optional private Key Vault and seed a missing deployment credential."""

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import warnings

from azure_deployment import ArmReader, Error, account, bootstrap, resource_name

TEMPLATES = Path(__file__).resolve().parents[1] / "infra" / "optional"
ZONE = "privatelink.vaultcore.azure.net"
NETWORK_API = "2024-05-01"
DNS_API = "2024-06-01"
VAULT_API = "2024-11-01"
SECRETS_USER = "4633458b-17de-408a-b874-0445c86b69e6"


def resource(arm, path, version, *, optional=False):
    item = arm.get(path, version, optional=optional)
    if item is None and optional:
        return None
    if item["id"].lower() != path.lower() or not isinstance(item.get("properties"), dict):
        raise Error(f"Unexpected ARM resource for {path}.")
    return item


def check_vault(item):
    properties = item["properties"]
    tags = item.get("tags") or {}
    if (tags.get("purpose") != "private-deployment-vault"
            or tags.get("deploymentAppId", "").lower() != os.environ["AZURE_DEPLOYMENT_APP_ID"].lower()
            or item["location"].lower() != os.environ["LOCATION"].lower()
            or properties["tenantId"].lower() != os.environ["AZURE_TENANT_ID"].lower()
            or properties["sku"]["name"].lower() != "standard"
            or properties.get("enableRbacAuthorization") is not True
            or properties.get("enablePurgeProtection") is not True
            or properties.get("enableSoftDelete") is not True
            or properties.get("publicNetworkAccess") != "Disabled"
            or properties.get("networkAcls", {}).get("bypass") != "None"
            or properties.get("networkAcls", {}).get("defaultAction") != "Deny"):
        raise Error("Refusing to use an unrelated or incompatible Key Vault. Check its owner, region and security settings.")


def linked_zone(arm, zone_id, vnet_id, reuse):
    zone = resource(arm, zone_id, DNS_API, optional=not reuse)
    if not zone:
        return False
    links = arm.list(zone_id + "/virtualNetworkLinks", DNS_API)
    matches = [link["properties"] for link in links
               if link["properties"]["virtualNetwork"]["id"].lower() == vnet_id.lower()]
    if not matches and not reuse and (zone.get("tags") or {}).get("purpose") == "private-deployment-vault":
        return False
    if (len(matches) != 1 or matches[0].get("registrationEnabled") is not False
            or matches[0].get("virtualNetworkLinkState") != "Completed"
            or matches[0].get("provisioningState") != "Succeeded"):
        raise Error(f"Require a completed link from {ZONE} to the selected VNet with registration disabled.")
    return True


class VaultPlan:
    """Inspect the exact targets in ARM. Only a 404 indicates a missing resource."""

    def __init__(self, arm, *, group_exists=True, vault_registered=True, reader=None):
        env = os.environ
        self.name = env["AZURE_KEY_VAULT_NAME"]
        self.secret = env["AZURE_KEY_VAULT_SECRET_NAME"]
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]", self.name) or "--" in self.name:
            raise Error("Invalid AZURE_KEY_VAULT_NAME. Use 3-24 letters, digits or single hyphens, starting with a letter.")
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,127}", self.secret):
            raise Error("Invalid AZURE_KEY_VAULT_SECRET_NAME. Use 1-127 letters, digits or hyphens.")
        self.group = arm.group(env["RESOURCE_GROUP"])
        self.vault_id = self.group + "/providers/Microsoft.KeyVault/vaults/" + self.name
        self.secret_id = self.vault_id + "/secrets/" + self.secret
        self.endpoint_id = self.group + "/providers/Microsoft.Network/privateEndpoints/pe-" + self.name
        self.vnet_id = (arm.group(env["KEY_VAULT_VNET_RESOURCE_GROUP"]) + "/providers/Microsoft.Network/virtualNetworks/"
                        + resource_name(env["KEY_VAULT_VNET_NAME"]))
        self.subnet = resource_name(env["KEY_VAULT_SUBNET_NAME"])
        self.subnet_id = self.vnet_id + "/subnets/" + self.subnet
        vnet = resource(arm, self.vnet_id, NETWORK_API)
        subnet = resource(arm, self.subnet_id, NETWORK_API)["properties"]
        self.region = vnet["location"]
        if (not self.region or vnet["properties"].get("provisioningState") != "Succeeded"
                or subnet.get("provisioningState") != "Succeeded" or subnet.get("delegations")
                or self.subnet.lower() in {"gatewaysubnet", "azurefirewallsubnet", "azurefirewallmanagementsubnet",
                                           "azurebastionsubnet", "routeserversubnet"}):
            raise Error("Select a provisioned, non-delegated, non-reserved subnet for the Key Vault endpoint.")

        dns_group = env.get("KEY_VAULT_DNS_RESOURCE_GROUP")
        self.zone_id = (arm.group(dns_group) if dns_group else self.group) + "/providers/Microsoft.Network/privateDnsZones/" + ZONE
        self.linked = (group_exists or bool(dns_group)) and linked_zone(arm, self.zone_id, self.vnet_id, bool(dns_group))
        vault = resource(arm, self.vault_id, VAULT_API, optional=True) if group_exists and vault_registered else None
        self.vault_exists = vault is not None
        if vault:
            check_vault(vault)
        endpoint = resource(arm, self.endpoint_id, NETWORK_API, optional=True) if group_exists else None
        self.endpoint_exists = endpoint is not None
        self.dns_attached = False
        if endpoint:
            properties = endpoint["properties"]
            connections = [c["properties"] for c in properties["privateLinkServiceConnections"]]
            if (not vault or endpoint["location"].lower() != self.region.lower()
                    or properties.get("provisioningState") != "Succeeded"
                    or properties["subnet"]["id"].lower() != self.subnet_id.lower()
                    or properties.get("manualPrivateLinkServiceConnections")
                    or len(connections) != 1 or connections[0]["privateLinkServiceId"].lower() != self.vault_id.lower()
                    or connections[0]["groupIds"] != ["vault"]
                    or connections[0]["privateLinkServiceConnectionState"].get("status") != "Approved"):
                raise Error("Key Vault private endpoint must be Approved and match the selected vault, region and subnet.")
            groups = arm.list(self.endpoint_id + "/privateDnsZoneGroups", NETWORK_API)
            if groups:
                configs = groups[0]["properties"]["privateDnsZoneConfigs"]
                if (len(groups) != 1 or groups[0]["properties"].get("provisioningState") != "Succeeded" or len(configs) != 1
                        or configs[0]["properties"]["privateDnsZoneId"].lower() != self.zone_id.lower()):
                    raise Error("The private endpoint DNS zone group does not match the selected Key Vault zone.")
                self.dns_attached = True

        self.ready = self.linked and self.dns_attached
        self.secret_exists = self.has_secret(arm) if vault else False
        self.reader = None
        if reader and (not self.secret_exists or not bootstrap.has_assignment(arm.cli, reader, self.secret_id, SECRETS_USER)):
            self.reader = reader

    def has_secret(self, arm):
        # The ARM properties API returns metadata only, never the secret value.
        item = resource(arm, self.secret_id, VAULT_API, optional=True)
        if item and item["properties"].get("attributes", {}).get("enabled") is False:
            raise Error("The existing Key Vault secret is disabled. It will not be replaced.")
        return item is not None

    def required_actions(self):
        required = {}

        def need(scope, action):
            required.setdefault(scope, set()).add(action)

        vault_scope = self.vault_id if self.vault_exists else self.group
        if not self.vault_exists:
            need(self.group, "Microsoft.KeyVault/vaults/write")
        if not self.endpoint_exists:
            need(self.group, "Microsoft.Network/privateEndpoints/write")
            need(self.subnet_id, "Microsoft.Network/virtualNetworks/subnets/join/action")
            need(vault_scope, "Microsoft.KeyVault/vaults/PrivateEndpointConnectionsApproval/action")
        if not self.linked:
            need(self.group, "Microsoft.Network/privateDnsZones/write")
            need(self.group, "Microsoft.Network/privateDnsZones/virtualNetworkLinks/write")
            need(self.vnet_id, "Microsoft.Network/virtualNetworks/join/action")
        if not self.dns_attached:
            need(self.endpoint_id if self.endpoint_exists else self.group,
                 "Microsoft.Network/privateEndpoints/privateDnsZoneGroups/write")
            need(self.zone_id if self.linked else self.group, "Microsoft.Network/privateDnsZones/join/action")
        if not self.secret_exists:
            need(vault_scope, "Microsoft.KeyVault/vaults/secrets/write")
        if self.reader:
            need(self.secret_id if self.secret_exists else vault_scope, "Microsoft.Authorization/roleAssignments/write")
        return required


def seed(arm, plan, interactive):
    if interactive:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                value = getpass.getpass("Existing deployment SP client secret (hidden, stored only if missing): ")
            except (getpass.GetPassWarning, EOFError) as exc:
                raise Error("Secure terminal input unavailable. Use --apply with protected standard input.") from exc
    else:
        if sys.stdin.isatty():
            raise Error("Supply the missing SP credential through protected stdin or use --interactive.")
        value = sys.stdin.readline().rstrip("\r\n")
    if not value.strip():
        raise Error("Missing SP credential. Supply it through protected stdin or use --interactive.")

    executable = shutil.which("az")
    if not executable:
        raise Error("Azure CLI was not found on PATH.")
    parameters = {"vaultName": {"value": plan.name}, "secretName": {"value": plan.secret},
                  "secretValue": {"value": value}}
    # Do not pass the credential on argv or relay CLI errors that may quote invalid input.
    result = subprocess.run(
        [executable, "deployment", "group", "create", "--name", "observability-vault-secret",
         "--subscription", arm.subscription, "--resource-group", os.environ["RESOURCE_GROUP"],
         "--template-file", str(TEMPLATES / "key-vault-secret.bicep"), "--parameters", "@-",
         "--only-show-errors", "--output", "none"],
        input=json.dumps(parameters).encode("ascii"), capture_output=True,
        env={**os.environ, "AZURE_LOGGING_ENABLE_LOG_FILE": "false", "AZURE_CORE_COLLECT_TELEMETRY": "false"},
    )
    if result.returncode or not plan.has_secret(arm):
        raise Error("Secret creation was not confirmed. Check the observability-vault-secret deployment and ARM access.")


def deploy(arm, interactive):
    plan = VaultPlan(arm)
    if not plan.ready:
        state = arm.cli(
            "deployment", "group", "create", "--name", "observability-vault",
            "--resource-group", os.environ["RESOURCE_GROUP"], "--template-file", str(TEMPLATES / "key-vault.bicep"),
            "--parameters", "vaultName=" + plan.name, "location=" + os.environ["LOCATION"],
            "deploymentAppId=" + os.environ["AZURE_DEPLOYMENT_APP_ID"], "vnetId=" + plan.vnet_id,
            "subnetName=" + plan.subnet, "endpointLocation=" + plan.region,
            "existingZoneId=" + (plan.zone_id if plan.linked else ""), "--query", "properties.provisioningState",
        )
        if state != "Succeeded":
            raise Error("Private Key Vault deployment did not succeed.")
        plan = VaultPlan(arm)
        if not plan.ready:
            raise Error("Private endpoint or DNS setup not confirmed. Check provisioning and rerun before seeding.")
    print("Verified private Key Vault, approved endpoint and linked DNS zone.")
    if plan.secret_exists:
        print("Existing secret retained without reading its value.")
    else:
        seed(arm, plan, interactive)
        print("Verified Key Vault secret metadata.")


def grant_reader(arm, reader):
    # Resolve the connection first: an existing connection does not need secret access.
    plan = VaultPlan(arm, reader=reader)
    if not plan.ready or not plan.secret_exists:
        raise Error("Verify the private vault, endpoint, DNS link and secret before granting access.")
    if plan.reader:
        arm.cli("role", "assignment", "create", "--assignee-object-id", plan.reader, "--assignee-principal-type",
                "User", "--role", SECRETS_USER, "--scope", plan.secret_id)
        if not bootstrap.has_assignment(arm.cli, plan.reader, plan.secret_id, SECRETS_USER):
            raise Error("Secret-scoped Key Vault Secrets User grant not confirmed. Check RBAC propagation and retry.")
        print("Verified Key Vault Secrets User for the connection reader on the selected secret only.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--interactive", action="store_true")
    args = parser.parse_args()
    try:
        account()
        deploy(ArmReader(), args.interactive)
    except (Error, KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(1, f"Private Key Vault setup stopped: {exc}\n")


if __name__ == "__main__":
    main()
