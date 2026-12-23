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

    def test_documented_up_commands_target_the_item_for_the_app_directory(self):
        commands = {'rti-oncall': [], 'rti-aiops': []}
        for doc in DOCS:
            app = None
            for line in doc.read_text(encoding='utf-8').splitlines():
                if line.lstrip().startswith('```'):
                    app = None
                directory = re.match(r'\s*cd (?:apps[/\\])?(rti-[\w-]+)(?:\s|$)', line)
                if directory:
                    app = directory.group(1)
                if re.search(r'rayfin-cli(?:@[\d.]+)? up\b', line) and '--workspace-id' in line:
                    self.assertIn(app, commands, f'{doc.name}: {line}')
                    commands[app].append(line)
        for app, config in (('rti-oncall', ONCALL_YML), ('rti-aiops', AIOPS_YML)):
            item = top_level(config, 'id')
            self.assertGreaterEqual(len(commands[app]), 2, app)
            for line in commands[app]:
                self.assertRegex(line, rf'--item-name {item}(?:\s|$)')

    def test_aiops_packages_do_not_share_the_on_call_package_name(self):
        import json
        name = lambda app: json.loads((ROOT / f'apps/{app}/packages/frontend/package.json').read_text(encoding='utf-8'))['name']
        self.assertEqual(name('rti-aiops'), '@rti-mock/rti-aiops-frontend')
        self.assertNotEqual(name('rti-aiops'), name('rti-oncall'))



if __name__ == '__main__':
    unittest.main()
