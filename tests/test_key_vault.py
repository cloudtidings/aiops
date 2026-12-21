"""Exercise private vault planning, readback and credential handling without Azure."""

import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    azure = importlib.import_module("azure_deployment")
    vault = azure.load_script("setup-key-vault")

SUB = "00000000-0000-0000-0000-000000000001"
TENANT = "00000000-0000-0000-0000-000000000002"
APP = "00000000-0000-0000-0000-000000000003"
READER = "00000000-0000-0000-0000-000000000004"
GROUP = f"/subscriptions/{SUB}/resourceGroups/monitoring"
VNET = f"/subscriptions/{SUB}/resourceGroups/network/providers/Microsoft.Network/virtualNetworks/vnet"
SUBNET = VNET + "/subnets/private"
ZONE = GROUP + "/providers/Microsoft.Network/privateDnsZones/" + vault.ZONE
VAULT = GROUP + "/providers/Microsoft.KeyVault/vaults/sample-vault"
SECRET = VAULT + "/secrets/deployment"
ENDPOINT = GROUP + "/providers/Microsoft.Network/privateEndpoints/pe-sample-vault"


class VaultTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, dict(AZURE_TENANT_ID=TENANT, AZURE_SUBSCRIPTION_ID=SUB,
                         AZURE_DEPLOYMENT_APP_ID=APP, RESOURCE_GROUP="monitoring", LOCATION="westus",
                         AZURE_KEY_VAULT_NAME="sample-vault", AZURE_KEY_VAULT_SECRET_NAME="deployment",
                         KEY_VAULT_VNET_RESOURCE_GROUP="network", KEY_VAULT_VNET_NAME="vnet",
                         KEY_VAULT_SUBNET_NAME="private", KEY_VAULT_DNS_RESOURCE_GROUP=""))
        env.start()
        self.addCleanup(env.stop)
        self.resources = {
            VNET: {"location": "eastus", "properties": {"provisioningState": "Succeeded"}},
            SUBNET: {"properties": {"provisioningState": "Succeeded", "delegations": []}},
        }
        self.link = {"virtualNetwork": {"id": VNET}, "registrationEnabled": False,
                     "virtualNetworkLinkState": "Completed", "provisioningState": "Succeeded"}
        self.zone_group = {"provisioningState": "Succeeded",
                           "privateDnsZoneConfigs": [{"properties": {"privateDnsZoneId": ZONE}}]}
        self.connection = {"privateLinkServiceId": VAULT, "groupIds": ["vault"],
                           "privateLinkServiceConnectionState": {"status": "Approved"}}
        with patch("urllib.request.build_opener"):
            self.arm = azure.ArmReader()
        self.arm.get = Mock(side_effect=self.get)
        self.arm.list = Mock(side_effect=self.list_resources)
        self.arm.cli = Mock(side_effect=self.create_network)

    def get(self, path, version, *, optional=False):
        if path not in self.resources:
            if optional:
                return None
            self.fail(f"Missing required resource {path} ({version})")
        return {"id": path, **self.resources[path]}

    def list_resources(self, path, version):
        if path == ZONE + "/virtualNetworkLinks":
            return [{"properties": self.link}]
        if path == ENDPOINT + "/privateDnsZoneGroups":
            return [{"properties": self.zone_group}]
        self.fail(f"Unexpected list: {path} ({version})")

    def create_network(self, *args):
        self.assertEqual(args[:3], ("deployment", "group", "create"))
        self.assertIn("endpointLocation=eastus", args)
        self.assertIn("location=westus", args)
        self.assertIn("vnetId=" + VNET, args)
        self.assertIn("subnetName=private", args)
        self.network_ready()
        return "Succeeded"

    def network_ready(self):
        self.resources.update({
            ZONE: {"properties": {}},
            VAULT: {"location": "westus", "tags": {"purpose": "private-deployment-vault", "deploymentAppId": APP},
                    "properties": {"tenantId": TENANT, "sku": {"name": "standard"}, "enableRbacAuthorization": True,
                                   "enablePurgeProtection": True, "enableSoftDelete": True, "publicNetworkAccess": "Disabled",
                                   "networkAcls": {"bypass": "None", "defaultAction": "Deny"}}},
            ENDPOINT: {"location": "eastus", "properties": {
                "provisioningState": "Succeeded", "subnet": {"id": SUBNET},
                "privateLinkServiceConnections": [{"properties": self.connection}]}},
        })

    def test_create_and_rerun_use_only_protected_input_for_a_missing_secret(self):
        def create_secret(command, **kwargs):
            self.assertIn("@-", command)
            self.assertNotIn("dummy-credential", repr(command))
            self.assertNotIn("dummy-credential", repr(kwargs["env"]))
            self.assertEqual(json.loads(kwargs["input"]), {
                "vaultName": {"value": "sample-vault"}, "secretName": {"value": "deployment"},
                "secretValue": {"value": "dummy-credential"}})
            self.resources[SECRET] = {"properties": {"attributes": {"enabled": True}}}
            return subprocess.CompletedProcess(command, 0)

        with patch("shutil.which", return_value="az"), patch("subprocess.run", side_effect=create_secret) as cli, \
                patch("sys.stdin", io.StringIO("dummy-credential\n")), patch("sys.stdout", io.StringIO()) as output, \
                patch.object(vault.getpass, "getpass", side_effect=AssertionError("unnecessary prompt")):
            vault.deploy(self.arm, False)
            vault.deploy(self.arm, True)
        self.arm.cli.assert_called_once()
        cli.assert_called_once()
        self.assertNotIn("dummy-credential", output.getvalue())

    def test_invalid_existing_resources_stop_before_collecting_a_credential(self):
        self.network_ready()
        for target, change in (
            (self.resources[SUBNET]["properties"], {"delegations": [{"name": "other"}]}),
            (self.resources[VAULT]["properties"], {"publicNetworkAccess": "Enabled"}),
            (self.resources[VAULT]["tags"], {"deploymentAppId": READER}),
            (self.connection, {"privateLinkServiceConnectionState": {"status": "Pending"}}),
            (self.connection, {"privateLinkServiceId": VAULT + "-other"}),
            (self.zone_group, {"privateDnsZoneConfigs": [{"properties": {"privateDnsZoneId": ZONE + "-other"}}]}),
            (self.link, {"registrationEnabled": True}),
        ):
            with self.subTest(change=change), patch.dict(target, change), patch.object(vault, "seed") as seed, \
                    self.assertRaises(azure.Error):
                vault.deploy(self.arm, True)
            seed.assert_not_called()
        self.arm.cli.assert_not_called()

    def test_existing_linked_zone_is_reused_and_approval_is_required_after_deploy(self):
        self.resources[ZONE] = {"properties": {}}
        self.connection["privateLinkServiceConnectionState"]["status"] = "Pending"
        with patch.dict(os.environ, KEY_VAULT_DNS_RESOURCE_GROUP="monitoring"), patch.object(vault, "seed") as seed:
            plan = vault.VaultPlan(self.arm)
            self.assertIn("Microsoft.Network/virtualNetworks/subnets/join/action", plan.required_actions()[SUBNET])
            self.assertNotIn("Microsoft.Network/privateDnsZones/write", plan.required_actions()[GROUP])
            with self.assertRaisesRegex(azure.Error, "Approved"):
                vault.deploy(self.arm, True)
            seed.assert_not_called()
        self.assertIn("existingZoneId=" + ZONE, self.arm.cli.call_args.args)

    def test_reader_grant_is_secret_scoped_and_verified(self):
        self.network_ready()
        self.resources[SECRET] = {"properties": {}}
        assignment = {"principalId": READER, "scope": SECRET,
                      "roleDefinitionId": "/providers/Microsoft.Authorization/roleDefinitions/" + vault.SECRETS_USER}
        self.arm.cli.side_effect = [[], assignment, [assignment], [assignment]]
        with patch("sys.stdout", io.StringIO()):
            vault.grant_reader(self.arm, READER)
            vault.grant_reader(self.arm, READER)
        grant, = [call.args for call in self.arm.cli.call_args_list if "create" in call.args]
        self.assertEqual(grant[grant.index("--scope") + 1], SECRET)
        self.assertEqual(grant[grant.index("--role") + 1], vault.SECRETS_USER)
        self.assertEqual(grant[grant.index("--assignee-object-id") + 1], READER)
        self.arm.cli.side_effect = [[], assignment, [{**assignment, "scope": VAULT}]]
        with self.assertRaisesRegex(azure.Error, "not confirmed"):
            vault.grant_reader(self.arm, READER)

    def test_failed_seed_never_echoes_process_output_or_claims_success(self):
        self.network_ready()
        for code in (0, 1):
            failed = subprocess.CompletedProcess([], code, b"dummy-credential", b"dummy-credential")
            with self.subTest(code=code), patch("shutil.which", return_value="az"), \
                    patch("subprocess.run", return_value=failed), patch.object(vault.getpass, "getpass", return_value="dummy-credential"), \
                    patch("sys.stdout", io.StringIO()) as output, self.assertRaisesRegex(azure.Error, "not confirmed") as error:
                vault.deploy(self.arm, True)
            self.assertNotIn("dummy-credential", output.getvalue() + str(error.exception))


if __name__ == "__main__":
    unittest.main()
