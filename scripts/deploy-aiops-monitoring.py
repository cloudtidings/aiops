#!/usr/bin/env python3
"""Offline by default. Prepare on-call access, install KQL, manage Reflex rules or run a read-only probe."""

import argparse
import base64
import copy
import getpass
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('bootstrap', ROOT / 'scripts/bootstrap-fabric.py')
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)
Error = bootstrap.FabricError
PART = 'ReflexEntities.json'
OWNER = 'Managed by RTI AIOps monitoring: '
GROUPS = ('AiopsFreshness', 'AiopsPerformance', 'AiopsLogErrors', 'AiopsCollector')
PARAMS = 'declare query_parameters(startTime:datetime, endTime:datetime);\n'


def source_query(name):
    return PARAMS + f"""{name}(endTime - 1ms)
| where Timestamp >= startTime and Timestamp < endTime
| project Timestamp, Source, Service, Signal, State, Value,
    Notify=iff(State in ('breach','stale','stopped','invalid-data','no-data'), 1, 0)"""


def contacts(test=False):
    prefix = 'AIOPS_TEST_' if test else 'AIOPS_'
    result = {}
    for channel in ('teams', 'email'):
        key = prefix + channel.upper()
        values = sorted(set(v.strip().lower() for v in os.environ.get(key, '').split(',')))
        if any(not re.fullmatch(r'[^@\s,;<>]+@[\w.-]+\.[a-z]{2,}', v)
               or v.endswith(('.invalid', '.example', '.test')) for v in values):
            raise Error(f'Supply approved, comma-separated addresses in {key}.')
        result[channel] = values
    return result


def isolated_contacts():
    prod, test = contacts(), contacts(True)
    if set(prod['teams'] + prod['email']).intersection(test['teams'] + test['email']):
        raise Error('Test recipients must be isolated from all production recipients.')
    return test


def render(target, destinations, start=False, canary=False):
    now = int(time.time() * 1000)
    groups = [{'name': name, 'query': source_query(name)} for name in GROUPS]
    challenges = None
    if canary:
        # Only one advancing source interval can contain this future instant.
        due = now + 600_000
        groups = [{'name': 'Delivery canary', 'query': PARAMS +
                   f'print Timestamp=unixtime_milliseconds_todatetime({due}), Notify=1\n'
                   '| where Timestamp >= startTime and Timestamp < endTime and now() < Timestamp + 20m'}]
        challenges = {key: secrets.token_hex(8) for key in ('teams', 'email')}
    data = dict(target=target, contacts=destinations, groups=groups, start=start, now=now, challenges=challenges)
    result = subprocess.run(['node', str(ROOT / 'scripts/monitoring-reflex.mjs')],
                            input=json.dumps(data), text=True, capture_output=True, timeout=30)
    if result.returncode:
        raise Error('Reflex rendering failed. Use Node 24+ and the shared on-call exporter.')
    return json.loads(result.stdout)


def resolve(client, args):
    def lookup(path, name):
        item = bootstrap.unique_named(client.list_all(path), name)
        if not item:
            raise Error(f'Missing or inaccessible target: {name}.')
        return item['id']

    workspace = lookup('/workspaces', args.workspace)
    if args.workspace_id and workspace.lower() != args.workspace_id:
        raise Error('The monitoring workspace name does not match the requested workspace ID.')
    base = '/workspaces/' + workspace
    eventhouse = lookup(base + '/eventhouses', args.eventhouse)
    database = lookup(base + '/kqlDatabases', args.database)
    _, _, item = client.request('GET', base + '/kqlDatabases/' + database)
    properties = item['properties']
    if properties.get('parentEventhouseItemId') != eventhouse:
        raise Error('KQL database is not a child of the selected Eventhouse.')
    uri = properties['queryServiceUri']
    bootstrap.kusto_management_url(uri)
    return {'workspaceId': workspace, 'databaseItemId': database}, uri


def primary_result(frames):
    if not isinstance(frames, list) or not frames or not all(isinstance(f, dict) for f in frames):
        raise Error('Missing query response.')
    completion = frames[-1]
    if (frames[0].get('FrameType') != 'DataSetHeader' or completion.get('FrameType') != 'DataSetCompletion'
            or completion.get('HasErrors') is not False
            or completion.get('Cancelled') or any(f.get('OneApiErrors') or f.get('error') for f in frames)):
        raise Error('Incomplete, cancelled or failed query.')
    primary = [f for f in frames if f.get('TableKind') == 'PrimaryResult']
    if (len(primary) != 1 or not isinstance(primary[0].get('Columns'), list)
            or not isinstance(primary[0].get('Rows'), list)):
        raise Error('Expected one complete Kusto result table.')
    return primary[0]


def check_frames(frames):
    table = primary_result(frames)
    names = ['Timestamp', 'Source', 'Service', 'Signal', 'State', 'Value', 'Notify']
    if [c['ColumnName'] for c in table['Columns']] != names:
        raise Error('Unexpected monitoring result schema.')
    rows = table['Rows']
    if not rows or any(len(row) != len(names) or not all(row[:5]) or row[6] not in (0, 1)
                       or (row[5] is None and row[4] not in ('invalid-data', 'no-data'))
                       or row[4] not in ('no-data', 'invalid-data', 'breach', 'stale', 'stopped', 'ok', 'low-volume')
                       for row in rows):
        raise Error('Missing or malformed monitoring status rows.')
    return rows


def query_frames(client, uri, database, csl):
    url = bootstrap.kusto_management_url(uri).removesuffix('/v1/rest/mgmt') + '/v2/rest/query'
    body = {'db': database, 'csl': csl, 'properties': {'Options': {
        'request_readonly': True, 'servertimeout': '00:00:40', 'results_progressive_enabled': False}}}
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
        'Authorization': 'Bearer ' + client.kusto_token_provider(), 'Content-Type': 'application/json'})
    with client.opener.open(request, timeout=50) as response:
        return json.load(response)


def probe(client, uri, database, name):
    csl = source_query(name).replace(PARAMS, 'let endTime=now()-2m; let startTime=endTime-5m;\n')
    return check_frames(query_frames(client, uri, database, csl))


def oncall_tables():
    commands = bootstrap.split_schema_commands((ROOT / 'fabric/oncall.kql').read_text(encoding='utf-8'))
    tables = []
    for command in commands:
        match = re.fullmatch(r'\.create-merge table (OnCall\w+) \((.+)\)', command)
        if not match:
            raise Error('Expected on-call table definitions in fabric/oncall.kql.')
        name, schema = match.groups()
        fields = [tuple(part.strip() for part in field.split(':')) for field in schema.split(',')]
        tables.append((command, name, fields))
    expected = {'OnCallRoster', 'OnCallTeams', 'OnCallEscalationPolicies', 'OnCallSchedules',
                'OnCallPages', 'OnCallPageEvents'}
    if len(tables) != len(expected) or {name for _, name, _ in tables} != expected:
        raise Error('Expected exactly one definition for each on-call table in fabric/oncall.kql.')
    return tables


def preflight(client, uri, database, stages):
    def read(name, csl):
        try:
            table = primary_result(query_frames(client, uri, database, csl))
            return [(c['ColumnName'], c['ColumnType']) for c in table['Columns']], table['Rows']
        except Error as exc:
            raise Error(f'Cannot read {name}: {exc}') from exc
        except urllib.error.HTTPError as exc:
            exc.close()
            raise Error(f'Cannot read {name} (HTTP {exc.code}). Check the schema and deployment identity permissions.') from exc
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
            raise Error(f'Cannot verify {name}: incomplete or invalid Kusto response ({type(exc).__name__}).') from exc

    if 'apps' in stages:
        for _, name, expected in oncall_tables():
            # The app appends by column position. Request the schema without retrieving roster data.
            actual, rows = read(name, f'{name} | take 0')
            if actual != expected or rows:
                raise Error(f'{name} must match fabric/oncall.kql in column order and types.')

    missing_mirrors = []
    if 'monitoring' in stages:
        def check_source(name, query):
            fields, rows = read(name, query + ' | take 1 | count')
            if fields != [('Count', 'long')] or rows not in ([[0]], [[1]]) or type(rows[0][0]) is not int:
                raise Error(f'Unexpected read check result for {name}.')

        sources = {'AppRequests': 'DurationMs, Success', 'AppTraces': 'Message', 'ContainerLogV2': 'LogMessage'}
        names = ', '.join(f"'{name}'" for name in sources)
        tables = bootstrap.kusto_rows(client, uri, database,
                                      f'.show external tables | where TableName in ({names}) | project TableName', mgmt=True)
        registered = {row.get('TableName') for row in tables}
        if len(registered) != len(tables) or not registered.issubset(sources):
            raise Error('Unexpected external table inventory.')
        for name, columns in sources.items():
            if name not in registered:
                missing_mirrors.append(name)
                print(f'{name}: not registered; combined queries will report no-data for this source.')
                continue
            check_source(name, f"external_table('{name}') | where TimeGenerated >= ago(15m) | project {columns}")
        for name, timestamp in (('OTELLogs', 'Timestamp'), ('OTELTraces', 'StartTime'), ('OTELMetrics', 'Timestamp')):
            check_source(name, f'{name} | where {timestamp} >= ago(15m)')
    print('Verified database prerequisites for the deployment identity: ' + ', '.join(stages))
    return missing_mirrors


def setup_oncall(client, uri, args):
    database = args.database
    commands = [command for command, _, _ in oncall_tables()]
    client.execute_schema_commands(uri, database, commands)
    preflight(client, uri, database, ['apps'])

    prefix = 'aadgroup' if args.oncall_principal_type == 'Group' else 'aaduser'
    principal = f'{prefix}={args.setup_oncall};{args.tenant_id}'

    def ensure_role(scope, role, label, named_label, role_expression='Role'):
        # Kusto can display a UPN instead of the supplied user UUID in PrincipalFQN.
        query = (f'.show {scope} principals\n'
                 f'| where {role_expression} in~ ("{label}", "{named_label}")\n'
                 f'| where tostring(PrincipalObjectId) =~ "{args.setup_oncall}"\n'
                 f'| where PrincipalFQN startswith "{prefix}="\n| count')

        def assigned():
            rows = bootstrap.kusto_rows(client, uri, database, query, mgmt=True)
            if len(rows) != 1 or type(rows[0].get('Count')) is not int or rows[0]['Count'] < 0:
                raise Error(f'Invalid {label} verification result.')
            return rows[0]['Count'] > 0

        if not assigned():
            client.execute_schema_commands(uri, database, [f".add {scope} {role} ('{principal}') skip-results"])
            if not assigned():
                raise Error(f'Fabric did not confirm {named_label} for the on-call principal. Check permissions and retry.')

    ensure_role(f"database ['{database}']", 'viewers', 'Database Viewer', f'Database {database} Viewer',
                bootstrap.database_role_expression('Viewer'))
    ensure_role('table OnCallRoster', 'ingestors', 'Table Ingestor', 'Table OnCallRoster Ingestor')
    print('Verified on-call Database Viewer and OnCallRoster Table Ingestor access.')


def watch(client, uri, database):
    failures = []
    for name in GROUPS:
        try:
            rows = probe(client, uri, database, name)
        except (Error, OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
            failures.append(name)
            reason = f'HTTP {exc.code}' if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            print(f'AIOPS_QUERY_ERROR {name} {reason}: check identity, capacity, schema and shortcuts.', flush=True)
        else:
            print(f'AIOPS_QUERY_OK {name} rows={len(rows)} no-data={sum(r[4] == "no-data" for r in rows)}', flush=True)
    if failures:
        raise Error('Unverified monitoring queries: ' + ', '.join(failures))
    print('AIOPS_WATCH_OK', flush=True)


def read_entities(client, path):
    result = client.mutate('POST', path + '/getDefinition', None, result=True)
    parts = [p for p in result['definition']['parts'] if p['path'] == PART]
    if len(parts) != 1 or parts[0]['payloadType'] != 'InlineBase64':
        raise Error('Missing Reflex definition.')
    return json.loads(base64.b64decode(parts[0]['payload'], validate=True))


def canonical(entities):
    result = sorted(copy.deepcopy(entities), key=lambda e: e['uniqueIdentifier'])
    for entity in result:
        payload = entity['payload']
        # Fabric adds this default to KQL sources, independently of each rule's shouldRun.
        settings = payload.get('runSettings')
        if entity['type'] == 'kqlSource-v1' and isinstance(settings, dict) and settings.get('isStopped') is False:
            del settings['isStopped']
        for parameter in payload.get('queryParameters', []):
            if parameter['type'] in ('DURATION_START', 'DURATION_END'):
                parameter.pop('value', None)
        definition = payload.get('definition', {})
        if 'instance' in definition:
            definition['instance'] = json.loads(definition['instance'])
    return result


def rules(entities):
    return [e['payload']['definition'] for e in entities if e['payload'].get('definition', {}).get('type') == 'Rule']


def rule_states(entities):
    settings = (rule.get('settings') for rule in rules(entities))
    states = [s.get('shouldRun') if isinstance(s, dict) else None for s in settings]
    # JSON numbers 0 and 1 compare equal to Python booleans but are not verified rule states.
    if not states or not all(isinstance(state, bool) for state in states):
        raise Error('Rule state unverified. Inspect and stop unexpected running rules immediately.')
    return states


def verify_receipts(entities, target, destinations):
    sources = [e['payload'] for e in entities if e['type'] == 'kqlSource-v1']
    if len(sources) != 1 or sources[0]['eventhouseItem']['itemId'] != target['databaseItemId']:
        raise Error('Wrong canary database.')
    due = re.search(r'unixtime_milliseconds_todatetime\((\d+)\)', sources[0]['query']['queryString'])
    if not due or not 0 <= time.time()*1000 - int(due[1]) < 3_600_000:
        raise Error('Canary not due or older than one hour. Run a fresh delivery test.')
    tokens = {}
    for rule in rules(entities):
        steps = json.loads(rule['instance'])['steps']
        action = next(s for s in steps if s['name'] == 'ActStep')['rows'][0]
        channel, key = {'TeamsMessage': ('teams', 'recipients'), 'EmailMessage': ('email', 'sentTo')}[action['kind']]
        args = {a['name']: a for a in action['arguments']}
        if [v['value'] for v in args[key]['values']] != destinations[channel]:
            raise Error('Test contacts have changed. Run a new delivery test.')
        tokens[channel] = args['optionalMessage']['values'][0]['value'].split('Receipt: ')[-1]
    if set(tokens) != {'teams', 'email'} or not all(re.fullmatch('[a-f0-9]{16}', v) for v in tokens.values()):
        raise Error('Missing canary receipt challenges.')
    for channel, expected in tokens.items():
        if not secrets.compare_digest(getpass.getpass(f'Code received via test {channel}: ').strip(), expected):
            raise Error(f'Unverified {channel} receipt. Production rules unchanged.')


def reconcile(client, target, app, desired=None, *, canary=False, stop=False, verify=False):
    base = '/workspaces/' + target['workspaceId'] + '/items'
    suffix = 'delivery canary' if canary else 'monitoring'
    name = f'{app} - {suffix}'
    owner = OWNER + name
    item = bootstrap.unique_named(client.list_all(base), name, case_sensitive=False)
    if item and (item['type'] != 'Reflex' or item.get('description') != owner):
        raise Error('Same-name unmanaged item. Refusing to overwrite it.')
    requested_running = desired is not None and any(rule_states(desired))
    enabling = not canary and requested_running
    if not item and enabling:
        raise Error('Stage and review stopped rules before enabling.')
    if not item and (stop or verify):
        raise Error(f'No managed {suffix} item to inspect.')
    if item:
        path = base + '/' + item['id']
        current = read_entities(client, path)
        sources = [e['payload']['eventhouseItem'] for e in current if e['type'] == 'kqlSource-v1']
        if not sources or any(s['itemId'] != target['databaseItemId']
                              or s['workspaceId'] != target['workspaceId'] for s in sources):
            raise Error('Unexpected managed definition or target. Inspect the item.')
        current_running = any(rule_states(current))
        if verify:
            verify_receipts(current, target, isolated_contacts())
        if stop or verify:
            desired = copy.deepcopy(current)
            for rule in rules(desired):
                rule['settings']['shouldRun'] = False
        elif canary and current_running:
            raise Error('Canary already armed. Verify or stop it before rearming.')
        elif not requested_running and current_running:
            raise Error('Disable running rules explicitly before staging changes.')
        if canonical(current) == canonical(desired):
            print(f'{suffix}: unchanged.')
            return
        if enabling:
            staged = copy.deepcopy(desired)
            for rule in rules(staged):
                rule['settings']['shouldRun'] = False
            if canonical(current) != canonical(staged):
                raise Error('Stage and review the exact stopped definition and contacts before enabling.')
    definition = {'definition': {'parts': [bootstrap.definition_part(PART, json.dumps(desired))]}}
    if item:
        client.mutate('POST', path + '/updateDefinition', definition)
    else:
        item = client.mutate('POST', base, dict(definition, type='Reflex', displayName=name, description=owner), result=True)
        path = base + '/' + item['id']
    persisted = read_entities(client, path)
    states = rule_states(persisted)
    if canonical(persisted) != canonical(desired):
        if any(states):
            raise Error('Persisted definition differs. Inspect and stop unexpected running rules immediately.')
        raise Error(f'Persisted definition differs. All {len(states)} returned rules are stopped. '
                    f'Review the {suffix} sources, conditions and actions before retrying.')
    print(f'{suffix}: verified persisted definition; running={any(states)}.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', default='AIops Workspace')
    parser.add_argument('--workspace-id', type=bootstrap.uuid_argument, help='Require this ID for the named workspace.')
    parser.add_argument('--eventhouse', default='AIops')
    parser.add_argument('--database', default='AIops')
    parser.add_argument('--app', default='rti-aiops-app')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--setup-values', action='store_true',
                        help='With --preflight monitoring, report unregistered optional inputs as MISSING_MIRRORS.')
    parser.add_argument('--tenant-id', type=bootstrap.uuid_argument)
    parser.add_argument('--oncall-principal-type', choices=('Group', 'User'), default='Group')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--setup-oncall', type=bootstrap.uuid_argument, metavar='OBJECT_ID',
                         help='Prepare on-call tables and grant an Entra security group or user roster access.')
    actions.add_argument('--preflight', nargs='+', choices=('apps', 'monitoring'),
                         help='Check existing tables and deployment identity read access without writing.')
    for action in ('install-kql', 'enable', 'disable', 'test-delivery', 'verify-delivery', 'stop-test', 'watch'):
        actions.add_argument('--' + action, action='store_true')
    args = parser.parse_args(argv)
    if args.setup_values and 'monitoring' not in (args.preflight or ()):
        parser.error('--setup-values requires --preflight monitoring')
    if args.setup_oncall:
        if not args.workspace_id or not args.tenant_id or not bootstrap.valid_kusto_name(args.database):
            parser.error('--setup-oncall requires --workspace-id, --tenant-id and a valid database name')
        if not args.apply:
            print(f'DRY RUN (offline): prepare on-call tables in {args.database}; grant Database Viewer and '
                  f'OnCallRoster Table Ingestor to {args.oncall_principal_type} {args.setup_oncall}.')
            return
        client = bootstrap.FabricClient(request_headers={'x-ms-fabric-skill': 'eventhouse-cli'})
        _, uri = resolve(client, args)
        setup_oncall(client, uri, args)
        return
    if (args.watch or args.preflight) and args.apply:
        parser.error('--watch and --preflight are read-only; omit --apply')
    commands = bootstrap.split_schema_commands((ROOT / 'fabric/aiops-monitoring.kql').read_text())
    if not args.apply and not args.watch and not args.preflight:
        target = {'workspaceId': str(uuid.uuid4()), 'databaseItemId': str(uuid.uuid4())}
        entities = render(target, {'email': ['dry-run@example.invalid'], 'teams': ['dry-run@example.invalid']},
                          canary=args.test_delivery)
        print(f'DRY RUN (offline): {args.workspace} / {args.eventhouse} / {args.database} / {args.app}')
        print(f'{len(commands)} KQL commands; {len(rules(entities))} stopped rules. No writes or deliveries.')
        return
    client = bootstrap.FabricClient(request_headers={'x-ms-fabric-skill': 'azmon-mirroredcatalogs-operations-cli'})
    if args.watch:
        watch(client, os.environ.get('KUSTO_CLUSTER_URI', ''), args.database)
        return
    target, uri = resolve(client, args)
    if args.preflight:
        missing = preflight(client, uri, args.database, args.preflight)
        if args.setup_values:
            print('MISSING_MIRRORS=' + (', '.join(missing) or 'none'))
    elif args.install_kql:
        client.execute_schema_commands(uri, args.database, commands)
        watch(client, uri, args.database)
    elif args.disable or args.stop_test:
        reconcile(client, target, args.app, canary=args.stop_test, stop=True)
    elif args.test_delivery:
        reconcile(client, target, args.app, render(target, isolated_contacts(), True, True), canary=True)
    elif args.verify_delivery:
        reconcile(client, target, args.app, canary=True, verify=True)
    else:
        desired = render(target, contacts(), args.enable)
        watch(client, uri, args.database)
        if args.enable:
            reconcile(client, target, args.app, canary=True, verify=True)
        reconcile(client, target, args.app, desired)


if __name__ == '__main__':
    try:
        main()
    except Error as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration, EOFError, subprocess.TimeoutExpired) as exc:
        sys.exit(f'Monitoring failed ({type(exc).__name__}). Check configuration and persisted state.')
