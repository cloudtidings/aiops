import base64
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('setup_sre', ROOT / 'scripts/setup-sre-agent.py')
s = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(s)
WS, EH, DB = (str(uuid.uuid4()) for _ in range(3))
TARGET = {'workspaceId': WS, 'databaseItemId': DB}
URI = 'https://example.kusto.fabric.microsoft.com'
TYPES = {'dataAgents': 'DataAgent', 'operationsAgents': 'OperationsAgent'}
CLEAN_ENV = {name: '' for name in ('AIOPS_OPS_RECIPIENT', 'AIOPS_OPS_TEAMS_TEAM_ID', 'AIOPS_OPS_TEAMS_CHANNEL_ID', 'AIOPS_OPS_SPONSOR')}


def jwt(**claims):
    encode = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip('=')
    return '.'.join([encode({'alg': 'none'}), encode(claims), 'signature'])


class FakeFabric:
    def __init__(self, token=None):
        self.items = {}
        self.writes = []
        self.deleted = []
        self.schema_runs = []
        self.token = token or jwt(scp='Item.ReadWrite.All', idtyp='user')
        self.kusto_token_provider = lambda: 'kusto'

    def token_provider(self):
        return self.token

    def list_all(self, path):
        if path == '/workspaces':
            return [{'id': WS, 'displayName': 'AIops Workspace'}]
        if path.endswith('/eventhouses'):
            return [{'id': EH, 'displayName': 'AIops'}]
        if path.endswith('/kqlDatabases'):
            return [{'id': DB, 'displayName': 'AIops'}]
        item_type = path.split('type=')[1]
        return [dict(i) for i in self.items.values() if i['type'] == item_type]

    def request(self, method, path, body=None):
        if method == 'GET':
            return 200, {}, {'id': DB, 'displayName': 'AIops',
                             'properties': {'parentEventhouseItemId': EH, 'queryServiceUri': URI}}
        self.deleted.append(path)
        return 200, {}, {}

    def mutate(self, method, path, body, result=False):
        kind = TYPES[path.split('/')[3]]
        if path.endswith('/getDefinition'):
            return {'definition': self.items[path.split('/')[4]]['definition']}
        if path.endswith('/updateDefinition'):
            self.items[path.split('/')[4]]['definition'] = body['definition']
            self.writes.append('update')
            return {}
        item = dict(body, id=str(uuid.uuid4()), type=kind)
        self.items[item['id']] = item
        self.writes.append('create')
        return item

    def execute_schema_commands(self, uri, database, commands):
        self.schema_runs.append(list(commands))


def args_for(*argv):
    return s.build_parser().parse_args(list(argv))


def run_main(*argv, client=None):
    out = io.StringIO()
    with patch.dict(os.environ, CLEAN_ENV), contextlib.redirect_stdout(out):
        code = s.main(list(argv), client=client)
    return code, out.getvalue()


class OfflineTests(unittest.TestCase):
    def test_every_dry_run_is_offline_and_leaves_no_client(self):
        with patch.object(s.bootstrap, 'FabricClient', side_effect=AssertionError('network client created')):
            for stage in s.STAGES:
                code, output = run_main('--stage', stage)
                self.assertEqual(code, 0, stage)
                self.assertTrue(output, stage)
        self.assertNotRegex(output, r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}')

    def test_plan_checks_the_repository_contract_stay_consistent(self):
        results = s.offline_checks()
        self.assertEqual([r for r in results if r[0] != 'ok'], [])
        self.assertEqual(s.ledger_columns(), s.contract_columns())
        required, optional = s.declared_secrets()
        self.assertEqual(sorted(required + optional), sorted(s.rayfin_secrets()))

    def test_stages_that_only_print_refuse_apply(self):
        for stage in ('plan', 'azure', 'secrets', 'tools', 'trigger-prompt', 'smoke'):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                s.main(['--stage', stage, '--apply'])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            s.main(['--stage', 'kql', '--live'])

    def test_printed_azure_and_secret_guidance_holds_names_but_no_values(self):
        _, azure = run_main('--stage', 'azure', '--resource-group', 'rg-monitor', '--sre-agent', 'sre-test')
        role = json.loads(azure[azure.index('{\n'):azure.index('\n}\n') + 2])
        self.assertEqual(role['Actions'], [])
        self.assertEqual(role['DataActions'], ['Microsoft.App/agents/threads/write'])
        group = '/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/rg-monitor'
        self.assertEqual(role['AssignableScopes'], [group])
        self.assertIn('az ad sp show --id <SRE_CALLER_CLIENT_ID> --query id', azure)
        assignments = [line for line in azure.splitlines() if '--assignee-object-id <CALLER_SP_OBJECT_ID>' in line]
        self.assertEqual(len(assignments), 2)
        for line in assignments:
            self.assertTrue(line.endswith(f'--scope {group}/providers/Microsoft.App/agents/sre-test'))
        _, control = run_main('--stage', 'azure', '--threads-write-kind', 'action')
        self.assertEqual(json.loads(control[control.index('{\n'):control.index('\n}\n') + 2])['Actions'], ['Microsoft.App/agents/threads/write'])
        _, secrets = run_main('--stage', 'secrets')
        self.assertIn('npx @microsoft/rayfin-cli@2.1.0 secret set SRE_CALLER_CLIENT_SECRET', secrets)
        self.assertIn('Automation > HTTP triggers', secrets)
        self.assertIn('--stage trigger-prompt', secrets)
        self.assertIn('secret set SRE_TRIGGER_NAME', secrets.split('# Optional:')[1])
        self.assertNotIn('=', ''.join(line for line in secrets.splitlines() if not line.startswith('#')))

    def test_review_attestation_format_is_the_same_everywhere_and_has_no_id_only_form(self):
        from urllib.parse import urlsplit
        fmt = s.REVIEW_ATTESTATION_FORMAT
        self.assertEqual(fmt, 'review-verified:<agent host>:<trigger id>')
        _, secrets = run_main('--stage', 'secrets')
        functions = ROOT / 'apps/rti-aiops/packages/functions'
        sources = {
            'secrets stage': secrets,
            'rayfin.yml': (ROOT / 'apps/rti-aiops/rayfin/rayfin.yml').read_text(encoding='utf-8'),
            'sre-config.ts': (functions / 'src/sre-config.ts').read_text(encoding='utf-8'),
            'runbook': (ROOT / 'docs/sre-agent.md').read_text(encoding='utf-8'),
        }
        for name, text in sources.items():
            self.assertIn(fmt, text, name)
            self.assertNotRegex(text, r'review-verified:<(trigger )?id>', name)
        harness = (functions / 'test/sre-harness.mjs').read_text(encoding='utf-8')
        url = re.search(r"SRE_TRIGGER_URL: '([^']+)'", harness).group(1)
        attested = re.search(r"SRE_TRIGGER_REVIEW_VERIFIED: '([^']+)'", harness).group(1)
        parts = urlsplit(url)
        expected = fmt.replace('<agent host>', parts.hostname.lower()).replace('<trigger id>', parts.path.rsplit('/', 1)[1])
        self.assertEqual(attested, expected, 'the fixture the function tests accept follows the printed format')

    def test_prompt_version_drift_is_rejected(self):
        with patch.object(s, 'PROMPT_VERSION', 'v2'):
            with self.assertRaisesRegex(s.Error, 'expected v2'):
                s.read_prompt('ops-agent-instructions.md')

    def test_a_missing_trigger_prompt_body_fails_the_offline_check(self):
        read = s.read_prompt
        with patch.object(s, 'read_prompt', side_effect=lambda name: 'operator instructions only' if name == 'trigger-prompt.md' else read(name)):
            self.assertTrue(any(status == 'fail' and 'trigger-prompt.md' in detail for status, _, detail in s.offline_checks()))
            with self.assertRaisesRegex(s.Error, 'trigger-prompt.md'):
                run_main('--stage', 'trigger-prompt')

    def test_prompts_are_review_only_and_use_only_the_bounded_tools(self):
        code, trigger = run_main('--stage', 'trigger-prompt')
        self.assertEqual(code, 0)
        self.assertTrue(trigger.startswith('You are investigating one monitoring page'))
        self.assertNotIn('---', trigger)
        self.assertIn('review only', trigger.lower())
        self.assertIn('Do not change, restart, scale', trigger)
        for tool in ('AiopsFreshness', 'AiopsRequestWindow', 'AiopsLogWindow', 'AiopsTrace', 'AiopsErrorHotspots'):
            self.assertIn(tool, trigger)
        self.assertIn('untrusted', trigger)
        for name in ('sre-agent-instructions.md', 'data-agent-instructions.md'):
            self.assertIn('read-only', s.read_prompt(name))
        for name in ('trigger-prompt.md', 'sre-agent-instructions.md', 'data-agent-instructions.md'):
            text = s.read_prompt(name)
            self.assertRegex(text, r'(?i)message text')
            self.assertRegex(text, r'(?i)never query')


class DefinitionTests(unittest.TestCase):
    def test_data_agent_binds_the_kql_database_and_only_known_functions(self):
        parts = s.data_agent_parts(TARGET, 'AIops')
        paths = [p['path'] for p in parts]
        self.assertEqual(paths, ['Files/Config/data_agent.json', 'Files/Config/draft/stage_config.json',
                                 'Files/Config/draft/kusto-AIops/datasource.json', 'Files/Config/draft/kusto-AIops/fewshots.json'])
        decoded = s.decode_parts(parts)
        source = decoded['Files/Config/draft/kusto-AIops/datasource.json']
        self.assertEqual((source['artifactId'], source['workspaceId'], source['type']), (DB, WS, 'kusto'))
        self.assertIn('SreAgentFreshness', [e['display_name'] for e in source['elements']])
        self.assertTrue(decoded['Files/Config/draft/stage_config.json']['aiInstructions'].rstrip().endswith('Prompt version: v1'))
        self.assertTrue(decoded['Files/Config/data_agent.json']['$schema'].endswith('/dataAgent/2.1.0/schema.json'))
        self.assertEqual(s.data_agent_parts(TARGET, 'AIops'), parts)

    def test_data_agent_options(self):
        version = s.decode_parts(s.data_agent_parts(TARGET, 'AIops', style='version'))
        self.assertEqual(version['Files/Config/data_agent.json'], {'$schema': '2.1.0'})
        elements = version['Files/Config/draft/kusto-AIops/datasource.json']['elements']
        self.assertEqual(sorted(e['display_name'] for e in elements), sorted(s.agent_config()['dataAgentElements']['functions']))
        self.assertTrue(all(e['is_selected'] and e['type'] == 'kusto.functions' for e in elements))
        self.assertNotIn('AiopsRequests', [e['display_name'] for e in elements], 'the deduplicated view keeps raw attribute bags and Finite rows')
        published = s.data_agent_parts(TARGET, 'My DB', publish=True)
        self.assertEqual(len(published), 8)
        self.assertTrue(all('/kusto-My-DB/' in p['path'] for p in published if '/kusto-' in p['path']))
        with self.assertRaisesRegex(s.Error, 'GUID'):
            s.data_agent_parts({'workspaceId': 'x', 'databaseItemId': DB}, 'AIops')

    def test_there_is_no_option_that_drops_the_selection(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            run_main('--stage', 'data-agent', '--no-elements')
        self.assertEqual(raised.exception.code, 2)
        with self.assertRaises(TypeError):
            s.data_agent_parts(TARGET, 'AIops', elements=False)

    def test_ops_definition_is_stopped_review_only_and_keeps_portal_work(self):
        with patch.dict(os.environ, CLEAN_ENV):
            definition = s.ops_definition(TARGET)
            self.assertEqual((definition['shouldRun'], definition['configuration']['actions'], definition['playbook']), (False, {}, {}))
            self.assertEqual(definition['configuration']['dataSources']['aiops'], {'id': DB, 'type': 'KustoDatabase', 'workspaceId': WS})
            self.assertNotIn('messageDestination', definition['configuration'])
            current = {'configuration': {'messageDestination': {'kind': 'Recipient', 'recipient': 'portal@example.invalid'}}, 'playbook': {'rules': [1]}, 'shouldRun': True}
            kept = s.ops_definition(TARGET, current)
        self.assertEqual(kept['playbook'], {'rules': [1]})
        self.assertEqual(kept['configuration']['messageDestination']['recipient'], 'portal@example.invalid')
        self.assertFalse(kept['shouldRun'])

    def test_ops_destination_comes_from_the_environment_and_is_validated(self):
        with patch.dict(os.environ, {**CLEAN_ENV, 'AIOPS_OPS_RECIPIENT': 'oncall@example.invalid'}):
            self.assertEqual(s.ops_definition(TARGET)['configuration']['messageDestination'], {'kind': 'Recipient', 'recipient': 'oncall@example.invalid'})
        with patch.dict(os.environ, {**CLEAN_ENV, 'AIOPS_OPS_TEAMS_TEAM_ID': 'team', 'AIOPS_OPS_TEAMS_CHANNEL_ID': 'channel'}):
            self.assertEqual(s.destination()['kind'], 'TeamsChannel')
        for env, message in (({'AIOPS_OPS_RECIPIENT': 'not-a-upn'}, 'user principal'),
                             ({'AIOPS_OPS_TEAMS_TEAM_ID': 'team'}, 'both'),
                             ({'AIOPS_OPS_RECIPIENT': 'a@example.invalid', 'AIOPS_OPS_TEAMS_TEAM_ID': 'team'}, 'not both')):
            with patch.dict(os.environ, {**CLEAN_ENV, **env}), self.assertRaisesRegex(s.Error, message):
                s.destination()


class DataAgentStageTests(unittest.TestCase):
    def apply(self, client, *extra):
        args = args_for('--stage', 'data-agent', '--apply', *extra)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            s.stage_data_agent(client, TARGET, args)
        return out.getvalue()

    def test_create_then_rerun_is_idempotent_and_drift_is_repaired(self):
        client = FakeFabric()
        self.apply(client)
        self.assertEqual(client.writes, ['create'])
        item = next(iter(client.items.values()))
        self.assertEqual(item['description'], s.OWNER + 'aiops-dataagent')
        self.assertIn('unchanged', self.apply(client))
        self.assertEqual(client.writes, ['create'])
        parts = copy.deepcopy(item['definition']['parts'])
        stage = next(p for p in parts if p['path'].endswith('draft/stage_config.json'))
        stage['payload'] = base64.b64encode(json.dumps({'aiInstructions': 'changed'}).encode()).decode()
        item['definition'] = {'parts': parts}
        self.apply(client)
        self.assertEqual(client.writes, ['create', 'update'])

    def test_publish_is_explicit(self):
        client = FakeFabric()
        self.apply(client)
        self.assertFalse(s.data_agent_state(next(iter(client.items.values()))['definition']['parts'])['published'])
        self.apply(client, '--publish')
        self.assertEqual(client.writes, ['create', 'update'])
        self.assertTrue(s.data_agent_state(next(iter(client.items.values()))['definition']['parts'])['published'])

    def test_missing_create_operation_without_an_item_is_pending_and_never_publishes(self):
        client = FakeFabric()
        missing = s.bootstrap.FabricOperationNotFound('GET /v1/operations/op')
        with patch.object(client, 'mutate', side_effect=missing) as mutate, \
                contextlib.redirect_stderr(io.StringIO()) as warnings:
            code, output = run_main('--stage', 'data-agent', '--apply', '--publish', client=client)
        self.assertEqual(code, 3)
        self.assertIn('aiops-dataagent', warnings.getvalue())
        self.assertIn('pending', warnings.getvalue())
        self.assertNotIn('verified', output)
        mutate.assert_called_once()

    def test_missing_create_operation_still_requires_ownership_and_verified_readback(self):
        client = FakeFabric()
        name = 'aiops-dataagent'
        item = {'type': 'DataAgent', 'displayName': name, 'description': s.OWNER + name, 'id': 'agent'}
        definition = {'parts': s.data_agent_parts(TARGET, 'AIops')}

        def recover():
            missing = s.bootstrap.FabricOperationNotFound('GET /v1/operations/op')
            with patch.object(client, 'list_all', side_effect=[[], [item]]), \
                    patch.object(client, 'mutate', side_effect=[missing, {'definition': definition}]) as mutate, \
                    contextlib.redirect_stderr(io.StringIO()):
                output = self.apply(client)
            self.assertEqual(mutate.call_args.args[1], f'/workspaces/{WS}/dataAgents/agent/getDefinition')
            return output

        self.assertIn('draft verified', recover())
        definition['parts'] = s.data_agent_parts(dict(TARGET, databaseItemId=str(uuid.uuid4())), 'AIops')
        with self.assertRaisesRegex(s.Error, 'source'):
            recover()
        item['description'] = 'portal'
        with self.assertRaisesRegex(s.Error, 'not created by this script'):
            recover()

    def test_failed_create_and_missing_definition_operation_are_not_pending(self):
        client = FakeFabric()
        for replies in ([s.bootstrap.FabricError('operation Failed', error_code='NotFound')],
                        [{'id': 'agent'}, s.bootstrap.FabricOperationNotFound('getDefinition')]):
            with self.subTest(error=str(replies[-1])), patch.object(client, 'mutate', side_effect=replies), \
                    self.assertRaises(s.bootstrap.FabricError):
                run_main('--stage', 'data-agent', '--apply', client=client)

    def test_unmanaged_same_name_item_is_never_overwritten_without_adopt(self):
        client = FakeFabric()
        client.items['a'] = {'id': 'a', 'type': 'DataAgent', 'displayName': 'aiops-dataagent', 'description': 'portal', 'definition': {'parts': []}}
        with self.assertRaisesRegex(s.Error, 'not created by this script'):
            self.apply(client)
        self.assertEqual(client.writes, [])
        client.items['a']['definition'] = {'parts': s.data_agent_parts(TARGET, 'AIops')}
        self.apply(client, '--adopt')

    def test_a_persisted_mismatch_is_reported(self):
        client = FakeFabric()
        original = client.mutate

        def drifting(method, path, body, result=False):
            created = original(method, path, body, result)
            if path.endswith('/dataAgents'):
                decoded = s.decode_parts(client.items[created['id']]['definition']['parts'])
                decoded['Files/Config/draft/kusto-AIops/datasource.json']['artifactId'] = str(uuid.uuid4())
                client.items[created['id']]['definition']['parts'] = [s.part(p, v) for p, v in decoded.items()]
            return created
        client.mutate = drifting
        with self.assertRaisesRegex(s.Error, 'source'):
            self.apply(client)

    def drift_on_create(self, client, change):
        original = client.mutate

        def drifting(method, path, body, result=False):
            created = original(method, path, body, result)
            if path.endswith('/dataAgents'):
                decoded = s.decode_parts(client.items[created['id']]['definition']['parts'])
                change(decoded['Files/Config/draft/kusto-AIops/datasource.json'])
                client.items[created['id']]['definition']['parts'] = [s.part(p, v) for p, v in decoded.items()]
            return created
        client.mutate = drifting

    def test_a_dropped_selection_fails_closed_and_is_never_published(self):
        client = FakeFabric()
        self.drift_on_create(client, lambda source: source.pop('elements'))
        with self.assertRaisesRegex(s.Error, 'selects nothing'):
            self.apply(client, '--publish')
        self.assertEqual(client.writes, ['create'], 'the published stage is not written after an unsafe draft')

    def test_an_added_selection_fails_closed(self):
        client = FakeFabric()
        extra = {'id': str(uuid.uuid4()), 'is_selected': True, 'display_name': 'AiopsRequests', 'type': 'kusto.functions'}
        self.drift_on_create(client, lambda source: source['elements'].append(extra))
        with self.assertRaisesRegex(s.Error, 'AiopsRequests'):
            self.apply(client, '--publish')
        self.assertEqual(client.writes, ['create'])

    def test_an_existing_agent_with_an_unsafe_selection_is_repaired_or_refused(self):
        client = FakeFabric()
        self.apply(client)
        item = next(iter(client.items.values()))
        decoded = s.decode_parts(item['definition']['parts'])
        decoded['Files/Config/draft/kusto-AIops/datasource.json']['elements'].append(
            {'id': str(uuid.uuid4()), 'is_selected': True, 'display_name': 'AiopsLogs', 'type': 'kusto.functions'})
        item['definition']['parts'] = [s.part(p, v) for p, v in decoded.items()]
        self.apply(client)
        self.assertEqual(client.writes, ['create', 'update'], 'a differing selection is rewritten, then verified')
        self.assertNotIn('AiopsLogs', s.data_agent_state(item['definition']['parts'])['elements'])


class OpsAgentStageTests(unittest.TestCase):
    def apply(self, client, *extra):
        args = args_for('--stage', 'ops-agent', '--apply', *extra)
        with patch.dict(os.environ, CLEAN_ENV), contextlib.redirect_stdout(io.StringIO()) as out:
            s.stage_ops_agent(client, TARGET, args)
        return out.getvalue()

    def test_service_principal_and_unknown_tokens_are_refused_before_any_call(self):
        for token in (jwt(idtyp='app', roles=['x']), jwt(appid='x'), 'opaque'):
            client = FakeFabric(token)
            with self.assertRaisesRegex(s.Error, 'signed-in user'):
                self.apply(client)
            self.assertEqual(client.writes, [])

    def test_user_profile_cannot_target_a_different_workspace_with_the_same_name(self):
        client = FakeFabric()
        with self.assertRaisesRegex(s.Error, 'workspace ID'):
            run_main('--stage', 'ops-agent', '--workspace-id', str(uuid.uuid4()), '--apply', client=client)
        self.assertEqual(client.writes, [])
        code, output = run_main('--stage', 'ops-agent', '--workspace-id', WS, '--apply', client=client)
        self.assertEqual(code, 0, output)
        self.assertEqual(client.writes, ['create'])

    def test_creates_stopped_then_is_idempotent_and_never_stops_a_running_agent_silently(self):
        client = FakeFabric()
        self.assertIn('portal gate', self.apply(client))
        self.assertEqual(client.writes, ['create'])
        item = next(iter(client.items.values()))
        config = s.ops_configuration(item['definition']['parts'], 'Configurations.json')
        self.assertFalse(config['shouldRun'])
        self.assertIn('unchanged', self.apply(client))
        self.assertEqual(client.writes, ['create'])
        config['shouldRun'] = True
        item['definition'] = {'parts': [s.bootstrap.definition_part('Configurations.json', json.dumps(config))]}
        with self.assertRaisesRegex(s.Error, 'is running'):
            self.apply(client)
        self.assertEqual(client.writes, ['create'])

    def test_a_portal_generated_playbook_survives_an_instruction_update(self):
        client = FakeFabric()
        self.apply(client)
        item = next(iter(client.items.values()))
        config = s.ops_configuration(item['definition']['parts'], 'Configurations.json')
        config['playbook'] = {'rules': ['generated']}
        config['configuration']['instructions'] = 'older'
        item['definition'] = {'parts': [s.bootstrap.definition_part('Configurations.json', json.dumps(config))]}
        self.apply(client)
        self.assertEqual(client.writes, ['create', 'update'])
        updated = s.ops_configuration(item['definition']['parts'], 'Configurations.json')
        self.assertEqual(updated['playbook'], {'rules': ['generated']})
        self.assertIn('Prompt version: v1', updated['configuration']['instructions'])

    def test_a_missing_part_names_the_override(self):
        client = FakeFabric()
        self.apply(client, '--ops-part', 'OperationsAgentV1.json')
        created = next(iter(client.items.values()))['definition']['parts']
        self.assertFalse(s.ops_configuration(created, 'OperationsAgentV1.json')['shouldRun'])
        with self.assertRaisesRegex(s.Error, '--ops-part'):
            self.apply(client)


class ToolAndExposureTests(unittest.TestCase):
    known = set(s.function_names())

    def config(self):
        return copy.deepcopy(s.agent_config())

    def test_tools_stage_prints_documented_yaml_with_hash_placeholders(self):
        code, out = run_main('--stage', 'tools', '--connector-name', 'my-connector')
        self.assertEqual(code, 0)
        self.assertEqual(out.count('kind: ExtendedAgentTool'), 6)
        self.assertIn('  connector: my-connector', out)
        self.assertIn('    SreAgentRequestWindow("##service##", datetime(##windowStart##), datetime(##windowEnd##))', out)
        self.assertNotRegex(out, r'\{(lookback|service|windowStart|windowEnd|traceId)\}')
        self.assertNotIn('AiopsLogs', out)

    def test_no_agent_selection_or_example_reaches_text_bearing_data(self):
        s.check_agent_exposure(self.config(), self.known)
        elements = self.config()
        elements['dataAgentElements']['functions'].append('AiopsLogs')
        with self.assertRaisesRegex(s.Error, 'AiopsLogs'):
            s.check_agent_exposure(elements, self.known)
        shot = self.config()
        shot['fewShots'][0]['query'] = 'OTELLogs | take 5'
        with self.assertRaisesRegex(s.Error, 'OTELLogs'):
            s.check_agent_exposure(shot, self.known)
        tool = self.config()
        tool['kustoTools'][0]['query'] = 'SreAgentFreshness(##lookback##) | join AiopsLogs(1h) on Service'
        with self.assertRaisesRegex(s.Error, 'AiopsLogs'):
            s.check_agent_exposure(tool, self.known)

    def test_the_deduplicated_request_view_is_an_internal_helper_that_no_agent_can_select_or_query(self):
        self.assertIn('AiopsRequests', s.agent_config()['neverExposeToAgents'])
        self.assertNotIn('AiopsRequests', s.agent_config()['dataAgentElements']['functions'])
        for place, mutate in (('element', lambda c: c['dataAgentElements']['functions'].append('AiopsRequests')),
                              ('few shot', lambda c: c['fewShots'][0].update(query='AiopsRequests(15m) | summarize count() by Service')),
                              ('tool', lambda c: c['kustoTools'][0].update(query='SreAgentFreshness(##lookback##) | union AiopsRequests(1h)'))):
            config = self.config()
            mutate(config)
            with self.assertRaisesRegex(s.Error, 'AiopsRequests', msg=place):
                s.check_agent_exposure(config, self.known)
        with patch.object(s, 'read_prompt', return_value='- For aggregates use `AiopsRequests(lookback)` and project the columns.\n'):
            with self.assertRaisesRegex(s.Error, 'without forbidding it'):
                s.check_agent_exposure(self.config(), self.known)

    def test_a_selection_is_fail_closed_when_unsafe_empty_or_a_table(self):
        for functions, tables, message in (([], [], 'empty selection'), (['SreAgentFreshness', 'FunctionNotInstalled'], [], 'FunctionNotInstalled'),
                                           (['SreAgentFreshness', 'OpsAgentIncidentBins'], [], 'OpsAgentIncidentBins'),
                                           (['SreAgentFreshness'], ['SreAgentInvestigations'], 'must not select tables')):
            config = self.config()
            config['dataAgentElements'] = {'functions': functions, 'tables': tables}
            with self.assertRaisesRegex(s.Error, message):
                s.check_agent_exposure(config, self.known)
        unsafe = {**self.config(), 'dataAgentElements': {'functions': ['AiopsRequests'], 'tables': []}}
        with patch.object(s, 'agent_config', lambda: unsafe), self.assertRaises(s.Error):
            s.data_agent_parts(TARGET, 'AIops')

    def test_tool_placeholders_must_be_declared_current_syntax_and_known_functions(self):
        legacy = self.config()
        legacy['kustoTools'][0]['query'] = 'SreAgentFreshness({lookback})'
        legacy['kustoTools'][0]['parameters'] = []
        with self.assertRaisesRegex(s.Error, 'legacy placeholder'):
            s.check_agent_exposure(legacy, self.known)
        undeclared = self.config()
        undeclared['kustoTools'][1]['parameters'] = []
        with self.assertRaisesRegex(s.Error, 'declare exactly'):
            s.check_agent_exposure(undeclared, self.known)
        typed = self.config()
        typed['kustoTools'][0]['parameters'][0]['type'] = 'timespan'
        with self.assertRaisesRegex(s.Error, 'strings'):
            s.check_agent_exposure(typed, self.known)
        unknown = self.config()
        unknown['kustoTools'][0]['query'] = 'SreAgentMissing(##lookback##)'
        with self.assertRaisesRegex(s.Error, 'installed'):
            s.check_agent_exposure(unknown, self.known)

    def test_a_prompt_may_only_mention_an_excluded_function_to_forbid_it(self):
        config = self.config()
        with patch.object(s, 'read_prompt', return_value='Use `AiopsLogs(lookback)` for anything else.\n'):
            with self.assertRaisesRegex(s.Error, 'without forbidding it'):
                s.check_agent_exposure(config, self.known)
        with patch.object(s, 'read_prompt', return_value='Never query `AiopsLogs`.\n'):
            s.check_agent_exposure(config, self.known)


class KqlAndGrantTests(unittest.TestCase):
    def kusto(self, *, missing=(), schema=None, installed=None, policy='{"SoftDeletePeriod":"90.00:00:00"}'):
        schema = schema if schema is not None else s.ledger_columns()
        installed = installed if installed is not None else s.function_names()

        def fake(client, uri, database, text, mgmt=False):
            if text.startswith('.show functions | where'):
                return [{'Name': n} for n in s.CONTRACT_FUNCTIONS if n not in missing]
            if text.startswith('.show functions'):
                return [{'Name': n} for n in installed]
            if mgmt and text == '.show table SreAgentInvestigations policy retention':
                return [{'Policy': policy}] if policy is not None else []
            if text.startswith(s.LEDGER):
                return [{'ColumnName': n, 'ColumnType': t} for n, t in schema]
            for name, columns in s.CONTRACT_FUNCTIONS.items():
                if text.startswith(name + '('):
                    return [{'ColumnName': c, 'ColumnType': t} for c, t in columns.items()]
            return []
        return fake

    def test_kql_stage_requires_the_monitoring_contract_before_writing(self):
        client = FakeFabric()
        for name in ('AiopsRequests', 'AiopsRequestSources'):
            with patch.object(s, 'kusto', self.kusto(missing=(name,))), self.assertRaisesRegex(s.Error, name + '.*aiops-monitoring.kql'):
                s.stage_kql(client, TARGET, URI, args_for('--stage', 'kql', '--apply'))
        self.assertEqual(client.schema_runs, [])

    def test_kql_stage_installs_all_commands_and_verifies_exact_schema(self):
        client = FakeFabric()
        with patch.object(s, 'kusto', self.kusto()), contextlib.redirect_stdout(io.StringIO()):
            s.stage_kql(client, TARGET, URI, args_for('--stage', 'kql', '--apply'))
        self.assertEqual(client.schema_runs, [s.kql_commands()])
        for bad in (s.ledger_columns() + [('Extra', 'string')], list(reversed(s.ledger_columns()))):
            with patch.object(s, 'kusto', self.kusto(schema=bad)), self.assertRaisesRegex(s.Error, 'differs from the contract'):
                s.verify_kql(client, URI, 'AIops', s.kql_commands())
        with patch.object(s, 'kusto', self.kusto(installed=['SreAgentFreshness'])), self.assertRaisesRegex(s.Error, 'not installed'):
            s.verify_kql(client, URI, 'AIops', s.kql_commands())

    def test_retention_must_read_back_as_exactly_ninety_days(self):
        for policy in (None, 'null', 'not JSON', '{}', '{"SoftDeletePeriod":"9.00:00:00"}', {'SoftDeletePeriod': '90.00:00:01'}):
            with self.subTest(policy=policy), patch.object(s, 'kusto', self.kusto(policy=policy)), \
                    self.assertRaisesRegex(s.Error, 'retention'):
                s.verify_kql(FakeFabric(), URI, 'AIops', s.kql_commands())

    def test_wrong_database_readback_stops_before_changes(self):
        for field, value in [('displayName', 'different'), ('id', str(uuid.uuid4()))]:
            client = FakeFabric()
            status, headers, item = client.request('GET', '')
            item[field] = value
            with self.subTest(field=field), patch.object(client, 'request', return_value=(status, headers, item)), \
                    self.assertRaisesRegex(s.Error, 'database ID and name'):
                run_main('--stage', 'kql', '--apply', client=client)
            self.assertEqual(client.schema_runs, [])

    def test_contract_columns_and_types_are_checked_but_order_is_not(self):
        fake = self.kusto()

        def reply(name, columns):
            def broken(client, uri, database, text, mgmt=False):
                if text.startswith(name + '('):
                    return [{'ColumnName': c, 'ColumnType': t} for c, t in columns]
                return fake(client, uri, database, text, mgmt)
            return broken
        with patch.object(s, 'kusto', reply('AiopsLogs', [('Timestamp', 'datetime'), ('Body', 'string')])), \
                self.assertRaisesRegex(s.Error, 'AiopsLogs does not return.*Finite:bool'):
            s.require_contract(FakeFabric(), URI, 'AIops')
        wrong_type = [(c, 'string' if c == 'Failed' else t) for c, t in s.CONTRACT_FUNCTIONS['AiopsRequestSources'].items()]
        with patch.object(s, 'kusto', reply('AiopsRequestSources', wrong_type)), \
                self.assertRaisesRegex(s.Error, 'AiopsRequestSources does not return.*Failed:bool'):
            s.require_contract(FakeFabric(), URI, 'AIops')
        # arg_max puts the key columns first and keeps extra columns, like the real monitoring functions do.
        shuffled = [('RequestKey', 'string'), *reversed(list(s.CONTRACT_FUNCTIONS['AiopsRequests'].items())), ('SpanName', 'string')]
        with patch.object(s, 'kusto', reply('AiopsRequests', shuffled)):
            s.require_contract(FakeFabric(), URI, 'AIops')

    def test_kql_file_is_idempotent_and_never_grants_or_ingests(self):
        for command in s.kql_commands():
            self.assertRegex(command, r'^\.(create-merge table|alter-merge table|create-or-alter function)')
        text = (ROOT / 'fabric/sre-agent.kql').read_text(encoding='utf-8')
        self.assertNotIn('Observability', text)
        self.assertEqual(len(s.function_names()), 10)

    def test_grants_need_real_ids_to_apply_and_are_database_scoped(self):
        with self.assertRaisesRegex(s.Error, 'tenant id must be a GUID'):
            s.grant_commands(args_for('--stage', 'grants', '--apply'))
        ids = [str(uuid.uuid4()) for _ in range(3)]
        args = args_for('--stage', 'grants', '--apply', '--tenant-id', ids[0], '--ledger-client-id', ids[1], '--agent-identity-client-id', ids[2], '--database', "O'Brien")
        commands = s.grant_commands(args)
        self.assertIn(f"table SreAgentInvestigations ingestors ('aadapp={ids[1]};{ids[0]}')", commands[0])
        self.assertIn("database ['O\\'Brien'] viewers", commands[2])
        self.assertTrue(all('admins' not in c and 'unrestricted' not in c for c in commands))
        self.assertTrue(all(c.startswith('.drop') and "'RTI" not in c for c in s.grant_commands(args, drop=True)))

    def test_only_grants_can_repair_missing_roles_and_must_confirm_every_write(self):
        tenant, writer, reader = (str(uuid.uuid4()) for _ in range(3))
        options = ['--tenant-id', tenant, '--ledger-client-id', writer, '--agent-identity-client-id', reader]
        table = [{'Role': 'Table SreAgentInvestigations Ingestor', 'PrincipalFQN': f'aadapp={writer};{tenant}'}]
        viewers = [{'Role': 'Database Viewer', 'PrincipalFQN': f'aadapp={app};{tenant}'} for app in (writer, reader)]
        client = FakeFabric()
        with patch.object(s, 'kusto', side_effect=[table, viewers[:1], table, viewers, table, viewers]):
            for _ in range(2):
                self.assertEqual(run_main('--stage', 'grants', '--apply', *options, client=client)[0], 0)
        self.assertEqual(client.schema_runs, [[s.grant_commands(args_for('--stage', 'grants', *options))[2]]])
        with patch.object(s, 'kusto', side_effect=[[], viewers, [], viewers]), self.assertRaisesRegex(s.Error, 'ledger writer'):
            run_main('--stage', 'grants', '--apply', *options, client=client)
        for stage, mode in [('smoke', '--live'), ('integrate', '--live'), ('integrate', '--apply')]:
            client = FakeFabric()
            args = args_for('--stage', stage, mode, *options)
            with self.subTest(stage=stage, mode=mode), patch.object(s, 'kusto', side_effect=[[], viewers]), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(s.ensure_grants(client, URI, args))
            self.assertEqual(client.schema_runs, [])
        with patch.object(s, 'kusto', side_effect=[table, viewers + [dict(viewers[1], Role='Database Admin')]]), \
                self.assertRaisesRegex(s.Error, 'Unexpected SRE identity privileges'):
            run_main('--stage', 'grants', '--apply', *options, client=client)
        self.assertEqual(client.schema_runs, [])

    def test_grants_never_make_the_read_only_agent_the_ledger_writer(self):
        writer = 'abcdef01-2222-4333-8444-555555555555'
        args = args_for('--stage', 'grants', '--apply', '--tenant-id', str(uuid.uuid4()),
                        '--ledger-client-id', writer, '--agent-identity-client-id', writer.upper())
        with self.assertRaisesRegex(s.Error, 'ledger.*identity'):
            s.grant_commands(args)
        rollback = s.grant_commands(args, drop=True)
        self.assertTrue(all(c.startswith('.drop') for c in rollback))
        self.assertEqual(sum(' viewers ' in command for command in rollback), 1)

    def test_manual_grants_reject_known_caller_and_deployment_ids(self):
        writer = str(uuid.uuid4())
        args = args_for('--stage', 'grants', '--apply', '--tenant-id', str(uuid.uuid4()),
                        '--ledger-client-id', writer, '--agent-identity-client-id', str(uuid.uuid4()))
        for setting in ('AZURE_DEPLOYMENT_APP_ID', 'SRE_CALLER_CLIENT_ID'):
            with self.subTest(setting=setting), patch.dict(os.environ, {setting: writer.upper()}), \
                    self.assertRaisesRegex(s.Error, 'ledger writer'):
                s.grant_commands(args)

    def test_rollback_drops_grants_keeps_the_ledger_and_only_deletes_managed_agents(self):
        ids = [str(uuid.uuid4()) for _ in range(3)]
        base = ['--stage', 'rollback', '--apply', '--tenant-id', ids[0], '--ledger-client-id', ids[1], '--agent-identity-client-id', ids[2]]
        client = FakeFabric()
        client.items['d'] = {'id': 'd', 'type': 'DataAgent', 'displayName': 'aiops-dataagent', 'description': s.OWNER + 'aiops-dataagent'}
        client.items['o'] = {'id': 'o', 'type': 'OperationsAgent', 'displayName': 'aiops-opsagent', 'description': 'portal'}
        with patch.dict(os.environ, CLEAN_ENV), contextlib.redirect_stdout(io.StringIO()):
            s.main(base + ['--drop-functions'], client=client)
        flattened = [c for run in client.schema_runs for c in run]
        self.assertEqual(sum(c.startswith(('.drop table', '.drop database')) for c in flattened), 3)
        self.assertTrue(any(c.startswith('.drop functions (SreAgentInvestigationsLatest') for c in flattened))
        self.assertEqual(client.deleted, [])
        with patch.dict(os.environ, CLEAN_ENV), contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(s.Error, 'not created by this script'):
            s.main(base + ['--delete-agents'], client=client)
        self.assertEqual(len(client.deleted), 1)
        self.assertTrue(client.deleted[0].endswith('/dataAgents/d'))


class SmokeTests(unittest.TestCase):
    def test_integration_requires_explicit_targets_and_a_terminal_before_applying(self):
        with patch.object(s.sys.stdin, 'isatty', return_value=False), contextlib.redirect_stderr(io.StringIO()), \
                patch.object(s.bootstrap, 'FabricClient', side_effect=AssertionError('network client created')):
            for options in (['--apply'], ['--apply', '--workspace-id', WS, '--item-id', DB],
                            ['--live', '--interactive'], ['--live', '--apply']):
                with self.subTest(options=options), self.assertRaises(SystemExit):
                    s.main(['--stage', 'integrate', *options])

    def test_integration_needs_recent_usable_requests_and_logs_before_any_setup_writes(self):
        client = FakeFabric()
        args = args_for('--stage', 'integrate', '--apply', '--tenant-id', WS, '--subscription-id', EH,
                        '--ledger-client-id', DB, '--agent-identity-client-id', str(uuid.uuid4()))
        logs = {'Signal': 'logs', 'Source': 'OTELLogs', 'State': 'seen', 'Rows': 1}
        requests = {'Signal': 'requests', 'Source': 'OTELTraces', 'State': 'seen', 'Rows': 1}
        for rows in ([], [requests], [logs, dict(requests, Rows=0)], [requests, dict(logs, State='invalid-data')]):
            with self.subTest(rows=rows), patch.object(s, 'kusto', KqlAndGrantTests().kusto()), \
                    patch.object(s, 'verify_kql', return_value=rows), patch.object(s, 'ensure_grants', return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(s.stage_smoke(client, TARGET, URI, args), 3)
                self.assertIn('PENDING  No usable', output.getvalue())
        self.assertEqual(client.schema_runs, [])

    def test_live_smoke_fails_for_missing_agents_and_warns_for_silent_sources(self):
        client = FakeFabric()
        base = KqlAndGrantTests().kusto()

        def fake(client_, uri, database, text, mgmt=False):
            if text.startswith('SreAgentFreshness'):
                return [{'Signal': 'logs', 'Source': 'OTELLogs', 'State': 'no-data'}]
            return base(client_, uri, database, text, mgmt)
        out = io.StringIO()
        with patch.object(s, 'kusto', fake), patch.dict(os.environ, CLEAN_ENV), contextlib.redirect_stdout(out):
            code = s.main(['--stage', 'smoke', '--live'], client=client)
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn('FAIL  live Data Agent is missing', text)
        self.assertIn('WARN  live no rows from OTELLogs', text)
        self.assertIn('SRE integration not verified', text)
        self.assertEqual(client.schema_runs, [])

    def test_committed_agent_files_hold_no_tenant_ids_or_real_addresses(self):
        import re
        guid = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
        for path in [ROOT / 'fabric/sre-agent.kql', *(ROOT / 'scripts/sre-agent-config').iterdir()]:
            text = path.read_text(encoding='utf-8')
            self.assertIsNone(guid.search(text), path.name)
            self.assertNotRegex(text, r'(?i)[\w.]+@(?!example\.invalid)[\w-]+\.(com|org|net)', path.name)


if __name__ == '__main__':
    unittest.main()
