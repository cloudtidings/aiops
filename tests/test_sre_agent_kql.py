"""Checks SRE Agent, monitoring and mirrored RUM functions against their KQL contracts.

The static tests read both files. The analyzer tests run tests/kql_check, which parses and binds the actual
function definitions with Kusto.Language (tables from fabric/schema.kql), so the columns each function returns
come from the source of truth and not from a stub. They need the .NET SDK and NuGet access. Without them the
analyzer tests skip, unless AIOPS_REQUIRE_KQL_CHECK=1 (set in CI), which turns a skip into a failure.
"""

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('setup_sre', ROOT / 'scripts/setup-sre-agent.py')
s = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(s)
SRE = (ROOT / 'fabric/sre-agent.kql').read_text(encoding='utf-8')
MONITORING = (ROOT / 'fabric/aiops-monitoring.kql').read_text(encoding='utf-8')
PROJECT = ROOT / 'tests/kql_check'
TEXT_BEARING = {'Body', 'SpanName', 'ResourceAttributes', 'LogsAttributes', 'TraceAttributes', 'Detail', 'Message', 'LogMessage'}
LEDGER_ONLY = {'RequestedBy', 'Nonce', 'AgentHost'}


def functions(text):
    """Maps function name to its definition text. Comment lines are dropped so only code is checked."""
    found = {}
    for block in re.split(r'\n(?=\.)', text.replace('\r\n', '\n')):
        match = re.match(r'\.create-or-alter function\b.*?\)\s+(\w+)\(', block.split('\n')[0])
        if match:
            found[match.group(1)] = '\n'.join(line for line in block.split('\n') if not line.lstrip().startswith('//'))
    return found


AGENT_TOOLS = [name for name in functions(SRE) if name.startswith(('SreAgent', 'OpsAgent')) and not name.startswith('SreAgentInvestigations')]


class StaticTests(unittest.TestCase):
    def test_the_monitoring_file_still_offers_the_functions_this_file_builds_on(self):
        names = functions(MONITORING)
        for name in ('AiopsLogs', 'AiopsRequests', 'AiopsRequestSources'):
            self.assertIn(name, names)
        self.assertIn('Finite=', names['AiopsLogs'])
        self.assertIn('AiopsRequestSources(lookback)', names['AiopsRequests'])
        self.assertIn('arg_max(Priority', names['AiopsRequests'], 'AiopsRequests is the deduplicated view')

    def test_freshness_reads_every_request_copy_and_aggregates_read_the_deduplicated_view(self):
        freshness = functions(SRE)['SreAgentFreshness']
        self.assertIn('AiopsRequestSources(', freshness)
        self.assertNotIn('AiopsRequests(', freshness, 'the deduplicated view hides mirrored copies from source health')
        for name in ('SreAgentServiceHealth', 'SreAgentErrorHotspots', 'SreAgentSlowestRequests', 'SreAgentRequestWindow', 'SreAgentTrace', 'OpsAgentIncidentBins'):
            body = functions(SRE)[name]
            self.assertIn('AiopsRequests(', body, name)
            self.assertNotIn('AiopsRequestSources(', body, name)

    def test_every_agent_tool_excludes_finite_demo_rows_and_clamps_its_window(self):
        self.assertEqual(len(AGENT_TOOLS), 8)
        for name in AGENT_TOOLS:
            body = functions(SRE)[name]
            sources = re.findall(r'\bAiops(?:Logs|Requests|RequestSources)\(', body)
            self.assertEqual(len(re.findall(r'where not\(Finite\)', body)), len(sources), name)
            self.assertIn('7d', body, f'{name} must bound its time window')

    def test_no_agent_function_returns_message_text_or_attribute_bags(self):
        self.assertNotIn('substring(', SRE)
        for name in AGENT_TOOLS:
            code = functions(SRE)[name].replace('strlen(Body)', '')
            self.assertNotRegex(code, r'\b(Body|SpanName|ResourceAttributes|LogsAttributes|TraceAttributes)\b', f'{name} may only measure Body')

    def test_a_rate_is_null_unless_every_outcome_is_known(self):
        for name in ('SreAgentServiceHealth', 'SreAgentRequestWindow'):
            body = functions(SRE)[name]
            self.assertIn('Unknown=countif(isnull(Failed))', body, name)
            self.assertRegex(body, r'ErrorRatePct=iff\(Unknown == 0, round\(100\.0 \* Failed / Requests, 2\), real\(null\)\)', name)
            self.assertIn("'unknown-outcome'", body, name)
        incidents = functions(SRE)['OpsAgentIncidentBins']
        self.assertRegex(incidents, r'ErrorRatePct=iff\(RequestCount > 0 and UnknownRequests == 0, round\(100\.0 \* FailedRequests / RequestCount, 2\), real\(null\)\)')
        self.assertIn('UnclassifiedLogs=countif(isnull(SeverityNumber))', incidents)
        self.assertIn('UnknownRequests=countif(isnull(Failed))', functions(SRE)['SreAgentErrorHotspots'])
        self.assertIn("'invalid-data'", functions(SRE)['SreAgentFreshness'])

    def test_no_function_depends_on_a_hardcoded_database(self):
        self.assertNotIn('Observability', SRE)
        self.assertNotRegex(SRE, r'database\(')


class AnalyzerTests(unittest.TestCase):
    result = None
    reason = None
    dotnet = None
    env = None

    @classmethod
    def setUpClass(cls):
        cls.dotnet = shutil.which('dotnet')
        if not cls.dotnet:
            cls.reason = 'the .NET SDK is not installed'
            return
        cls.env = dict(os.environ, DOTNET_NOLOGO='1', DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_SKIP_FIRST_TIME_EXPERIENCE='1')
        build = subprocess.run([cls.dotnet, 'build', str(PROJECT), '-c', 'Release', '-nologo', '-v', 'q'],
                               capture_output=True, text=True, timeout=900, env=cls.env)
        if build.returncode:
            cls.reason = 'the analyzer did not build (NuGet access is needed): ' + (build.stdout + build.stderr)[-400:]
            return
        run = cls.analyze(ROOT)
        if run.returncode:
            raise AssertionError('The KQL analyzer reported errors in the real definitions: ' + run.stderr[-1200:])
        cls.result = json.loads(run.stdout)['functions']

    @classmethod
    def analyze(cls, root, *omit):
        return subprocess.run([cls.dotnet, 'run', '--project', str(PROJECT), '-c', 'Release', '--no-build', '--', str(root), *omit],
                              capture_output=True, text=True, timeout=300, env=cls.env)

    def analyze_copy(self, transform=lambda name, text: text):
        """Runs the analyzer on a temporary copy of the KQL files, each passed through transform."""
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'fabric').mkdir()
            for name in ('schema.kql', 'aiops-monitoring.kql', 'sre-agent.kql', 'rum-mirror.kql'):
                text = (ROOT / 'fabric' / name).read_text(encoding='utf-8')
                (Path(folder) / 'fabric' / name).write_text(transform(name, text), encoding='utf-8')
            return self.analyze(folder)

    def setUp(self):
        if self.result is None:
            if os.environ.get('AIOPS_REQUIRE_KQL_CHECK') == '1':
                self.fail('AIOPS_REQUIRE_KQL_CHECK=1 but ' + str(self.reason))
            self.skipTest(str(self.reason))

    def columns(self, name):
        return {column: kind for column, kind in self.result[name]['columns']}

    def test_the_analyzer_really_fails_on_broken_definitions(self):
        baseline = self.analyze_copy()
        self.assertEqual((baseline.returncode, baseline.stderr), (0, ''), 'a faithful copy must pass, or the cases below prove nothing')
        cases = {
            'a function is renamed away': (lambda name, text: text.replace('AiopsRequestSources(', 'AiopsRequestSourcez(') if name == 'sre-agent.kql' else text,
                                           'SreAgentFreshness'),
            'a column no longer exists': (lambda name, text: text.replace('not(Finite)', 'not(FiniteMissing)') if name == 'sre-agent.kql' else text,
                                          'SreAgentSlowestRequests'),
            'the monitoring contract drops Finite': (lambda name, text: re.sub(r'\bFinite\b', 'Demo', text) if name == 'aiops-monitoring.kql' else text,
                                                     'SreAgent'),
            'required OTel logs are missing': (lambda name, text: text.replace('OTELLogs', 'MissingLogs') if name == 'schema.kql' else text,
                                              'AiopsLogs'),
            'registered mirror lacks a column': (lambda name, text: text.replace('tostring(Message)', 'tostring(MissingMessage)') if name == 'aiops-monitoring.kql' else text,
                                                'AiopsLogs'),
        }
        for label, (transform, expected) in cases.items():
            run = self.analyze_copy(transform)
            self.assertEqual(run.returncode, 2, label)
            self.assertIn(expected, run.stderr, label)
            self.assertIn('aiops-monitoring.kql' if expected == 'AiopsLogs' else 'sre-agent.kql', run.stderr, label)
            self.assertTrue(json.loads(run.stdout)['functions'], label)

    def test_a_definition_that_cannot_be_parsed_stops_the_analyzer(self):
        run = self.analyze_copy(lambda name, text: text.replace('SreAgentTrace(', 'SreAgentTrace(((', 1) if name == 'sre-agent.kql' else text)
        self.assertNotEqual(run.returncode, 0)

    def test_every_real_function_binds_without_errors(self):
        for name in ('AiopsLogs', 'AiopsRequests', 'AiopsRequestSources', *functions(SRE)):
            self.assertIn(name, self.result)
            self.assertEqual(self.result[name]['errors'], [], name)

    def test_rum_mirror_binds_against_shortcuts_and_preserves_the_dashboard_schema(self):
        # Kusto.Language also accepts bare external table names; Eventhouse shortcuts require external_table().
        body = functions((ROOT / 'fabric/rum-mirror.kql').read_text(encoding='utf-8'))['RUMEvents']
        self.assertCountEqual(re.findall(r"\bexternal_table\('(\w+)'\)", body), (
            'AppEvents', 'AppPageViews', 'AppBrowserTimings', 'AppDependencies', 'AppExceptions',
        ))
        self.assertEqual(self.columns('RUMEvents'), {
            'Timestamp': 'datetime', 'Type': 'string', 'Properties': 'dynamic', 'Record': 'dynamic',
        })

    def test_app_monitoring_and_agent_schemas_are_stable_as_mirrors_appear(self):
        for missing in (('AppRequests', 'AppTraces', 'ContainerLogV2'), ('AppRequests',), ('AppTraces', 'ContainerLogV2')):
            with self.subTest(missing=missing):
                run = self.analyze(ROOT, *missing)
                self.assertEqual(run.returncode, 0, run.stderr)
                result = json.loads(run.stdout)
                self.assertTrue(set(missing).isdisjoint(result['tables']))
                self.assertEqual(result['functions'], self.result)

    def test_the_contract_the_setup_script_requires_matches_what_monitoring_really_returns(self):
        for name, expected in s.CONTRACT_FUNCTIONS.items():
            actual = self.columns(name)
            for column, kind in expected.items():
                self.assertEqual(actual.get(column), kind, f'{name}.{column}')

    def test_the_contract_check_accepts_the_real_column_order_that_a_prefix_check_would_reject(self):
        real = {name: self.result[name]['columns'] for name in s.CONTRACT_FUNCTIONS}
        self.assertNotEqual([c for c, _ in real['AiopsRequests']][:3], ['Timestamp', 'Source', 'Service'], 'arg_max reorders the columns')

        def kusto(client, uri, database, text, mgmt=False):
            if text.startswith('.show functions'):
                return [{'Name': name} for name in real]
            name = text.split('(')[0]
            return [{'ColumnName': c, 'ColumnType': t} for c, t in real[name]]
        with patch.object(s, 'kusto', kusto):
            s.require_contract(None, 'https://example.invalid', 'AIops')

    def test_agent_tools_return_only_metadata_and_known_outcomes(self):
        for name in AGENT_TOOLS:
            columns = set(self.columns(name))
            self.assertEqual(columns & TEXT_BEARING, set(), name)
            self.assertEqual(columns & LEDGER_ONLY, set(), name)
        self.assertEqual(self.columns('SreAgentLogWindow')['BodyChars'], 'long')
        self.assertNotIn('Detail', self.columns('SreAgentTrace'))
        effective = set(self.columns('SreAgentInvestigationsEffective'))
        self.assertEqual(effective & LEDGER_ONLY, set())

    def test_freshness_reports_unknown_data_and_per_source_state(self):
        columns = self.columns('SreAgentFreshness')
        self.assertEqual({k: columns[k] for k in ('Signal', 'Source', 'Rows', 'UnknownRows', 'State')},
                         {'Signal': 'string', 'Source': 'string', 'Rows': 'long', 'UnknownRows': 'long', 'State': 'string'})
        for name in ('SreAgentServiceHealth', 'SreAgentRequestWindow'):
            columns = self.columns(name)
            self.assertEqual((columns['Unknown'], columns['ErrorRatePct'], columns['DataState']), ('long', 'real', 'string'), name)
        incidents = self.columns('OpsAgentIncidentBins')
        self.assertEqual((incidents['UnknownRequests'], incidents['UnclassifiedLogs'], incidents['ErrorRatePct']), ('long', 'long', 'real'))

    def test_the_ops_agent_instructions_name_exactly_the_real_output_columns(self):
        text = s.read_prompt('ops-agent-instructions.md')
        section = text.split('Field mapping definitions', 1)[1].split('Materialization query', 1)[0]
        mapped = re.findall(r'^- (\w+) = ', section, re.M)
        self.assertEqual(sorted(mapped), sorted(self.columns('OpsAgentIncidentBins')))


if __name__ == '__main__':
    unittest.main()
