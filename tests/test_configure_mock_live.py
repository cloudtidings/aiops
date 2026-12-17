import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "configure_mock_live", Path(__file__).resolve().parents[1] / "scripts/configure-mock-live.py",
)
configure = importlib.util.module_from_spec(SPEC)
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
            with self.assertRaisesRegex(ValueError, "datadog-mock has no Rayfin deployment metadata") as caught:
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
            for app in configure.APPS:
                path = root / "apps" / app / "rayfin/.deployments.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({
                    "active": "demo",
                    "deployments": {"demo": {"hostingUrl": f"https://{app}.webapp.fabricapps.net"}},
                }))
            self.assertEqual(configure.redirect_uris(root, "/auth-redirect.html"),
                             [f"https://{app}.webapp.fabricapps.net/auth-redirect.html" for app in configure.APPS])

    def test_callback_rejects_an_external_or_fragmented_location(self):
        for value in ("https://example.test", "/callback#token", "/callback?token=example"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                configure.redirect_uris(Path("/nonexistent"), value)
