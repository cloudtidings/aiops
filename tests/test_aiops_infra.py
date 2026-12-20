"""No credentials, Terraform executable or network access needed."""

import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

SPEC = importlib.util.spec_from_file_location("infra", Path(__file__).resolve().parents[1] / "scripts/aiops-infra.py")
infra = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(infra)
profile = infra.load_script("render-collector-profile")


def uid():
    return str(uuid.uuid4())


class InfraTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.folder = Path(private.name).resolve()
        self.file = self.folder / "test.local.json"
        self.settings = dict(tenant_id=uid(), subscription_id=uid(), resource_group_name="rg-aiops",
                             location="australiaeast", state_resource_group="state", state_storage_account="teststate",
                             state_container="tfstate", capacity_id=uid(), workspace_id=uid())
        self.file.write_text(json.dumps(self.settings))
        self.args = ["--settings", str(self.file)]
        self.account = dict(tenantId=self.settings["tenant_id"], id=self.settings["subscription_id"],
                            state="Enabled", environmentName="AzureCloud")
        self.group = dict(id=infra.group_id(self.settings), location="australiaeast",
                          properties={"provisioningState": "Succeeded"})
        self.output = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(self.output))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        stack.enter_context(patch.object(infra.subprocess, "run", side_effect=AssertionError("unexpected tool invocation")))
        stack.enter_context(patch.object(infra.bootstrap, "FabricClient", side_effect=AssertionError("unexpected Fabric access")))

    def runtime_settings(self):
        self.policy = {"environment": "prod", "services": ["approved-api"]}
        policy = self.folder / "policy.local.json"
        policy.write_text(json.dumps(self.policy), encoding="utf-8")
        self.config = self.folder / "collector.local.yaml"
        self.yaml = profile.render("container-apps", self.policy).encode("utf-8")
        self.config.write_bytes(self.yaml)
        return dict(self.settings, aks_admin_principal_id=uid(), aks_admin_principal_type="Group",
                    collector_policy_path=str(policy), collector_config_path=str(self.config),
                    collector_config_sha256=hashlib.sha256(self.yaml).hexdigest())

    def test_preview_and_missing_approvals_never_contact_services(self):
        infra.main([])
        self.assertIn("OFFLINE PLAN", self.output.getvalue())
        for args in (["init"], ["fabric"], ["apply-foundation", "--approve"],
                     ["apply-runtime", "--reviewed-sha256", "a" * 64, "--grant-verified"],
                     ["plan-runtime"], ["plan-foundation", "--approve"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                infra.main(args + self.args)

    def test_reject_wrong_active_target_before_any_terraform_command(self):
        for account, group in ((dict(self.account, tenantId=uid()), self.group),
                               (dict(self.account, id=uid()), self.group),
                               (self.account, dict(self.group, location="westus3")),
                               (self.account, dict(self.group, id=self.group["id"] + "-other"))):
            with self.subTest(group=group), patch.object(infra, "az_read", side_effect=[account, group]), \
                    patch.object(infra, "terraform") as tf, self.assertRaises(infra.Error):
                infra.main(["init", "--approve"] + self.args)
            tf.assert_not_called()

    def test_explicit_backend_and_identity_separation(self):
        cached = self.folder / ".terraform" / "terraform.tfstate"
        cached.parent.mkdir()
        backend = infra.backend(self.settings)
        cached.write_text(json.dumps({"backend": {"type": "azurerm", "config": backend}}))
        with patch.object(infra, "az_read", side_effect=[self.account, self.group]), patch.object(infra, "terraform") as tf:
            infra.main(["init", "--approve"] + self.args)
            self.assertIn("-backend-config=key=aiops/prod/infrastructure.tfstate", tf.call_args.args)
            self.assertNotIn("-migrate-state", tf.call_args.args)
        with self.assertRaisesRegex(infra.Error, "Backend"):
            infra.check_backend(self.folder, dict(backend, key="dev.tfstate"))
        (cached.parent / "environment").write_text("demo")
        with self.assertRaisesRegex(infra.Error, "default Terraform workspace"):
            infra.check_backend(self.folder, backend)
        with patch.object(infra, "terraform", return_value={"tenant_id": {"value": uid()}}), \
                self.assertRaisesRegex(infra.Error, "Foundation"):
            infra.foundation(self.folder, self.settings)

    def test_production_inputs_separate_grant_from_runtime_and_reject_demo(self):
        deploy = infra.inputs(self.settings, False)
        self.assertFalse(any(value for key, value in deploy.items() if key.startswith("deploy_")))
        self.assertFalse(deploy["create_resource_group"])
        settings = self.runtime_settings()
        with self.assertRaises(infra.Error):
            infra.inputs(dict(settings, collector_config_path=str(infra.ROOT / "collector" / "cloud.yaml")), True)
        deploy = infra.inputs(settings, True)
        self.assertNotIn("collector_policy_path", json.dumps(deploy))
        self.assertNotIn("collector_config_sha256", json.dumps(deploy))
        self.assertEqual({k for k, v in deploy.items() if k.startswith("deploy_") and v},
                         {"deploy_aks", "deploy_collector"})
        profile = deploy["aiops"]
        self.assertEqual((profile["node_count"], profile["node_vm_size"], profile["zones"]),
                         (3, "Standard_D4ds_v5", ["1", "2", "3"]))
        self.assertFalse(profile["allow_restricted_public_api"])
        for ranges, opt_in in (([], True), (["0.0.0.0/0"], True), (["203.0.113.10/32"], False)):
            with self.assertRaises(infra.Error):
                infra.inputs(dict(settings, aks_authorized_ip_ranges=ranges, allow_restricted_public_api=opt_in), True)
        public = infra.inputs(dict(settings, aks_authorized_ip_ranges=["203.0.113.10/32"],
                                   allow_restricted_public_api=True, zones=[]), True)
        self.assertEqual(public["aks_authorized_ip_ranges"], ["203.0.113.10/32"])
        self.assertEqual(public["aiops"]["zones"], [])
        for override in ({"node_count": 4}, {"node_vm_size": "Standard_D2ds_v5"}):
            with self.assertRaisesRegex(infra.Error, "approved production scope"):
                infra.inputs(dict(settings, **override), True)
        self.file.write_text(json.dumps(dict(settings, zones=["1", "2"])))
        infra.main(["preview"] + self.args)
        self.assertIn("private Standard AKS, 3 x Standard_D4ds_v5, zones ['1', '2']", self.output.getvalue())
        self.assertNotIn(settings["aks_admin_principal_id"], self.output.getvalue())
        with self.assertRaisesRegex(infra.Error, "workspace"):
            infra.inputs(dict(settings, existing_workspace_id=infra.group_id(settings) + "-other"), False)

    def test_preview_and_runtime_reject_unreviewed_bytes_even_with_matching_hash(self):
        settings = self.runtime_settings()
        for data in (b"receivers: {}", self.yaml.replace(b"approved-api", b"unapproved-api"),
                     self.yaml.replace(b"\n", b"\r\n"), profile.render("aks", self.policy).encode(),
                     profile.render("container-apps", dict(self.policy, log_body="mask")).encode()):
            self.config.write_bytes(data)
            self.file.write_text(json.dumps(dict(settings, collector_config_sha256=hashlib.sha256(data).hexdigest())))
            for args in (["preview"], ["plan-runtime", "--grant-verified"],
                         ["apply-runtime", "--grant-verified", "--approve", "--reviewed-sha256", "a" * 64]):
                with self.subTest(phase=args[0], size=len(data)), self.assertRaisesRegex(infra.Error, "render"):
                    infra.main(args + self.args)

    def test_private_policy_and_approved_digest_are_required_only_for_runtime_inputs(self):
        settings = self.runtime_settings()
        wrong_suffix = self.folder / "policy.json"
        wrong_suffix.write_text(json.dumps(self.policy))
        for override in ({"collector_config_sha256": None}, {"collector_config_sha256": "0" * 64},
                         {"collector_policy_path": None}, {"collector_policy_path": str(wrong_suffix)},
                         {"collector_policy_path": "relative.local.json"}):
            with self.subTest(override=override), self.assertRaises(infra.Error):
                infra.inputs(dict(settings, **override), True)
        checkout = self.folder / "checkout"
        checkout.mkdir()
        policy = checkout / "policy.local.json"
        policy.write_text(json.dumps(self.policy))
        with patch.object(infra, "ROOT", checkout), self.assertRaisesRegex(infra.Error, "outside"):
            infra.inputs(dict(settings, collector_policy_path=str(policy)), True)
        Path(settings["collector_policy_path"]).write_text('{"environment": "prod", "services": []}')
        with self.assertRaises(infra.Error):
            infra.inputs(settings, True)
        self.assertEqual(infra.inputs(settings, False), infra.inputs(self.settings, False))

    def test_initial_preflight_checks_empty_group_and_paid_capacity_without_state(self):
        keys = ("tenant_id", "subscription_id", "resource_group_name", "location", "capacity_id")
        self.file.write_text(json.dumps({key: self.settings[key] for key in keys}))
        client = Mock()
        capacity = {"id": self.settings["capacity_id"], "state": "Active", "sku": "F64", "region": "Australia East"}
        client.list_all.return_value = [capacity]
        with patch.object(infra.bootstrap, "FabricClient", return_value=client), patch.object(infra, "terraform") as tf:
            with patch.object(infra, "az_read", side_effect=[self.account, self.group, []]) as read:
                infra.main(["verify"] + self.args)
                self.assertEqual([call.args[:2] for call in read.call_args_list],
                                 [("account", "show"), ("group", "show"), ("resource", "list")])
            client.list_all.assert_called_once_with("/capacities")
            self.assertIn("SKU F64, region Australia East", self.output.getvalue())
            with patch.object(infra, "az_read", side_effect=[self.account, self.group, ["unexpected"]]), \
                    self.assertRaisesRegex(infra.Error, "inventory"):
                infra.main(["verify"] + self.args)
            client.mutate.assert_not_called()
            tf.assert_not_called()

    def test_active_trial_and_unverified_capacities_stop_before_workspace_discovery_or_creation(self):
        capacity = {"id": self.settings["capacity_id"], "state": "Active", "region": "Australia East"}
        for override in ({"sku": "FT1"}, {"sku": "F3"}, {"sku": "P6"}, {"sku": "A4"}, {},
                         {"sku": None}, {"sku": {"name": "F64"}}, {"sku": "F64", "state": "Paused"},
                         {"sku": "F64", "id": uid()}, {"sku": "P1", "region": ""}):
            with self.subTest(override=override), patch.object(infra.bootstrap, "FabricClient") as factory, \
                    patch.object(infra.bootstrap, "bootstrap") as create:
                client = factory.return_value
                client.list_all.return_value = [dict(capacity, **override)]
                with self.assertRaises(infra.Error):
                    infra.fabric_target(self.settings, create=True)
                client.list_all.assert_called_once_with("/capacities")
                client.request.assert_not_called()
                client.mutate.assert_not_called()
                create.assert_not_called()

    def test_fabric_reuse_is_read_only_and_parent_checked(self):
        client = Mock()
        workspace, house, db = self.settings["workspace_id"], uid(), uid()
        base = "/workspaces/" + workspace
        client.list_all.side_effect = {
            "/capacities": [{"id": self.settings["capacity_id"], "state": "Active", "sku": "F64", "region": "Australia East"}],
            "/workspaces": [{"id": workspace, "displayName": "AIops Workspace"}],
            base + "/eventhouses": [{"id": house, "displayName": "AIops"}],
            base + "/kqlDatabases": [{"id": db, "displayName": "AIops"}],
        }.__getitem__
        props = dict(parentEventhouseItemId=house, queryServiceUri="https://example.kusto.fabric.microsoft.com")
        client.request.side_effect = lambda method, path: (200, {}, {
            base: {"capacityId": self.settings["capacity_id"]}, base + "/kqlDatabases/" + db: {"properties": props}
        }[path])
        with patch.object(infra.bootstrap, "FabricClient", return_value=client):
            self.assertEqual(infra.fabric_target(self.settings, create=True), props["queryServiceUri"])
            props["parentEventhouseItemId"] = uid()
            with self.assertRaisesRegex(infra.Error, "Eventhouse"):
                infra.fabric_target(self.settings, create=True)
            client.mutate.assert_not_called()
            client.execute_schema_commands.assert_not_called()

    def test_fabric_missing_workspace_is_not_permission_to_create(self):
        client = Mock()
        client.list_all.side_effect = lambda path: (
            [{"id": self.settings["capacity_id"], "state": "Active", "sku": "P1", "region": "Australia East"}]
            if path == "/capacities" else [])
        with patch.object(infra.bootstrap, "FabricClient", return_value=client), \
                patch.object(infra.bootstrap, "bootstrap", return_value={"workspaceId": uid(), "queryServiceUri": "uri"}) as create:
            with self.assertRaisesRegex(infra.Error, "not visible"):
                infra.fabric_target(dict(self.settings, create_workspace=True), create=True)
            create.assert_not_called()
            self.settings.pop("workspace_id")
            infra.fabric_target(dict(self.settings, create_workspace=True), preview=True)
            self.assertIn("create AIops Workspace", self.output.getvalue())
            self.assertIn("SKU P1, region Australia East", self.output.getvalue())
            create.assert_not_called()
            infra.fabric_target(dict(self.settings, create_workspace=True), create=True)
            args = create.call_args.args[1]
            self.assertEqual((args.workspace_name, args.eventhouse_name, args.database_name),
                             ("AIops Workspace", "AIops", "AIops"))
            self.assertFalse(args.update_schema or args.grafana_principal_id)

    def test_grant_is_print_only_and_runtime_uses_discovered_database(self):
        client_id = uid()
        uri = "https://example.kusto.fabric.microsoft.com"
        settings = self.runtime_settings()
        self.file.write_text(json.dumps(settings))
        with patch.object(infra, "verify_target") as verify, patch.object(infra, "check_backend"), \
                patch.object(infra, "foundation", return_value=client_id), \
                patch.object(infra, "fabric_target", return_value=uri) as target, patch.object(infra, "run_plan") as plan:
            infra.main(["grant"] + self.args)
            plan.assert_not_called()
            self.assertIn(f".add database ['AIops'] ingestors ('aadapp={client_id};{self.settings['tenant_id']}')",
                          self.output.getvalue())
            infra.main(["plan-runtime", "--grant-verified"] + self.args)
            self.assertEqual(verify.call_count, 2)
            self.assertTrue(all(not call.kwargs["create"] for call in target.call_args_list))
            folder, phase, values, digest = plan.call_args.args
            self.assertEqual((folder, phase, digest), (self.folder, "runtime", None))
            self.assertEqual((values["kusto_database"], values["kusto_cluster_uri"]), ("AIops", uri))
            self.assertEqual(plan.call_args.kwargs["collector_sha256"], settings["collector_config_sha256"])

    def test_saved_runtime_plan_binds_the_actual_collector_environment_before_apply(self):
        settings = self.runtime_settings()
        self.file.write_text(json.dumps(settings))
        uri = "https://example.kusto.fabric.microsoft.com"
        values = dict(infra.inputs(settings, True), kusto_cluster_uri=uri)
        config = {"name": "OTEL_CONFIG", "value": self.yaml.decode()}
        container = {"name": "collector", "env": [config, {"name": "AZURE_CLIENT_ID", "value": None}]}
        after = {"name": "prod-ca-aiops", "template": [{"container": [container]}]}
        change = {"actions": ["create"], "after": after,
                  "after_unknown": {"template": [{"container": [{"env": [{}, {"value": True}]}]}]}}
        app = {"address": "module.collector[0].azurerm_container_app.collector",
               "mode": "managed", "type": "azurerm_container_app", "change": change}
        plan = dict(variables={k: {"value": v} for k, v in values.items()}, applyable=True, resource_changes=[app])
        path = self.folder / "runtime.tfplan"
        path.write_bytes(b"saved runtime plan")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        args = ["apply-runtime", "--grant-verified", "--approve", "--reviewed-sha256", digest] + self.args
        with patch.object(infra, "verify_target"), patch.object(infra, "check_backend"), \
                patch.object(infra, "foundation", return_value=uid()), patch.object(infra, "fabric_target", return_value=uri), \
                patch.object(infra, "terraform", return_value=plan) as tf:
            for apps in ([], [app, app], [dict(app, address="azurerm_container_app.other")],
                         [dict(app, change=dict(change, after=None))],
                         [dict(app, change=dict(change, after=dict(after, name="other")))],
                         [dict(app, change=dict(change, after_unknown={"template": True}))],
                         [dict(app, change=dict(change, after_unknown={
                             "template": [{"container": [{"env": [{"value": True}, {}]}]}]}))]):
                plan["resource_changes"] = apps
                with self.assertRaises(infra.Error):
                    infra.main(args)
            plan["resource_changes"] = [app]
            mask = change.pop("after_unknown")
            for containers in ([], [container, container], [dict(container, name="other")],
                               [dict(container, env=[])], [dict(container, env=[config, config])],
                               [dict(container, env=[dict(config, secret_name="reference")])],
                               [dict(container, env=[dict(config, value=None)])],
                               [dict(container, env=[dict(config, value=config["value"] + "private-plan-marker")])]):
                change["after"] = dict(after, template=[{"container": containers}])
                with self.assertRaises(infra.Error) as failure:
                    infra.main(args)
                self.assertNotIn("private-plan-marker", str(failure.exception))
            self.assertTrue(all(call.args[1] == "show" for call in tf.call_args_list))
            change["after"] = after
            change["after_unknown"] = mask
            infra.main(args)
            self.assertEqual(tf.call_args.args[1:], ("apply", "-input=false", str(path)))
            self.assertNotIn("approved-api", self.output.getvalue())
            self.assertNotIn("private-plan-marker", self.output.getvalue())

    def test_planning_rejects_wrong_saved_bytes_without_forwarding_terraform_output(self):
        settings = self.runtime_settings()
        values = infra.inputs(settings, True)
        env = [{"name": "OTEL_CONFIG", "value": self.yaml.decode().replace("approved-api", "private-plan-marker")}]
        after = {"name": "prod-ca-aiops", "template": [{"container": [{"name": "collector", "env": env}]}]}
        app = {"address": "module.collector[0].azurerm_container_app.collector", "mode": "managed",
               "type": "azurerm_container_app", "change": {"actions": ["update"], "after": after}}
        plan = dict(variables={k: {"value": v} for k, v in values.items()}, resource_changes=[app])

        def run(command, **options):
            self.assertEqual(options["stderr"], infra.subprocess.DEVNULL)
            if command[1] == "plan":
                self.assertEqual(options["stdout"], infra.subprocess.DEVNULL)
                (self.folder / "runtime.tfplan").write_bytes(b"saved plan")
            else:
                self.assertEqual(command[1], "show")
                self.assertEqual(options["stdout"], infra.subprocess.PIPE)
                return Mock(stdout=json.dumps(plan))

        with patch.object(infra.shutil, "which", return_value="terraform"), \
                patch.object(infra.subprocess, "run", side_effect=run), self.assertRaisesRegex(infra.Error, "OTEL_CONFIG"):
            infra.run_plan(self.folder, "runtime", values, None, collector_sha256=settings["collector_config_sha256"])
        self.assertNotIn("private-plan-marker", self.output.getvalue())
        self.assertNotIn("Saved plan SHA-256", self.output.getvalue())

    def test_only_reviewed_non_destructive_saved_plan_can_apply(self):
        path = self.folder / "foundation.tfplan"
        values = infra.inputs(self.settings, False)
        change = {"type": "azurerm_log_analytics_workspace", "mode": "managed", "change": {"actions": ["create"]}}
        plan = dict(variables={k: {"value": v} for k, v in values.items()}, applyable=True, resource_changes=[change])
        calls = []

        def terraform(folder, command, *args, **kwargs):
            calls.append(command)
            if command == "plan":
                self.assertEqual(json.loads(Path(args[1].removeprefix("-var-file=")).read_text()), values)
                path.write_bytes(b"test saved plan")
            elif command == "show":
                return plan
            elif command == "apply":
                self.assertEqual(args, ("-input=false", str(path)))

        with patch.object(infra, "terraform", side_effect=terraform):
            infra.run_plan(self.folder, "foundation", values, None)
            self.assertEqual(calls, ["plan", "show"])
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertIn(digest, self.output.getvalue())
            with self.assertRaisesRegex(infra.Error, "SHA-256"):
                infra.run_plan(self.folder, "foundation", values, "0" * 64)
            with self.assertRaisesRegex(infra.Error, "mismatch"):
                infra.run_plan(self.folder, "foundation", dict(values, subscription_id=uid()), digest)
            for actions in (["delete"], ["create", "delete"], ["delete", "create"], ["forget"]):
                change["change"]["actions"] = actions
                with self.assertRaises(infra.Error):
                    infra.run_plan(self.folder, "foundation", values, digest)
            self.assertNotIn("apply", calls)
            change["change"]["actions"] = ["create"]
            change["type"] = "azurerm_container_app_job"
            with self.assertRaisesRegex(infra.Error, "out-of-scope"):
                infra.run_plan(self.folder, "foundation", values, digest)
            change["type"] = "azurerm_log_analytics_workspace"
            infra.run_plan(self.folder, "foundation", values, digest)
            self.assertEqual(calls[-2:], ["show", "apply"])
            self.assertEqual(calls.count("plan"), 1)
