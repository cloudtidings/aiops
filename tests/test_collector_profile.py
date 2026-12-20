"""Offline tests for the production collector profile renderer and its collector-only AKS path."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "k8s/aiops-collector"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


profile = load("collector_profile", ROOT / "scripts/render-collector-profile.py")
POLICY = {"environment": "prod", "services": ["orders-api", "payments-worker"]}


class RendererTests(unittest.TestCase):
    def test_profiles_replace_only_demo_admission_and_keep_platform_contracts(self):
        for platform, base in profile.BASES.items():
            with self.subTest(platform=platform):
                source = (ROOT / base).read_text(encoding="utf-8")
                text = profile.render(platform, POLICY)
                rendered, original = profile.sections(text), profile.sections(source)
                for name in ("extensions", "receivers", "exporters"):
                    self.assertEqual(rendered[name], original[name])
                self.assertNotIn("filter/synthetic", text)
                self.assertNotIn("transform/demo", text)
                self.assertEqual(text.count("processors: " + profile.PIPELINE[platform]), 2)
                self.assertIn("processors: [memory_limiter, filter/self, transform/self", text)
                self.assertIn(f'set(resource.attributes["aiops.collector"], "{platform}")', text)
                self.assertIn(profile.AUTH[platform], text)
                self.assertIn('set(body, "[body removed by collector policy]") where body != nil', text)
                self.assertIn('set(status.message, "")', text)
                self.assertIn("spanevent:\n        - 'true'", text)
                self.assertIn('IsMatch(name, "^otelcol_")', text)
                self.assertIn('resource.attributes["demo.synthetic"] != nil', text)
                self.assertIn('resource.attributes["deployment.environment.name"] != "prod"', text)
                self.assertIn('resource.attributes["service.name"] != "orders-api" and '
                              'resource.attributes["service.name"] != "payments-worker"', text)
                self.assertEqual("k8s.cluster.name" in text, platform == "aks")
                self.assertEqual(profile.entries(rendered["processors"])["filter/self"],
                                 profile.entries(original["processors"])["filter/self"])

    def test_no_production_trace_pipeline_can_bypass_the_link_guard(self):
        for platform in profile.BASES:
            with self.subTest(platform=platform):
                rendered = profile.render(platform, POLICY)
                self.assertIn('Len(links) > 0 or trace_state != ""', rendered)
                unguarded = rendered.replace("transform/production, filter/link_guard, batch",
                                             "transform/production, batch")
                with self.assertRaises(profile.ProfileError):
                    profile.check(platform, unguarded)

    def test_mask_mode_and_reviewed_opt_ins_are_explicit(self):
        text = profile.render("container-apps", dict(POLICY, log_body="mask", span_attributes=["messaging.destination.name"]))
        self.assertNotIn("[body removed by collector policy]", text)
        self.assertIn("{credential}", text)
        self.assertIn("Len(body) > 2048", text)
        self.assertIn('"messaging.destination.name"]', text)

    def test_output_is_deterministic_and_records_inputs(self):
        first = profile.render("aks", POLICY)
        second = profile.render("aks", dict(POLICY, services=list(reversed(POLICY["services"]))))
        self.assertEqual(first, second)
        self.assertRegex(first, r"Base k8s/otel-demo/files/collector\.yaml sha256:[0-9a-f]{64}")

    def test_rejects_unsafe_or_ambiguous_policies(self):
        cases = [
            {"environment": "prod"},
            dict(POLICY, environment="demo"),
            dict(POLICY, environment="Prod"),
            dict(POLICY, services=[]),
            dict(POLICY, services=["orders-api", "orders-api"]),
            dict(POLICY, services=["otel-collector"]),
            dict(POLICY, services=['bad" or true']),
            dict(POLICY, services=["x"] * 201),
            dict(POLICY, log_body="keep"),
            dict(POLICY, extra=True),
            *(dict(POLICY, **{field: [key]}) for field, key in (
                ("span_attributes", "url.full"), ("span_attributes", "db.query.text"),
                ("log_attributes", "enduser.id"), ("log_attributes", "exception.message"),
                ("span_attributes", "http.request.header.authorization"), ("metric_attributes", "user_agent.original"),
                ("resource_attributes", "aiops.collector"), ("resource_attributes", "demo.synthetic"),
                ("resource_attributes", "Service.Name"))),
        ]
        for policy in cases:
            with self.subTest(policy=policy), self.assertRaises(profile.ProfileError):
                profile.render("aks", policy)

    def test_refuses_changed_base_instead_of_guessing(self):
        source = (ROOT / profile.BASES["container-apps"]).read_text(encoding="utf-8")
        changed = [
            source.replace("  batch:\n", "  attributes/extra:\n    actions: []\n  batch:\n"),
            source.replace("filter/synthetic, transform/demo, batch]", "transform/demo, batch]", 1),
            source.replace("\nservice:\n", "\nconnectors: {}\n\nservice:\n"),
        ]
        for text in changed:
            with self.subTest(), self.assertRaises(profile.ProfileError):
                profile.render("container-apps", POLICY, text)

    def test_cli_requires_private_local_files(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            policy = folder / "policy.local.json"
            policy.write_text(json.dumps(POLICY), encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                profile.main(["--platform", "aks", "--policy", str(policy), "--output", str(folder / "out.yaml")])
            output = folder / "collector-aks.local.yaml"
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                profile.main(["--platform", "aks", "--policy", str(policy), "--output", str(output)])
            self.assertEqual(output.read_text(encoding="utf-8"), profile.render("aks", POLICY))
            self.assertIn("output sha256:", stdout.getvalue())


class IntegrationTests(unittest.TestCase):
    def test_rendered_container_apps_profile_passes_the_offline_driver_preview(self):
        infra = load("aiops_infra", ROOT / "scripts/aiops-infra.py")
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            config = folder / "collector-container-apps.local.yaml"
            policy = folder / "collector-policy.local.json"
            policy.write_text(json.dumps(POLICY), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as rendered:
                profile.main(["--platform", "container-apps", "--policy", str(policy), "--output", str(config)])
            digest = rendered.getvalue().strip().split("output sha256:")[-1]
            settings = dict(tenant_id=str(uuid.uuid4()), subscription_id=str(uuid.uuid4()),
                            resource_group_name="rg-aiops", location="australiaeast", state_resource_group="state",
                            state_storage_account="teststate", state_container="tfstate", capacity_id=str(uuid.uuid4()),
                            workspace_id=str(uuid.uuid4()), aks_admin_principal_id=str(uuid.uuid4()),
                            aks_admin_principal_type="Group", collector_config_path=str(config),
                            collector_policy_path=str(policy), collector_config_sha256=digest)
            file = folder / "production.local.json"
            file.write_text(json.dumps(settings), encoding="utf-8")
            with patch.object(infra.subprocess, "run", side_effect=AssertionError("unexpected tool")), \
                    patch.object(infra.bootstrap, "FabricClient", side_effect=AssertionError("unexpected Fabric")), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout:
                infra.main(["preview", "--settings", str(file)])
            self.assertIn("OFFLINE PLAN", stdout.getvalue())
            self.assertEqual(infra.inputs(settings, True)["aiops"]["collector_config_path"], str(config))
            with self.assertRaises(infra.Error):
                infra.inputs(dict(settings, collector_config_path=str(ROOT / "collector/cloud.yaml")), True)

    def test_chart_matches_the_production_federated_subject_and_renderer(self):
        subject = (ROOT / "infra/terraform/modules/aks/main.tf").read_text(encoding="utf-8")
        self.assertRegex(subject, r'\bworkload_namespace\s*=\s*var\.production == null \? [^\n]+ : "aiops"\n')
        self.assertRegex(subject, r'\bcollector_service_account\s*=\s*"otel-collector"\n')
        schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
        identity = schema["properties"]["workloadIdentity"]["properties"]
        self.assertEqual((identity["namespace"]["const"], identity["serviceAccountName"]["const"]), ("aiops", "otel-collector"))
        self.assertIn("  name: aiops\n", (ROOT / "k8s/aiops-namespace.yaml").read_text(encoding="utf-8"))
        helpers = (CHART / "templates/_helpers.tpl").read_text(encoding="utf-8")
        rendered = profile.render("aks", POLICY)
        required = re.search(r'range list (.*) }}\n{{- if not', helpers).group(1)
        for needle in re.findall(r'"((?:[^"\\]|\\.)*)"', required):
            self.assertIn(needle.replace('\\"', '"'), rendered)
        self.assertEqual(sorted(path.name for path in (CHART / "templates").iterdir()),
                         ["NOTES.txt", "_helpers.tpl", "collector.yaml", "networkpolicies.yaml"])
        templates = (CHART / "templates/collector.yaml").read_text(encoding="utf-8")
        self.assertIn("type: ClusterIP", templates)
        self.assertNotIn("kind: Role", templates)
        policies = (CHART / "templates/networkpolicies.yaml").read_text(encoding="utf-8")
        self.assertIn('policyTypes: ["Ingress", "Egress"]', policies)
        outputs = (ROOT / "infra/terraform/aiops.tf").read_text(encoding="utf-8")
        self.assertIn('output "aiops_collector_helm_values"', outputs)


if __name__ == "__main__":
    unittest.main()
