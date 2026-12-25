import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "configure_mock_live", Path(__file__).resolve().parents[1] / "scripts/configure-mock-live.py",
)
configure = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", [str(Path(SPEC.origin).parent), *sys.path]):
    SPEC.loader.exec_module(configure)


class MockLiveConfigTests(unittest.TestCase):
    def test_azure_uses_resolved_cli_executable(self):
        executable = r"C:\Program Files\Azure\az.cmd"
        with patch.object(configure.shutil, "which", return_value=executable), patch.object(
            configure.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout='{"state":"Enabled"}'),
        ) as run:
            self.assertEqual(configure.azure("account", "show"), {"state": "Enabled"})
        self.assertEqual(run.call_args.args[0], [
            executable, "account", "show", "--output", "json", "--only-show-errors",
        ])

    def test_missing_cli_provides_installation_guidance(self):
        with patch.object(configure.shutil, "which", return_value=None), patch.object(
            configure.subprocess, "run",
        ) as run:
            with self.assertRaisesRegex(ValueError, "Azure CLI was not found on PATH"):
                configure.azure("account", "show")
        run.assert_not_called()

    def test_missing_deployment_provides_first_deploy_guidance(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "rti-oncall has no Rayfin deployment metadata") as caught:
                configure.redirect_uris(Path(directory), "/auth-redirect.html")
        self.assertIn("up --workspace-id", str(caught.exception))
        self.assertIn("redeploy", str(caught.exception))
        self.assertIn("localhost", str(caught.exception))

    def test_environment_update_preserves_rayfin_and_replaces_old_values(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".env.local"
            env.write_text("# Fabric settings\nVITE_RAYFIN_API_URL=https://example.test\nVITE_TELEMETRY_MODE=snapshot\nVITE_TELEMETRY_MODE=snapshot\n")
            configure.update_env(env, {"VITE_TELEMETRY_MODE": "live", "VITE_KUSTO_DATABASE": "observability"})
            self.assertEqual(env.read_text(), "# Fabric settings\nVITE_RAYFIN_API_URL=https://example.test\nVITE_TELEMETRY_MODE=live\nVITE_KUSTO_DATABASE=observability\n")

    def test_redirects_use_the_active_deployed_apps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for app in ("rti-oncall", "rti-aiops"):
                path = root / "apps" / app / "rayfin/.deployments.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({
                    "active": "demo",
                    "deployments": {"demo": {"hostingUrl": f"https://{app}.webapp.fabricapps.net"}},
                }))
            self.assertEqual(configure.redirect_uris(root, "/auth-redirect.html"),
                             ["https://rti-oncall.webapp.fabricapps.net/auth-redirect.html"])
            self.assertEqual(configure.redirect_uris(root, "/auth-redirect.html", ["rti-oncall", "rti-aiops"]), [
                "https://rti-oncall.webapp.fabricapps.net/auth-redirect.html",
                "https://rti-aiops.webapp.fabricapps.net/auth-redirect.html",
            ])

    def test_callback_rejects_an_external_or_fragmented_location(self):
        for value in ("https://example.test", "/callback#token", "/callback?token=example"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                configure.redirect_uris(Path("/nonexistent"), value)

    def test_invalid_eventhouse_is_rejected_before_registration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "output/fabric.local.json"
            target.parent.mkdir()
            for uri, database, expected in (("https://ingest-demo.z1.kusto.fabric.microsoft.com", "demo", "query URI"),
                                            ("https://demo.z1.kusto.fabric.microsoft.com", "", "database name"),
                                            ("https://demo.z1.kusto.fabric.microsoft.com", "demo\nEXTRA=value", "database name")):
                target.write_text(json.dumps({"queryServiceUri": uri, "databaseName": database}))
                with self.subTest(database=database), patch.object(configure, "ROOT", root), \
                        patch.object(configure, "redirect_uris", return_value=[]), patch.object(configure, "azure") as azure, \
                        self.assertRaisesRegex(configure.bootstrap.FabricError, expected):
                    configure.configure(SimpleNamespace(apps=["rti-aiops"], callback_path="/auth-redirect.html"))
                azure.assert_not_called()

    def test_source_selection_only_changes_aiops_in_both_live_build_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            apps = ["rti-oncall", "rti-aiops"]
            for name in apps:
                (root / "apps" / name / "packages/frontend").mkdir(parents=True)
            target = root / "output/fabric.local.json"
            target.parent.mkdir()
            target.write_text(json.dumps({"queryServiceUri": "https://demo.kusto.fabric.microsoft.com",
                                          "databaseName": "observability"}))
            for sources in ("combined", "otel"):
                with patch.object(configure, "ROOT", root), patch.object(configure, "redirect_uris", return_value=[]), \
                        patch.object(configure, "azure", side_effect=[
                            {"tenantId": "test-tenant"},
                            [{"appId": "kusto", "oauth2PermissionScopes": [{
                                "value": "user_impersonation", "isEnabled": True, "type": "User", "id": "scope"}]}],
                            [], {"appId": "public-client"},
                        ]):
                    configure.configure(SimpleNamespace(apps=apps, callback_path="/auth-redirect.html",
                                                        aiops_sources=sources))
                for filename in (".env.local", ".env.production.local"):
                    aiops = (root / "apps/rti-aiops/packages/frontend" / filename).read_text()
                    oncall = (root / "apps/rti-oncall/packages/frontend" / filename).read_text()
                    self.assertEqual(aiops.count("VITE_AIOPS_SOURCES="), 1)
                    self.assertIn(f"VITE_AIOPS_SOURCES={sources}", aiops)
                    self.assertNotIn("VITE_AIOPS_SOURCES", oncall)

    def test_standalone_configuration_only_updates_the_selected_app(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            deployment = root / "apps/rti-aiops/rayfin/.deployments.json"
            deployment.parent.mkdir(parents=True)
            deployment.write_text(json.dumps({
                "active": "demo", "deployments": {"demo": {
                    "hostingUrl": "https://standalone.webapp.fabricapps.net",
                }},
            }))
            env = root / "apps/rti-aiops/packages/frontend/.env.local"
            env.parent.mkdir(parents=True)
            env.write_text("VITE_RAYFIN_API_URL=https://existing.test\n")
            target = root / "output/fabric.local.json"
            target.parent.mkdir()
            target.write_text(json.dumps({
                "queryServiceUri": "https://demo.z1.kusto.fabric.microsoft.com",
                "databaseName": "observability",
            }))
            responses = [
                {"tenantId": "test-tenant"},
                [{"appId": "kusto-resource", "oauth2PermissionScopes": [{
                    "value": "user_impersonation", "isEnabled": True, "type": "User", "id": "scope",
                }]}],
                [{"id": "existing-registration", "appId": "public-client",
                  "signInAudience": "AzureADMyOrg",
                  "spa": {"redirectUris": ["https://other.webapp.fabricapps.net/auth-redirect.html"]}}],
                None,
            ]
            with patch.object(configure, "ROOT", root), patch.object(
                configure, "azure", side_effect=responses,
            ) as azure:
                configure.configure(SimpleNamespace(
                    apps=["rti-aiops"], callback_path="/auth-redirect.html",
                ))
            values = env.read_text()
            self.assertIn("VITE_RAYFIN_API_URL=https://existing.test", values)
            self.assertIn("VITE_ENTRA_CLIENT_ID=public-client", values)
            self.assertIn("VITE_TELEMETRY_MODE=live", values)
            production_env = env.with_name(".env.production.local")
            env.write_text("VITE_RAYFIN_API_URL=https://regenerated.test\n")
            self.assertIn("VITE_ENTRA_CLIENT_ID=public-client", production_env.read_text())
            self.assertIn("VITE_KUSTO_DATABASE=observability", production_env.read_text())
            self.assertNotIn("VITE_RAYFIN_API_URL", production_env.read_text())
            self.assertFalse((root / "apps/rti-oncall").exists())
            request = azure.call_args.args
            body = json.loads(request[request.index("--body") + 1])
            self.assertEqual(body["spa"]["redirectUris"], [
                "https://other.webapp.fabricapps.net/auth-redirect.html",
                "https://standalone.webapp.fabricapps.net/auth-redirect.html",
            ])
