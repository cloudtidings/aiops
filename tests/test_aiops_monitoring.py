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
        frames = [{'FrameType': 'DataSetHeader'},
                  {'TableKind': 'PrimaryResult', 'Columns': [{'ColumnName': 'Count', 'ColumnType': 'long'}],
                   'Rows': [[0]]},
                  {'FrameType': 'DataSetCompletion', 'HasErrors': False}]
        client.opener.open.side_effect = lambda *_args, **_kwargs: io.StringIO(json.dumps(frames))
        with patch.object(m.bootstrap, 'FabricClient', return_value=client), \
                patch.object(m, 'resolve', return_value=(TARGET, 'https://example.kusto.fabric.microsoft.com')):
            m.main(['--preflight', 'monitoring'])
            queries = [json.loads(call.args[0].data) for call in client.opener.open.call_args_list]
            self.assertEqual(len(queries), 3)
            for name in ('AppRequests', 'AppTraces', 'ContainerLogV2'):
                query = next(q for q in queries if f"external_table('{name}')" in q['csl'])
                self.assertTrue(query['properties']['Options']['request_readonly'])
                self.assertIn('take 1 | count', query['csl'])
            frames[-1]['HasErrors'] = True
            with self.assertRaisesRegex(m.Error, 'AppRequests'):
                m.main(['--preflight', 'monitoring'])
        client.execute_schema_commands.assert_not_called()
        client.mutate.assert_not_called()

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
