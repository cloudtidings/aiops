import base64
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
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
            return 200, {}, {'properties': {'parentEventhouseItemId': EH, 'queryServiceUri': URI}}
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
        for stage in ('plan', 'azure', 'secrets', 'smoke'):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                s.main(['--stage', stage, '--apply'])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            s.main(['--stage', 'kql', '--live'])

    def test_printed_azure_and_secret_guidance_holds_names_but_no_values(self):
        _, azure = run_main('--stage', 'azure')
        role = json.loads(azure[azure.index('{\n'):azure.index('\n}\n') + 2])
        self.assertEqual(role['Actions'], ['Microsoft.App/agents/threads/write'])
        self.assertEqual(role['DataActions'], [])
        self.assertEqual(role['AssignableScopes'], ['/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/rg-aiops'])
        self.assertIn('never SRE Agent User', azure)
        _, data = run_main('--stage', 'azure', '--threads-write-kind', 'dataAction')
        self.assertEqual(json.loads(data[data.index('{\n'):data.index('\n}\n') + 2])['DataActions'], ['Microsoft.App/agents/threads/write'])
        _, secrets = run_main('--stage', 'secrets')
        self.assertIn('npx @microsoft/rayfin-cli@2.1.0 secret set SRE_CALLER_CLIENT_SECRET', secrets)
        self.assertNotIn('=', ''.join(line for line in secrets.splitlines() if not line.startswith('#')))

    def test_prompt_version_drift_is_rejected(self):
        with patch.object(s, 'PROMPT_VERSION', 'v2'):
            with self.assertRaisesRegex(s.Error, 'expected v2'):
                s.read_prompt('ops-agent-instructions.md')

    def test_prompts_are_review_only_and_cover_both_sources(self):
        trigger = s.read_prompt('trigger-prompt.md')
        self.assertIn('review only', trigger.lower())
        self.assertIn('Do not change, restart, scale', trigger)
        self.assertIn('AiopsLogs', trigger)
        self.assertIn('AiopsRequests', trigger)
        self.assertIn('untrusted', trigger)
        for name in ('sre-agent-instructions.md', 'data-agent-instructions.md'):
            self.assertIn('read-only', s.read_prompt(name))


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
        version = s.decode_parts(s.data_agent_parts(TARGET, 'AIops', style='version', elements=False))
        self.assertEqual(version['Files/Config/data_agent.json'], {'$schema': '2.1.0'})
        self.assertNotIn('elements', version['Files/Config/draft/kusto-AIops/datasource.json'])
        published = s.data_agent_parts(TARGET, 'My DB', publish=True)
        self.assertEqual(len(published), 8)
        self.assertTrue(all('/kusto-My-DB/' in p['path'] for p in published if '/kusto-' in p['path']))
        with self.assertRaisesRegex(s.Error, 'GUID'):
            s.data_agent_parts({'workspaceId': 'x', 'databaseItemId': DB}, 'AIops')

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

    def test_dropped_elements_only_warn(self):
        client = FakeFabric()
        original = client.mutate

        def dropping(method, path, body, result=False):
            created = original(method, path, body, result)
            if path.endswith('/dataAgents'):
                decoded = s.decode_parts(client.items[created['id']]['definition']['parts'])
                decoded['Files/Config/draft/kusto-AIops/datasource.json'].pop('elements')
                client.items[created['id']]['definition']['parts'] = [s.part(p, v) for p, v in decoded.items()]
            return created
        client.mutate = dropping
        self.assertIn('warning: selected tables and functions', self.apply(client))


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


class KqlAndGrantTests(unittest.TestCase):
    def kusto(self, *, missing=(), schema=None, installed=None):
        schema = schema if schema is not None else s.ledger_columns()
        installed = installed if installed is not None else s.function_names()

        def fake(client, uri, database, text, mgmt=False):
            if text.startswith('.show functions | where'):
                return [{'Name': n} for n in s.CONTRACT_FUNCTIONS if n not in missing]
            if text.startswith('.show functions'):
                return [{'Name': n} for n in installed]
            if text.startswith(s.LEDGER):
                return [{'ColumnName': n, 'ColumnType': t} for n, t in schema]
            for name, columns in s.CONTRACT_FUNCTIONS.items():
                if text.startswith(name):
                    return [{'ColumnName': c} for c in columns]
            return []
        return fake

    def test_kql_stage_requires_the_monitoring_contract_before_writing(self):
        client = FakeFabric()
        with patch.object(s, 'kusto', self.kusto(missing=('AiopsRequests',))), self.assertRaisesRegex(s.Error, 'AiopsRequests.*aiops-monitoring.kql'):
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

    def test_contract_columns_are_checked_not_just_names(self):
        fake = self.kusto()

        def broken(client, uri, database, text, mgmt=False):
            if text.startswith('AiopsLogs'):
                return [{'ColumnName': 'Timestamp'}, {'ColumnName': 'Body'}]
            return fake(client, uri, database, text, mgmt)
        with patch.object(s, 'kusto', broken), self.assertRaisesRegex(s.Error, 'AiopsLogs does not return'):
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
        client = FakeFabric()
        with patch.dict(os.environ, CLEAN_ENV), contextlib.redirect_stdout(io.StringIO()):
            code = s.main(['--stage', 'grants', '--apply', '--tenant-id', ids[0], '--ledger-client-id', ids[1], '--agent-identity-client-id', ids[2]], client=client)
        self.assertEqual((code, len(client.schema_runs)), (0, 3))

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
        self.assertIn('NOT VERIFIED HERE', text)

    def test_committed_agent_files_hold_no_tenant_ids_or_real_addresses(self):
        import re
        guid = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
        for path in [ROOT / 'fabric/sre-agent.kql', *(ROOT / 'scripts/sre-agent-config').iterdir()]:
            text = path.read_text(encoding='utf-8')
            self.assertIsNone(guid.search(text), path.name)
            self.assertNotRegex(text, r'(?i)[\w.]+@(?!example\.invalid)[\w-]+\.(com|org|net)', path.name)


if __name__ == '__main__':
    unittest.main()
