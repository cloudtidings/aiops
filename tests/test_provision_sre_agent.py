import contextlib
import importlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'scripts'), *sys.path]):
    azure = importlib.import_module('azure_deployment')
    p = azure.load_script('provision-sre-agent')

SUB = '11111111-1111-1111-1111-111111111111'
TENANT = '22222222-2222-2222-2222-222222222222'
PRINCIPAL = '33333333-3333-3333-3333-333333333333'
CLIENT = '44444444-4444-4444-4444-444444444444'
USER = '55555555-5555-5555-5555-555555555555'
ADMIN_ROLE = 'e79298df-d852-4c6d-84f9-5d13249d1e55'
GROUP = f'/subscriptions/{SUB}/resourceGroups/rg-aiops'
AGENT = GROUP + '/providers/Microsoft.App/agents/sre-aiops'
IDENTITY = GROUP + '/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-sre-aiops-reader'
ADMIN_GRANT = {'scope': AGENT, 'principalId': USER, 'roleDefinitionId': f'/subscriptions/{SUB}/providers/Microsoft.Authorization/roleDefinitions/{ADMIN_ROLE}'}
BASE = ['--subscription-id', SUB]
# Property names of Microsoft.App/agents@2026-07-01 AgentProperties, from the Learn template reference.
SCHEMA_PROPERTIES = {'actionConfiguration', 'agentIdentity', 'defaultModel', 'incidentManagementConfiguration',
                     'knowledgeGraphConfiguration', 'logConfiguration', 'sandboxConfiguration', 'upgradeChannel', 'vnetConfiguration'}


def run(*argv, runner=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = p.main(list(argv), runner=runner)
        except SystemExit as exc:
            code = exc.code
        except p.Error as exc:
            code = f'ERROR: {exc}'
    return code, out.getvalue(), err.getvalue()


class FakeAz:
    """Records every az call and answers from a small in-memory account."""

    def __init__(self, **overrides):
        self.calls = []
        self.state = {
            'subscription': SUB, 'tenant': TENANT, 'cloud': 'AzureCloud', 'group_location': 'australiaeast',
            'group_state': 'Succeeded', 'provider': 'Registered', 'agents': [], 'create_code': 0,
            'user': {'id': USER, 'userPrincipalName': 'creator@example.test'}, 'admin_grants': [],
            'agent': {'id': AGENT, 'systemData': {'createdByType': 'User', 'createdBy': 'Creator@example.test'},
                      'tags': dict(p.MANAGED_TAG),
                      'properties': {'provisioningState': 'Succeeded', 'runningState': 'Running', 'powerState': 'Running',
                                     'actionConfiguration': {'mode': 'Review', 'accessLevel': 'Low', 'identity': IDENTITY},
                                     'knowledgeGraphConfiguration': {'identity': IDENTITY, 'managedResources': [GROUP]}},
                      'identity': {'userAssignedIdentities': {IDENTITY: {}}}},
            'roles': [role for role, _ in p.ROLES], 'identity_tags': dict(p.MANAGED_TAG),
        }
        self.state.update(overrides)

    def writes(self):
        return [call for call in self.calls if call[:3] in (['deployment', 'group', 'create'], ['role', 'assignment', 'create'], ['role', 'assignment', 'delete'])
                or call[:2] in (['resource', 'delete'], ['identity', 'delete'])]

    def __call__(self, argv):
        self.calls.append(list(argv))
        s = self.state
        head = argv[:2]
        if head == ['account', 'show']:
            return 0, json.dumps({'id': s['subscription'], 'tenantId': s['tenant'], 'environmentName': s['cloud'],
                                  'user': {'type': s.get('caller_type', 'servicePrincipal')}}), ''
        if head == ['group', 'show']:
            return 0, json.dumps({'location': s['group_location'], 'properties': {'provisioningState': s['group_state']}}), ''
        if head == ['provider', 'show']:
            return 0, json.dumps(s['provider']), ''
        if head == ['resource', 'list']:
            return 0, json.dumps(s['agents']), ''
        if head == ['resource', 'show']:
            return 0, json.dumps(s['agent']), ''
        if head == ['identity', 'show']:
            return 0, json.dumps({'id': IDENTITY, 'principalId': PRINCIPAL, 'clientId': s.get('identity_client_id', CLIENT),
                                  'tags': s['identity_tags']}), ''
        if argv[:3] == ['ad', 'signed-in-user', 'show']:
            return 0, json.dumps(s['user']), ''
        if argv[:3] == ['role', 'assignment', 'create']:
            if not s.get('missing_readback'):
                s['admin_grants'].append(ADMIN_GRANT)
            return 0, json.dumps(ADMIN_GRANT), ''
        if head == ['role', 'assignment'] and argv[2] == 'list':
            if '--assignee-object-id' in argv:
                if argv[argv.index('--assignee-object-id') + 1] == PRINCIPAL:
                    return 0, json.dumps([
                        {'scope': GROUP, 'principalId': PRINCIPAL, 'roleDefinitionName': name,
                         'roleDefinitionId': '/roles/' + dict(p.ROLES).get(name, 'unexpected')}
                        for name in s['roles']]), ''
                return 0, json.dumps(s['admin_grants']), ''
            return 0, json.dumps(s['roles'] if '[].roleDefinitionName' in argv else [f'/ra/{i}' for i, _ in enumerate(s['roles'])]), ''
        if argv[:3] == ['deployment', 'group', 'what-if']:
            return 0, 'Resource and property changes are indicated with these symbols', ''
        if argv[:3] == ['deployment', 'group', 'create']:
            if s['create_code']:
                return s['create_code'], '', 'ERROR: The request timed out\nsecond line'
            return 0, json.dumps({'properties': {'outputs': {'agentId': {'value': s.get('deployed_id', AGENT)}, 'identityClientId': {'value': CLIENT}}}}), ''
        return 0, '', ''


class TemplateTests(unittest.TestCase):
    def setUp(self):
        args = p.build_parser().parse_args(BASE)
        self.settings = p.Settings(args)
        self.template = p.build_template(self.settings)
        self.agent = next(r for r in self.template['resources'] if r['type'] == 'Microsoft.App/agents')

    def test_agent_is_review_low_with_a_user_assigned_identity_and_documented_properties(self):
        self.assertEqual(self.agent['apiVersion'], '2026-07-01')
        self.assertEqual(self.agent['properties']['actionConfiguration']['mode'], 'Review')
        self.assertEqual(self.agent['properties']['actionConfiguration']['accessLevel'], 'Low')
        self.assertEqual(self.agent['identity']['type'], 'UserAssigned')
        self.assertTrue(set(self.agent['properties']) <= SCHEMA_PROPERTIES)
        self.assertEqual(set(self.agent['properties']), {'actionConfiguration', 'knowledgeGraphConfiguration', 'upgradeChannel'})
        self.assertEqual(self.agent['properties']['knowledgeGraphConfiguration']['managedResources'], ['[resourceGroup().id]'])

    def test_only_the_three_read_roles_and_no_connector_trigger_or_secret(self):
        roles = [r for r in self.template['resources'] if r['type'] == 'Microsoft.Authorization/roleAssignments']
        ids = {re.search(r"'([0-9a-f-]{36})'\)\]$", r['properties']['roleDefinitionId']).group(1) for r in roles}
        self.assertEqual(ids, {role_id for _, role_id in p.ROLES})
        self.assertEqual({'acdd72a7-3385-48ef-bd42-f606fba81ae7', '43d0d8ad-25c7-4714-9337-8ba259a9fe05', '73c42c96-874c-492b-b04d-ab87d138a893'}, ids)
        text = json.dumps(self.template) + json.dumps(p.build_parameters(self.settings))
        for forbidden in ('connectors', 'triggers', 'Autonomous', 'ReadOnly', 'High', 'secret', 'password', 'connectionString', 'Contributor'):
            self.assertNotIn(forbidden, text)
        self.assertEqual({r['type'] for r in self.template['resources']},
                         {'Microsoft.ManagedIdentity/userAssignedIdentities', 'Microsoft.Authorization/roleAssignments', 'Microsoft.App/agents'})

    def test_arm_expressions_are_balanced_and_resources_are_tagged_as_managed(self):
        def walk(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield from walk(key)
                    yield from walk(item)
            elif isinstance(value, list):
                for item in value:
                    yield from walk(item)
            elif isinstance(value, str):
                yield value
        for text in walk(self.template):
            if text.startswith('['):
                self.assertTrue(text.endswith(']'), text)
                self.assertEqual(text.count('('), text.count(')'), text)
                self.assertEqual(text.count("'") % 2, 0, text)
        for resource in self.template['resources']:
            if resource['type'] != 'Microsoft.Authorization/roleAssignments':
                self.assertEqual(resource['tags'], p.MANAGED_TAG)

    def test_model_is_only_set_when_both_values_are_given(self):
        self.assertNotIn('defaultModel', self.agent['properties'])
        settings = p.Settings(p.build_parser().parse_args(BASE + ['--model-provider', 'MicrosoftFoundry', '--model-name', 'Automatic']))
        agent = next(r for r in p.build_template(settings)['resources'] if r['type'] == 'Microsoft.App/agents')
        self.assertEqual(agent['properties']['defaultModel']['provider'], "[parameters('modelProvider')]")
        self.assertEqual(p.build_parameters(settings)['parameters']['modelName']['value'], 'Automatic')
        code, _, _ = run('--model-provider', 'MicrosoftFoundry')
        self.assertIn('go together', str(code))

    def test_digest_binds_scope_names_and_content(self):
        base = p.digest(self.settings)
        self.assertEqual(base, p.digest(p.Settings(p.build_parser().parse_args(BASE))))
        for extra in (['--sre-agent', 'other-agent'], ['--resource-group', 'rg-other'], ['--upgrade-channel', 'Preview'], ['--location', 'eastus2']):
            self.assertNotEqual(base, p.digest(p.Settings(p.build_parser().parse_args(BASE + extra))), extra)
        self.assertNotEqual(base, p.digest(p.Settings(p.build_parser().parse_args(['--subscription-id', TENANT]))))


class InputTests(unittest.TestCase):
    def test_invalid_inputs_are_refused(self):
        for argv in (['--sre-agent', '1bad'], ['--sre-agent', 'bad-'], ['--sre-agent', 'a' * 33], ['--identity-name', 'x'], ['--resource-group', 'bad group'],
                     ['--location', 'Australia East'], ['--location', 'mars'], ['--subscription-id', 'not-a-guid'], ['--tenant-id', 'nope'],
                     ['--model-provider', 'x;y', '--model-name', 'z']):
            code, _, _ = run(*argv)
            self.assertIsInstance(code, str, argv)
            self.assertTrue(code.startswith('ERROR'), argv)

    def test_no_flag_can_select_autonomous_mode_or_high_access(self):
        for argv in (['--mode', 'Autonomous'], ['--access-level', 'High'], ['--run-mode', 'Autonomous']):
            code, _, err = run(*argv)
            self.assertEqual(code, 2, argv)
        self.assertEqual((p.MODE, p.ACCESS_LEVEL), ('Review', 'Low'))

    def test_unlisted_region_needs_an_explicit_flag(self):
        self.assertTrue(str(run('--location', 'westus')[0]).startswith('ERROR'))
        self.assertEqual(run('--location', 'westus', '--allow-unlisted-region')[0], 0)

    def test_stage_and_flag_combinations_are_enforced(self):
        self.assertEqual(run('--stage', 'plan', '--apply')[0], 2)
        self.assertEqual(run('--stage', 'apply')[0], 2)
        self.assertEqual(run('--stage', 'what-if')[0], 2)
        self.assertEqual(run('--stage', 'verify')[0], 2)
        self.assertEqual(run('--stage', 'plan', '--live')[0], 2)


class PlanTests(unittest.TestCase):
    def test_default_run_is_offline_and_prints_the_gates_and_digest(self):
        fake = FakeAz()
        code, out, _ = run(runner=fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls, [])
        for text in ('DRY RUN (offline)', 'mode Review', 'Template and parameters digest', 'Region:', 'Cost:', 'No connector is created here', '--approve-region'):
            self.assertIn(text, out)
        self.assertNotIn(SUB, out)

    def test_out_writes_template_and_parameters_without_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            code, out, _ = run(*BASE, '--out', folder)
            self.assertEqual(code, 0)
            template = json.loads((Path(folder) / 'sre-agent.template.json').read_text(encoding='utf-8'))
            parameters = json.loads((Path(folder) / 'sre-agent.parameters.json').read_text(encoding='utf-8'))
            self.assertEqual(template['resources'][-1]['type'], 'Microsoft.App/agents')
            self.assertEqual(parameters['parameters']['agentName']['value'], 'sre-aiops')

    def test_defaults_match_the_requested_names(self):
        settings = p.Settings(p.build_parser().parse_args([]))
        self.assertEqual((settings.group, settings.location, settings.agent), ('rg-aiops', 'australiaeast', 'sre-aiops'))


class WhatIfTests(unittest.TestCase):
    def test_what_if_is_read_only_and_runs_preflight(self):
        fake = FakeAz()
        code, out, _ = run(*BASE, '--tenant-id', TENANT, '--stage', 'what-if', '--live', runner=fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.writes(), [])
        self.assertTrue(any(call[:3] == ['deployment', 'group', 'what-if'] for call in fake.calls))
        self.assertIn('does not exist yet', out)

    def test_preflight_failures_stop_before_any_deployment_call(self):
        cases = (
            ({'subscription': TENANT}, 'subscription'),
            ({'tenant': SUB}, 'tenant'),
            ({'cloud': 'AzureUSGovernment'}, 'public cloud'),
            ({'group_location': 'westus'}, 'Not changing region'),
            ({'group_state': 'Deleting'}, 'Succeeded'),
            ({'provider': 'NotRegistered'}, 'Microsoft.App'),
            ({'agents': [{'name': 'sre-aiops', 'tags': {}}]}, 'not created by this script'),
        )
        for overrides, expected in cases:
            fake = FakeAz(**overrides)
            code, _, _ = run(*BASE, '--tenant-id', TENANT, '--stage', 'what-if', '--live', runner=fake)
            self.assertIn(expected, str(code), overrides)
            self.assertFalse(any(call[0] == 'deployment' for call in fake.calls), overrides)

    def test_adopt_allows_updating_a_foreign_agent(self):
        fake = FakeAz(agents=[{'name': 'sre-aiops', 'tags': {}}])
        self.assertEqual(run(*BASE, '--stage', 'what-if', '--live', '--adopt', runner=fake)[0], 0)

    def test_live_stages_need_a_subscription(self):
        code, _, _ = run('--stage', 'what-if', '--live', runner=FakeAz())
        self.assertIn('subscription-id', str(code))


class ApplyTests(unittest.TestCase):
    def digest(self, *extra):
        return p.digest(p.Settings(p.build_parser().parse_args(BASE + list(extra))))

    def apply(self, fake, *extra, digest=None, region='australiaeast'):
        argv = [*BASE, '--stage', 'apply', '--apply', *extra]
        if digest is not False:
            argv += ['--reviewed-sha256', digest or self.digest(*extra)]
        if region:
            argv += ['--approve-region', region]
        return run(*argv, runner=fake)

    def test_missing_or_wrong_approvals_make_no_azure_call(self):
        for kwargs in ({'digest': False}, {'digest': 'f' * 64}, {'region': None}, {'region': 'eastus2'}):
            fake = FakeAz()
            code, _, _ = self.apply(fake, **kwargs)
            self.assertTrue(str(code).startswith('ERROR'), kwargs)
            self.assertEqual(fake.calls, [], kwargs)

    def test_a_digest_for_other_inputs_is_refused(self):
        fake = FakeAz()
        code, _, _ = self.apply(fake, digest=self.digest('--sre-agent', 'another-agent'))
        self.assertIn('reviewed-sha256', str(code))
        self.assertEqual(fake.calls, [])

    def test_successful_apply_creates_once_and_prints_the_identity_client_id(self):
        fake = FakeAz()
        code, out, _ = self.apply(fake)
        self.assertEqual(code, 0)
        creates = [call for call in fake.calls if call[:3] == ['deployment', 'group', 'create']]
        self.assertEqual(len(creates), 1)
        self.assertEqual(creates[0][creates[0].index('--name') + 1], 'provision-sre-aiops')
        self.assertIn(CLIENT, out)
        self.assertIn('verify --live', out)
        self.assertEqual(fake.writes(), creates, 'A deployment service principal must not be given a portal role.')

    def test_new_agent_grants_only_the_verified_human_creator_agent_scoped_administrator(self):
        fake = FakeAz(caller_type='user')
        code, out, _ = self.apply(fake)
        self.assertEqual(code, 0, out)
        deployment, grant = fake.writes()
        self.assertEqual(deployment[:3], ['deployment', 'group', 'create'])
        self.assertEqual(grant[:3], ['role', 'assignment', 'create'])
        for key, value in (('--assignee-object-id', USER), ('--assignee-principal-type', 'User'),
                           ('--scope', AGENT), ('--role', ADMIN_ROLE), ('--subscription', SUB)):
            self.assertEqual(grant[grant.index(key) + 1], value)
        self.assertIn('SRE Agent Administrator', out)
        self.assertIn('SRE Agent Administrator', run(*BASE, '--stage', 'plan')[1])

    def test_creator_grant_is_not_duplicated_or_given_to_a_later_deployer(self):
        for overrides in ({'admin_grants': [ADMIN_GRANT]},
                          {'agents': [{'name': 'sre-aiops', 'tags': dict(p.MANAGED_TAG)}]}):
            fake = FakeAz(caller_type='user', **overrides)
            code, out, _ = self.apply(fake)
            self.assertEqual(code, 0, out)
            self.assertEqual([call[:3] for call in fake.writes()], [['deployment', 'group', 'create']])

    def test_creator_is_resolved_before_deploy_and_checked_against_the_approved_agent(self):
        for change in ({'user': {'id': 'invalid'}}, {'agents': None}):
            fake = FakeAz(caller_type='user', **change)
            with self.subTest(change=change):
                self.assertNotEqual(self.apply(fake)[0], 0)
                self.assertEqual(fake.writes(), [])
        fake = FakeAz(caller_type='user', deployed_id=AGENT + '-other')
        self.assertIn('approved agent', str(self.apply(fake)[0]))
        self.assertEqual([cmd[:3] for cmd in fake.writes()], [['deployment', 'group', 'create']])

    def test_creator_grant_fails_closed_on_conflicting_or_unverifiable_metadata(self):
        for change in ({'systemData': {}}, {'id': AGENT + '-other'},
                       {'systemData': {'createdByType': 'User', 'createdBy': 'someone-else@example.test'}},
                       {'systemData': {'createdByType': 'Application', 'createdBy': USER}}):
            fake = FakeAz(caller_type='user')
            fake.state['agent'].update(change)
            with self.subTest(change=change):
                self.assertIn('creator', str(self.apply(fake)[0]))
                self.assertFalse(any(cmd[0] == 'role' for cmd in fake.writes()))
        conditional = FakeAz(caller_type='user', admin_grants=[dict(ADMIN_GRANT, condition='restricted')])
        self.assertIn('conditional', str(self.apply(conditional)[0]))
        self.assertFalse(any(cmd[0] == 'role' for cmd in conditional.writes()))
        unconfirmed = FakeAz(caller_type='user', missing_readback=True)
        with patch('time.sleep'):
            self.assertIn('not confirmed', str(self.apply(unconfirmed)[0]))
        self.assertEqual(len([cmd for cmd in unconfirmed.writes() if cmd[0] == 'role']), 1)

    def test_ambiguous_failure_is_reported_and_never_retried(self):
        fake = FakeAz(create_code=124)
        code, _, _ = self.apply(fake)
        self.assertIn('outcome is unknown', str(code))
        self.assertIn('not retried', str(code))
        self.assertNotIn('second line', str(code))
        self.assertEqual(len([c for c in fake.calls if c[:3] == ['deployment', 'group', 'create']]), 1)


class VerifyTests(unittest.TestCase):
    def verify(self, **overrides):
        fake = FakeAz(**overrides)
        return run(*BASE, '--stage', 'verify', '--live', runner=fake), fake

    def test_healthy_agent_passes(self):
        (code, out, _), fake = self.verify()
        self.assertEqual(code, 0)
        self.assertEqual(fake.writes(), [])
        self.assertIn('Review mode', out)

    def test_setup_receives_the_verified_identity_client_id_not_the_principal_id(self):
        fake = FakeAz()
        code, out, _ = run(*BASE, '--stage', 'verify', '--live', '--setup-values', runner=fake)
        self.assertEqual(code, 0)
        self.assertIn(f'SRE_AGENT_IDENTITY_CLIENT_ID={CLIENT}', out.splitlines())
        self.assertEqual(fake.writes(), [])

    def test_verify_reports_user_portal_access_separately_from_the_agent_identity(self):
        for permissions, message in (
            ([{'dataActions': ['Microsoft.App/agents/threads/read']}], 'view threads=granted; chat=not granted'),
            (azure.Error('ARM HTTP 403'), 'ARM HTTP 403'),
        ):
            fake = FakeAz(caller_type='user')
            with self.subTest(message=message), patch.object(azure.ArmReader, 'list', side_effect=[permissions]) as read:
                code, out, _ = run(*BASE, '--stage', 'verify', '--live', '--setup-values', runner=fake)
                self.assertEqual(code, 0, out)
                read.assert_called_once_with(AGENT + '/providers/Microsoft.Authorization/permissions', '2022-04-01')
                self.assertIn(message, out)
                self.assertIn(f'SRE_AGENT_IDENTITY_CLIENT_ID={CLIENT}', out.splitlines())

    def test_existing_trigger_is_checked_by_name_without_executing_or_disclosing_it(self):
        origin = 'https://example.sre.azure.com'
        prompt = (ROOT / 'scripts/sre-agent-config/trigger-prompt.md').read_text(encoding='utf-8').split('\n---\n', 1)[1]
        trigger = {'name': 'aiops-http-trigger', 'id': 'private-id', 'triggerEnabled': True, 'agentMode': 'review',
                   'triggerUrl': origin + '/api/v1/httptriggers/trigger/private-id', 'agentPrompt': prompt.replace('\n', '\r\n')}
        other = dict(trigger, name='another-trigger', agentPrompt='private text')
        for items, expected in (
            ([other, trigger], 'PASS: SRE HTTP trigger aiops-http-trigger'),
            ([], 'obtain approval for a first Review-mode trigger'),
            ([other], 'not found'),
            ([trigger, trigger], 'multiple'),
            ([dict(trigger, triggerEnabled=False)], 'Off'),
            ([dict(trigger, agentMode='autonomous')], 'not Review'),
            ([dict(trigger, agentPrompt='private text')], 'prompt differs'),
            ([dict(trigger, triggerUrl='https://different.sre.azure.com/api/v1/httptriggers/trigger/private-id')], 'URL'),
            ({'error': 'private text'}, 'invalid response'),
        ):
            fake = FakeAz(caller_type='user')
            fake.state['agent']['properties']['agentEndpoint'] = origin
            response = io.BytesIO(json.dumps(items).encode())
            response.status = 200
            with self.subTest(expected=expected), patch.dict('os.environ', {'SRE_TRIGGER_NAME': trigger['name']}), \
                    patch.object(azure.ArmReader, 'list', return_value=[{'dataActions': ['*']}]), \
                    patch.object(azure.bootstrap, 'azure_cli_token', return_value='private-token') as token, \
                    patch('urllib.request.OpenerDirector.open', return_value=response) as get:
                code, out, _ = run(*BASE, '--stage', 'verify', '--live', '--setup-values', runner=fake)
                self.assertEqual(code, 0, out)
                self.assertIn(expected, out)
                if not expected.startswith('PASS:'):
                    self.assertIn('UNVERIFIED: SRE HTTP trigger', out)
                    self.assertNotIn('PASS: SRE HTTP trigger', out)
                self.assertIn(f'SRE_AGENT_IDENTITY_CLIENT_ID={CLIENT}', out.splitlines())
                self.assertNotRegex(out, r'private-|private text|/api/v1/|review-verified:|AiopsFreshness')
                self.assertEqual(fake.writes(), [])
                token.assert_called_once_with('https://azuresre.dev', subscription=SUB, profile=None)
                get.assert_called_once()
                request = get.call_args.args[0]
                self.assertEqual((request.get_method(), request.full_url), ('GET', origin + '/api/v1/httptriggers'))

    def test_trigger_lookup_does_not_send_a_token_to_an_unverified_endpoint(self):
        for endpoint in ('http://example.sre.azure.com', 'https://example.azuresre.ai.invalid', 'https://example.azuresre.ai/extra'):
            fake = FakeAz(caller_type='user')
            fake.state['agent']['properties']['agentEndpoint'] = endpoint
            with self.subTest(endpoint=endpoint), patch.object(azure.ArmReader, 'list', return_value=[]), \
                    patch.object(azure.bootstrap, 'azure_cli_token') as token:
                code, out, _ = run(*BASE, '--stage', 'verify', '--live', runner=fake)
                self.assertEqual(code, 0, out)
                self.assertIn('UNVERIFIED: SRE HTTP trigger', out)
                token.assert_not_called()

    def test_trigger_lookup_failures_are_private_and_do_not_skip_user_access_checks(self):
        origin = 'https://example.sre.azure.com'
        for name, expected in (('custom-trigger', 'HTTP 403'), (origin + '/private-id', 'SRE_TRIGGER_NAME')):
            fake = FakeAz(caller_type='user')
            fake.state['agent']['properties']['agentEndpoint'] = origin
            error = HTTPError(origin, 403, 'private error', {}, io.BytesIO(b'private response'))
            self.addCleanup(error.close)
            with self.subTest(expected=expected), patch.dict('os.environ', {'SRE_TRIGGER_NAME': name}), \
                    patch.object(azure.ArmReader, 'list', return_value=[{'dataActions': ['*']}]), \
                    patch.object(azure.bootstrap, 'azure_cli_token', return_value='private token') as token, \
                    patch('urllib.request.OpenerDirector.open', side_effect=error):
                code, out, _ = run(*BASE, '--stage', 'verify', '--live', runner=fake)
                self.assertEqual(code, 0, out)
                self.assertIn('UNVERIFIED: SRE HTTP trigger', out)
                self.assertIn(expected, out)
                self.assertIn('PASS: SRE Agent portal', out)
                self.assertNotIn('private', out)
                if expected == 'SRE_TRIGGER_NAME':
                    token.assert_not_called()
                self.assertEqual(fake.writes(), [])

    def test_verification_rejects_missing_client_id_and_same_named_identity_in_another_group(self):
        other_group = FakeAz()
        other_group.state['agent']['identity']['userAssignedIdentities'] = {
            f'/subscriptions/{SUB}/resourceGroups/other/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-sre-aiops-reader': {}
        }
        for fake, reason in ((FakeAz(identity_client_id=None), 'client ID'),
                             (FakeAz(identity_client_id='invalid'), 'client ID'),
                             (other_group, 'expected user-assigned identity')):
            with self.subTest(reason=reason):
                code, out, _ = run(*BASE, '--stage', 'verify', '--live', '--setup-values', runner=fake)
                self.assertIn(reason, str(code))
                self.assertNotIn('SRE_AGENT_IDENTITY_CLIENT_ID=', out)

    def test_drift_is_reported(self):
        agent = {'id': AGENT, 'tags': dict(p.MANAGED_TAG), 'properties': {'provisioningState': 'Succeeded', 'actionConfiguration': {'mode': 'Autonomous', 'accessLevel': 'High'}},
                 'identity': {'userAssignedIdentities': {}}}
        (code, _, _), _ = self.verify(agent=agent, roles=['Reader', 'Contributor'])
        for expected in ('run mode is Autonomous', 'access level is High', 'expected user-assigned identity', 'missing roles', 'unexpected roles: Contributor'):
            self.assertIn(expected, str(code))

    def test_nonrunning_or_misbound_agents_do_not_release_a_grant_identity(self):
        for key, value in (('powerState', 'Stopped'), ('runningState', 'Starting'),
                           ('knowledgeGraphConfiguration', {'identity': IDENTITY, 'managedResources': [GROUP + '-other']}),
                           ('actionConfiguration', {'identity': IDENTITY + '-other', 'mode': 'Review', 'accessLevel': 'Low'})):
            fake = FakeAz()
            fake.state['agent']['properties'][key] = value
            with self.subTest(key=key):
                code, output, _ = run(*BASE, '--stage', 'verify', '--live', '--setup-values', runner=fake)
                self.assertIn('verify failed', str(code))
                self.assertNotIn('SRE_AGENT_IDENTITY_CLIENT_ID=', output)
                self.assertEqual(fake.writes(), [])


class RollbackTests(unittest.TestCase):
    def test_default_rollback_is_an_offline_dry_run(self):
        fake = FakeAz()
        code, out, _ = run(*BASE, '--stage', 'rollback', runner=fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls, [])
        self.assertIn('az resource delete', out)

    def test_apply_needs_the_typed_agent_name(self):
        fake = FakeAz()
        code, _, _ = run(*BASE, '--stage', 'rollback', '--apply', runner=fake)
        self.assertIn('--confirm-delete', str(code))
        self.assertEqual(fake.writes(), [])

    def test_only_managed_resources_are_deleted(self):
        for overrides in ({'identity_tags': {}}, {'agent': {'tags': {}, 'properties': {}}}):
            fake = FakeAz(**overrides)
            code, _, _ = run(*BASE, '--stage', 'rollback', '--apply', '--confirm-delete', 'sre-aiops', runner=fake)
            self.assertIn('not created by this script', str(code))
            self.assertEqual(fake.writes(), [])

    def test_managed_resources_are_removed_agent_first(self):
        fake = FakeAz()
        code, out, _ = run(*BASE, '--stage', 'rollback', '--apply', '--confirm-delete', 'sre-aiops', runner=fake)
        self.assertEqual(code, 0)
        order = [call[0] for call in fake.writes()]
        self.assertEqual(order, ['resource', 'role', 'role', 'role', 'identity'])
        self.assertIn('portal-created', out)


class DocumentationTests(unittest.TestCase):
    def test_runbook_and_setup_script_point_at_the_provisioning_script(self):
        runbook = (ROOT / 'docs/sre-agent.md').read_text(encoding='utf-8')
        self.assertIn('scripts\\provision-sre-agent.py', runbook)
        self.assertIn('2026-07-01', runbook)
        setup = (ROOT / 'scripts/setup-sre-agent.py').read_text(encoding='utf-8')
        self.assertIn('provision-sre-agent.py', setup)

    def test_script_text_has_no_tenant_subscription_or_endpoint_values(self):
        text = (ROOT / 'scripts/provision-sre-agent.py').read_text(encoding='utf-8')
        ids = set(re.findall(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', text))
        self.assertFalse(ids - {ADMIN_ROLE, 'acdd72a7-3385-48ef-bd42-f606fba81ae7', '43d0d8ad-25c7-4714-9337-8ba259a9fe05', '73c42c96-874c-492b-b04d-ab87d138a893'})


if __name__ == '__main__':
    unittest.main()
