import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import uuid

SPEC = importlib.util.spec_from_file_location('monitor', Path(__file__).resolve().parents[1] / 'scripts/deploy-aiops-monitoring.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
TARGET = {'workspaceId': str(uuid.uuid4()), 'databaseItemId': str(uuid.uuid4())}
DEST = {'teams': ['teams@example.invalid'], 'email': ['test@example.invalid']}


class FakeFabric:
    def __init__(self):
        self.item = None
        self.writes = 0

    def list_all(self, path):
        return [self.item] if self.item else []

    def mutate(self, method, path, body, result=False):
        if path.endswith('/getDefinition'):
            return self.item
        if path.endswith('/updateDefinition'):
            self.item.update(body)
        else:
            assert path.endswith('/items') and not self.item
            self.item = dict(body, id=str(uuid.uuid4()))
        self.writes += 1
        return self.item


class MonitoringTests(unittest.TestCase):
    def test_dry_run_cannot_use_credentials_or_create_items(self):
        with patch.object(m.bootstrap, 'FabricClient', side_effect=AssertionError), contextlib.redirect_stdout(io.StringIO()) as out:
            m.main([])
            m.main(['--enable'])
            m.main(['--test-delivery'])
        self.assertEqual(out.getvalue().count('DRY RUN'), 3)
        self.assertNotIn('@', out.getvalue())

    def test_preflight_accepts_empty_sources_but_not_partial_reads(self):
        client = Mock()
        client.kusto_token_provider.return_value = 'test-token'
        mirrors = ('AppRequests', 'AppTraces', 'ContainerLogV2')
        frames = [{'FrameType': 'DataSetHeader'},
                  {'TableKind': 'PrimaryResult', 'Columns': [{'ColumnName': 'Count', 'ColumnType': 'long'}],
                   'Rows': [[0]]},
                  {'FrameType': 'DataSetCompletion', 'HasErrors': False}]
        client.opener.open.side_effect = lambda *_args, **_kwargs: io.StringIO(json.dumps(frames))
        with patch.object(m.bootstrap, 'FabricClient', return_value=client), \
                patch.object(m.bootstrap, 'kusto_rows', return_value=[{'TableName': name} for name in mirrors]), \
                patch.object(m, 'resolve', return_value=(TARGET, 'https://example.kusto.fabric.microsoft.com')):
            m.main(['--preflight', 'monitoring'])
            queries = [json.loads(call.args[0].data) for call in client.opener.open.call_args_list]
            for name in mirrors:
                query = next(q for q in queries if f"external_table('{name}')" in q['csl'])
                self.assertTrue(query['properties']['Options']['request_readonly'])
                self.assertIn('take 1 | count', query['csl'])
            frames[-1]['HasErrors'] = True
            with self.assertRaisesRegex(m.Error, 'AppRequests'):
                m.main(['--preflight', 'monitoring'])
        client.execute_schema_commands.assert_not_called()
        client.mutate.assert_not_called()

    def test_monitoring_preflight_probes_otel_and_only_registered_mirrors(self):
        client = Mock()
        frames = [{'FrameType': 'DataSetHeader'},
                  {'TableKind': 'PrimaryResult', 'Columns': [{'ColumnName': 'Count', 'ColumnType': 'long'}],
                   'Rows': [[1]]},
                  {'FrameType': 'DataSetCompletion', 'HasErrors': False}]
        for registered in ([], [{'TableName': 'AppTraces'}]):
            with self.subTest(registered=registered), patch.object(m.bootstrap, 'kusto_rows', return_value=registered) as show, \
                    patch.object(m, 'query_frames', return_value=frames) as read, contextlib.redirect_stdout(io.StringIO()) as out:
                m.preflight(client, 'uri', 'db', ['monitoring'])
                self.assertTrue(show.call_args.kwargs['mgmt'])
                self.assertIn('.show external tables', show.call_args.args[3])
                queries = [call.args[3] for call in read.call_args_list]
                self.assertEqual({q.split()[0] for q in queries}, {'OTELLogs', 'OTELTraces', 'OTELMetrics'} |
                                 {f"external_table('{row['TableName']}')" for row in registered})
                self.assertIn('AppRequests', out.getvalue())
        with patch.object(m.bootstrap, 'kusto_rows', side_effect=m.Error('Access denied')), \
                self.assertRaisesRegex(m.Error, 'Access denied'):
            m.preflight(client, 'uri', 'db', ['monitoring'])
        with patch.object(m.bootstrap, 'kusto_rows', return_value=[]), \
                patch.object(m, 'query_frames', side_effect=m.Error('Access denied')), \
                self.assertRaisesRegex(m.Error, 'OTELLogs'):
            m.preflight(client, 'uri', 'db', ['monitoring'])
        client.execute_schema_commands.assert_not_called()

    def test_setup_values_report_only_unregistered_mirrors_not_empty_reads(self):
        frames = [{'FrameType': 'DataSetHeader'},
                  {'TableKind': 'PrimaryResult', 'Columns': [{'ColumnName': 'Count', 'ColumnType': 'long'}],
                   'Rows': [[0]]},
                  {'FrameType': 'DataSetCompletion', 'HasErrors': False}]
        tables = ['AppRequests', 'AppTraces', 'ContainerLogV2']
        with patch.object(m.bootstrap, 'FabricClient'), patch.object(m, 'resolve', return_value=(TARGET, 'uri')), \
                patch.object(m.bootstrap, 'kusto_rows') as show, patch.object(m, 'query_frames', return_value=frames):
            for registered, expected in (([], ', '.join(tables)), (tables[:2], 'ContainerLogV2'), (tables, 'none')):
                show.return_value = [{'TableName': name} for name in registered]
                with self.subTest(registered=registered), contextlib.redirect_stdout(io.StringIO()) as out:
                    m.main(['--setup-values', '--preflight', 'monitoring'])
                    self.assertIn('MISSING_MIRRORS=' + expected, out.getvalue().splitlines())
            show.return_value = []
            with contextlib.redirect_stdout(io.StringIO()) as out:
                m.main(['--preflight', 'monitoring'])
                self.assertNotIn('MISSING_MIRRORS=', out.getvalue())

    def test_preflight_rejects_a_different_workspace_before_querying_it(self):
        client = Mock()
        client.list_all.return_value = [{'id': str(uuid.uuid4()), 'displayName': 'Example'}]
        with patch.object(m.bootstrap, 'FabricClient', return_value=client), self.assertRaisesRegex(m.Error, 'workspace ID'):
            m.main(['--preflight', 'apps', '--workspace', 'Example', '--workspace-id', TARGET['workspaceId']])
        client.opener.open.assert_not_called()

    def test_app_preflight_stops_on_incompatible_roster_before_reading_user_data(self):
        client = Mock()
        client.kusto_token_provider.return_value = 'test-token'
        frames = [{'FrameType': 'DataSetHeader'},
                  {'TableKind': 'PrimaryResult', 'Columns': [{'ColumnName': 'UserId', 'ColumnType': 'string'}],
                   'Rows': []},
                  {'FrameType': 'DataSetCompletion', 'HasErrors': False}]
        client.opener.open.return_value = io.StringIO(json.dumps(frames))
        with patch.object(m.bootstrap, 'FabricClient', return_value=client), \
                patch.object(m, 'resolve', return_value=(TARGET, 'https://example.kusto.fabric.microsoft.com')), \
                self.assertRaisesRegex(m.Error, 'OnCallRoster'):
            m.main(['--preflight', 'apps'])
        query = json.loads(client.opener.open.call_args.args[0].data)
        self.assertEqual(query['csl'], 'OnCallRoster | take 0')
        self.assertTrue(query['properties']['Options']['request_readonly'])
        client.execute_schema_commands.assert_not_called()

    def test_oncall_setup_verifies_database_access_before_granting_only_roster_ingestion(self):
        uri = 'https://example.kusto.fabric.microsoft.com'
        principal, tenant = str(uuid.uuid4()), str(uuid.uuid4())
        args = ['--workspace-id', TARGET['workspaceId'], '--database', 'DB-demo', '--tenant-id', tenant,
                '--setup-oncall', principal]
        with patch.object(m.bootstrap, 'FabricClient', side_effect=AssertionError):
            m.main(args)
        for kind, prefix in (('Group', 'aadgroup'), ('User', 'aaduser')):
            with self.subTest(kind=kind), patch.object(m.bootstrap, 'FabricClient') as factory, \
                    patch.object(m, 'resolve', return_value=(TARGET, uri)), patch.object(m, 'preflight') as check, \
                    patch.object(m.bootstrap, 'kusto_rows') as read:
                read.side_effect = [[{'Count': n}] for n in (0, 1, 0, 1)]
                m.main([*args, '--oncall-principal-type', kind, '--apply'])
                client = factory.return_value
                check.assert_called_once_with(client, uri, 'DB-demo', ['apps'])
                commands = [command for call in client.execute_schema_commands.call_args_list for command in call.args[2]]
                self.assertEqual([c.split(' (')[0] for c in commands[:-2]], [
                    f'.create-merge table {name}' for name in (
                        'OnCallRoster', 'OnCallTeams', 'OnCallEscalationPolicies', 'OnCallSchedules',
                        'OnCallPages', 'OnCallPageEvents')
                ])
                identity = f"('{prefix}={principal};{tenant}')"
                self.assertEqual(commands[-2:], [
                    f".add database ['DB-demo'] viewers {identity} skip-results",
                    f".add table OnCallRoster ingestors {identity} skip-results",
                ])
                queries = [call.args[3] for call in read.call_args_list]
                self.assertEqual(len(queries), 4)
                self.assertIn("DB-demo Viewer", queries[1])
                self.assertIn('Role =~ strcat("Database ", current_database(), " Viewer")', queries[1])
                self.assertIn("OnCallRoster Ingestor", queries[3])
                self.assertNotIn("current_database()", queries[3])
                for call in read.call_args_list:
                    self.assertTrue(call.kwargs['mgmt'])
                    self.assertIn(f'tostring(PrincipalObjectId) =~ "{principal}"', call.args[3])
                    self.assertIn(f'PrincipalFQN startswith "{prefix}="', call.args[3])

    def test_oncall_setup_skips_verified_grants_and_stops_on_missing_or_invalid_readback(self):
        args = ['--workspace-id', TARGET['workspaceId'], '--tenant-id', str(uuid.uuid4()),
                '--setup-oncall', str(uuid.uuid4()), '--apply']
        for counts, failure, writes in (((1, 1), None, 0), ((0, 0), 'Viewer', 1),
                                        ((1, 0, 0), 'Ingestor', 1), ((True,), 'Viewer', 0)):
            with self.subTest(counts=counts), patch.object(m.bootstrap, 'FabricClient') as factory, \
                    patch.object(m, 'resolve', return_value=(TARGET, 'https://example.kusto.fabric.microsoft.com')), \
                    patch.object(m, 'preflight'), patch.object(m.bootstrap, 'kusto_rows') as read:
                read.side_effect = [[{'Count': n}] for n in counts]
                if failure:
                    with self.assertRaisesRegex(m.Error, failure):
                        m.main(args)
                else:
                    m.main(args)
                calls = factory.return_value.execute_schema_commands.call_args_list
                self.assertEqual(sum(c.startswith('.add ') for call in calls for c in call.args[2]), writes)

    def test_reconcile_stages_stable_ids_and_requires_exact_reviewed_contacts(self):
        client = FakeFabric()
        stopped = m.render(TARGET, DEST)
        enabled = m.render(TARGET, DEST, True)
        with self.assertRaisesRegex(m.Error, 'Stage'):
            m.reconcile(client, TARGET, 'test', enabled)
        m.reconcile(client, TARGET, 'test', stopped)
        later = copy.deepcopy(stopped)
        later[1]['payload']['queryParameters'][0]['value'] = 'advanced'
        m.reconcile(client, TARGET, 'test', later)
        self.assertEqual(client.writes, 1)
        self.assertEqual(len({e['uniqueIdentifier'] for e in stopped}), len(stopped))
        sources = [e['payload'] for e in stopped if e['type'] == 'kqlSource-v1']
        self.assertEqual(len(sources), 4)
        for source in sources:
            self.assertEqual(source['eventhouseItem']['itemId'], TARGET['databaseItemId'])
            self.assertIn('endTime - 1ms', source['query']['queryString'])
            self.assertNotIn('series_fir', source['query']['queryString'])
        bindings = []
        for rule in m.rules(stopped):
            self.assertFalse(rule['settings']['shouldRun'])
            steps = json.loads(rule['instance'])['steps']
            self.assertEqual(steps[1]['rows'][1]['kind'], 'NumberValueCondition')
            bindings.append(steps[-1]['rows'][0]['kind'])
        self.assertEqual(bindings.count('TeamsMessage'), 4)
        self.assertEqual(bindings.count('EmailMessage'), 4)
        changed = m.render(TARGET, dict(DEST, teams=['other@example.invalid']), True)
        with self.assertRaisesRegex(m.Error, 'Stage'):
            m.reconcile(client, TARGET, 'test', changed)
        m.reconcile(client, TARGET, 'test', enabled)
        m.reconcile(client, TARGET, 'test', stop=True)
        self.assertEqual(client.writes, 3)
        client.item['description'] = 'manual'
        with self.assertRaisesRegex(m.Error, 'unmanaged'):
            m.reconcile(client, TARGET, 'test', stopped)

    def test_fabric_kql_source_default_verifies_and_retry_does_not_rewrite(self):
        client = FakeFabric()
        stopped = m.render(TARGET, DEST)
        persisted = copy.deepcopy(stopped)
        for entity in persisted:
            if entity['type'] == 'kqlSource-v1':
                entity['payload']['runSettings']['isStopped'] = False
        with patch.object(m, 'read_entities', return_value=persisted):
            m.reconcile(client, TARGET, 'test', stopped)
            m.reconcile(client, TARGET, 'test', stopped)
        self.assertEqual(client.writes, 1)

    def test_persisted_source_or_rule_changes_still_block_setup_and_report_rule_state(self):
        stopped = m.render(TARGET, DEST)
        for change in ({'isStopped': True}, {'isStopped': 0}, {'executionIntervalInSeconds': 600}):
            persisted = copy.deepcopy(stopped)
            source = next(e['payload'] for e in persisted if e['type'] == 'kqlSource-v1')
            source['runSettings'].update(change)
            with self.subTest(change=change), patch.object(m, 'read_entities', return_value=persisted), \
                    self.assertRaisesRegex(m.Error, 'returned rules are stopped'):
                m.reconcile(FakeFabric(), TARGET, 'test', stopped)

        persisted = copy.deepcopy(stopped)
        m.rules(persisted)[0]['settings']['shouldRun'] = True
        client = FakeFabric()
        with patch.object(m, 'read_entities', return_value=persisted):
            with self.assertRaisesRegex(m.Error, 'Persisted definition differs.*stop unexpected running rules'):
                m.reconcile(client, TARGET, 'test', stopped)
            with self.assertRaisesRegex(m.Error, 'Disable running rules'):
                m.reconcile(client, TARGET, 'test', stopped)
        self.assertEqual(client.writes, 1)

    def test_unverified_rule_state_blocks_readback_and_retry_without_rewriting(self):
        stopped = m.render(TARGET, DEST)
        original = m.rules(stopped)[0]['settings']
        for fields in ({}, {'settings': None}, {'settings': []}, {'settings': {}},
                       {'settings': dict(original, shouldRun=0)}, {'settings': dict(original, shouldRun='false')}):
            persisted = copy.deepcopy(stopped)
            rule = m.rules(persisted)[0]
            del rule['settings']
            rule.update(fields)
            client = FakeFabric()
            with self.subTest(fields=fields), patch.object(m, 'read_entities', return_value=persisted):
                for _ in range(2):
                    with self.assertRaisesRegex(m.Error, 'Rule state unverified'):
                        m.reconcile(client, TARGET, 'test', stopped)
                self.assertEqual(client.writes, 1)

    def test_canary_is_one_shot_and_requires_two_independent_receipts(self):
        with patch.object(m, 'contacts', return_value=DEST), self.assertRaisesRegex(m.Error, 'isolated'):
            m.isolated_contacts()
        with patch.object(m.time, 'time', return_value=100), patch.object(m.secrets, 'token_hex', side_effect=['a'*16, 'b'*16]):
            canary = m.render(TARGET, DEST, True, True)
        self.assertEqual(len(m.rules(canary)), 2)
        query = canary[1]['payload']['query']['queryString']
        self.assertNotIn('Aiops', query)
        self.assertIn('Timestamp < endTime', query)
        client = FakeFabric()
        m.reconcile(client, TARGET, 'test', canary, canary=True)
        with self.assertRaisesRegex(m.Error, 'armed'):
            m.reconcile(client, TARGET, 'test', canary, canary=True)
        with patch.object(m.time, 'time', return_value=800), patch.object(m, 'isolated_contacts', return_value=DEST):
            with patch.object(m.getpass, 'getpass', side_effect=['a'*16, 'wrong']), self.assertRaisesRegex(m.Error, 'Unverified'):
                m.reconcile(client, TARGET, 'test', canary=True, verify=True)
            self.assertEqual(client.writes, 1)
            with patch.object(m.getpass, 'getpass', side_effect=['a'*16, 'b'*16]):
                m.reconcile(client, TARGET, 'test', canary=True, verify=True)
        self.assertFalse(any(r['settings']['shouldRun'] for r in m.rules(m.read_entities(client, 'test'))))

    def test_no_data_is_a_real_row_but_truncation_and_cancellation_fail(self):
        columns = ['Timestamp', 'Source', 'Service', 'Signal', 'State', 'Value', 'Notify']
        frames = [{'FrameType': 'DataSetHeader'},
                  {'TableKind': 'PrimaryResult', 'Columns': [{'ColumnName': n} for n in columns],
                   'Rows': [['time', 'AppRequests', '*', 'error-rate', 'no-data', None, 1]]},
                  {'FrameType': 'DataSetCompletion', 'HasErrors': False}]
        self.assertIsNone(m.check_frames(frames)[0][5])
        for bad in (frames[:-1], [*frames[:-1], dict(frames[-1], HasErrors=True)],
                    [*frames[:-1], dict(frames[-1], Cancelled=True)], [frames[0], dict(frames[1], Rows=[]), frames[-1]]):
            with self.assertRaises(m.Error):
                m.check_frames(bad)

    def test_watchdog_does_not_need_a_successful_query_to_report_an_error(self):
        with patch.object(m, 'probe', side_effect=TimeoutError('private')) as probe, \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(m.Error):
            m.watch(Mock(), 'unused', 'unused')
        self.assertEqual(probe.call_count, 4)
        self.assertEqual(out.getvalue().count('AIOPS_QUERY_ERROR'), 4)
        self.assertNotIn('private', out.getvalue())
        self.assertNotIn('AIOPS_WATCH_OK', out.getvalue())
