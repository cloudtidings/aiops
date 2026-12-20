import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AIOPS_YML = ROOT / 'apps/rti-aiops/rayfin/rayfin.yml'
ONCALL_YML = ROOT / 'apps/rti-oncall/rayfin/rayfin.yml'
DOCS = (ROOT / 'docs/mock-apps.md', ROOT / 'docs/sre-agent.md')


def top_level(path, key):
    match = re.search(rf'^{key}:\s*(\S.*?)\s*$', path.read_text(encoding='utf-8'), re.MULTILINE)
    return match.group(1) if match else None


class RtiAiopsDeployIdentityTests(unittest.TestCase):
    def test_aiops_deploys_as_its_own_item_and_never_as_the_on_call_app(self):
        self.assertEqual(top_level(AIOPS_YML, 'id'), 'rti-aiops-app')
        self.assertNotEqual(top_level(AIOPS_YML, 'id'), top_level(ONCALL_YML, 'id'))

    def test_no_hosted_origin_is_committed_for_aiops(self):
        text = AIOPS_YML.read_text(encoding='utf-8')
        uncommented = '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('#'))
        self.assertNotIn('fabricapps.net', uncommented)
        uris = re.findall(r'^\s*-\s*(https?://\S+)\s*$', uncommented, re.MULTILINE)
        self.assertTrue(uris)
        for uri in uris:
            self.assertRegex(uri, r'^http://(localhost|127\.0\.0\.1):\d+$')
        oncall_hosted = set(re.findall(r'https://\S+\.fabricapps\.net', ONCALL_YML.read_text(encoding='utf-8')))
        for origin in oncall_hosted:
            self.assertNotIn(origin, text)

    def test_every_documented_aiops_up_command_names_the_item(self):
        commands = []
        for doc in DOCS:
            for line in doc.read_text(encoding='utf-8').splitlines():
                if re.search(r'rayfin-cli(@[\d.]+)? up(?! (functions|staticapp) )', line) and 'workspace-id' in line:
                    commands.append((doc.name, line.strip()))
        self.assertTrue(commands)
        mock_apps = [line for name, line in commands if name == 'mock-apps.md']
        aiops = [line for line in mock_apps if '@2.1.0' in line]
        self.assertGreaterEqual(len(aiops), 2)
        for line in aiops:
            self.assertIn('--item-name rti-aiops-app', line)

    def test_aiops_packages_do_not_share_the_on_call_package_name(self):
        import json
        name = lambda app: json.loads((ROOT / f'apps/{app}/packages/frontend/package.json').read_text(encoding='utf-8'))['name']
        self.assertEqual(name('rti-aiops'), '@rti-mock/rti-aiops-frontend')
        self.assertNotEqual(name('rti-aiops'), name('rti-oncall'))



if __name__ == '__main__':
    unittest.main()
