#!/usr/bin/env python3
"""Stage the Azure SRE Agent, Fabric Data Agent and Fabric Operations Agent setup for RTI AIOps.

Dry runs are offline. --live is read-only. The integrate stage with --apply needs
an interactive terminal and separate approvals for caller credentials, tools, trigger,
thread permissions and Rayfin settings. No stage invokes a trigger or sends a notification.
The azure, secrets, tools and trigger-prompt stages only print instructions.
See docs/sre-agent.md for the order, permission boundaries and rollback.
"""

import argparse
import base64
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('bootstrap', ROOT / 'scripts/bootstrap-fabric.py')
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)

CONFIG = ROOT / 'scripts/sre-agent-config'
KQL_FILE = ROOT / 'fabric/sre-agent.kql'
CONTRACT_FILE = ROOT / 'apps/rti-aiops/packages/functions/src/sre-contract.ts'
SECRETS_FILE = ROOT / 'apps/rti-aiops/packages/functions/src/sre-config.ts'
RAYFIN_FILE = ROOT / 'apps/rti-aiops/rayfin/rayfin.yml'
PROMPT_VERSION = 'v1'
OWNER = 'Managed by RTI AIOps SRE Agent setup: '
LEDGER = 'SreAgentInvestigations'
OPS_PART = 'Configurations.json'
STAGES = ('plan', 'kql', 'grants', 'azure', 'tools', 'trigger-prompt', 'secrets', 'data-agent', 'ops-agent', 'integrate', 'smoke', 'rollback')
PRINT_ONLY = ('plan', 'azure', 'tools', 'trigger-prompt', 'secrets')
REQUEST_COLUMNS = {'Timestamp': 'datetime', 'Source': 'string', 'Service': 'string', 'DurationMs': 'real', 'Failed': 'bool',
                   'TraceID': 'string', 'SpanID': 'string', 'Finite': 'bool'}
# Columns the SRE functions read, by name and type. Column order is not part of the contract: the monitoring
# functions deduplicate with arg_max, which moves the key columns first. Extra columns are allowed.
CONTRACT_FUNCTIONS = {
    'AiopsLogs': {'Timestamp': 'datetime', 'Source': 'string', 'Service': 'string', 'SeverityNumber': 'int', 'Body': 'string',
                  'TraceID': 'string', 'SpanID': 'string', 'Finite': 'bool'},
    'AiopsRequests': REQUEST_COLUMNS,
    'AiopsRequestSources': REQUEST_COLUMNS,
}
SCHEMA_BASE = 'https://developer.microsoft.com/json-schemas/fabric/item/dataAgent/definition/'
SCHEMA_VERSIONS = {'dataAgent': '2.1.0', 'stageConfiguration': '1.0.0', 'dataSource': '1.0.0',
                   'fewShots': '1.0.0', 'publishInfo': '1.0.0'}
GUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
NIL_GUID = str(uuid.UUID(int=0))
NAMESPACE = uuid.UUID('6f0f3a54-8a3c-4c63-9b49-5f2b2a0d7a11')
ROLE_NAME = 'RTI AIOps SRE trigger caller'
TOOL_NAMES = {'AiopsFreshness', 'AiopsServiceHealth', 'AiopsErrorHotspots', 'AiopsRequestWindow', 'AiopsLogWindow', 'AiopsTrace'}


class Error(RuntimeError):
    """An actionable setup failure that never contains credentials."""


def guid(value, label):
    if not isinstance(value, str) or not GUID.fullmatch(value):
        raise Error(f'{label} must be a GUID.')
    return value.lower()


def kql_name(value):
    return "['" + value.replace('\\', '\\\\').replace("'", "\\'") + "']"


# ---------------------------------------------------------------- repository inputs

def kql_commands():
    return bootstrap.split_schema_commands(KQL_FILE.read_text(encoding='utf-8'))


def ledger_columns(commands=None):
    for command in commands or kql_commands():
        match = re.match(rf'\.create-merge table {LEDGER} \((.*)\)\s*$', command, re.S)
        if match:
            columns = [tuple(part.strip().split(':')) for part in match.group(1).split(',')]
            if all(len(column) == 2 for column in columns):
                return columns
    raise Error(f'{KQL_FILE.name} has no parsable {LEDGER} table command.')


def function_names(commands=None):
    names = []
    for command in commands or kql_commands():
        match = re.match(r'\.create-or-alter function\b.*?\)\s+(\w+)\(', command.split('\n')[0])
        if match:
            names.append(match.group(1))
    return names


def read_prompt(name):
    text = (CONFIG / name).read_text(encoding='utf-8').replace('\r\n', '\n')
    first, _, rest = text.partition('\n')
    match = re.fullmatch(r'<!-- prompt-version: (v\d+) -->', first.strip())
    if not match:
        raise Error(f'{name} must start with a prompt-version comment.')
    if match.group(1) != PROMPT_VERSION:
        raise Error(f'{name} is prompt {match.group(1)}, expected {PROMPT_VERSION}.')
    return rest.strip() + '\n'


def instructions(name):
    return read_prompt(name) + f'\nPrompt version: {PROMPT_VERSION}\n'


def prompt_body(name):
    body = read_prompt(name).partition('\n---\n')[2].strip()
    if not body:
        raise Error(f'{name} must contain the prompt below the --- separator.')
    return body


def trigger_prompt():
    return prompt_body('trigger-prompt.md')


def agent_config():
    config = json.loads((CONFIG / 'agent-config.json').read_text(encoding='utf-8'))
    if config.get('promptVersion') != PROMPT_VERSION:
        raise Error('agent-config.json prompt version differs from the script.')
    return config


PLACEHOLDER = re.compile(r'##(\w+)##')
SAFE_ELEMENT = re.compile(r'SreAgent[A-Za-z]+')
FORBIDDING = re.compile(r'\b(never|do not|not available)\b')
DATASOURCE_DESCRIPTION = 'RTI AIOps telemetry through bounded SreAgent functions that return no log text, plus the SRE Agent investigation ledger.'
DATASOURCE_INSTRUCTIONS = ('Use only the SreAgent functions. Do not query the raw telemetry tables or the Aiops functions they are built on; '
                           'log message text is not available to this agent.')


def check_selection(functions, tables, known_functions, never):
    """The Data Agent may select only installed, bounded SreAgent functions, and no table."""
    if tables:
        raise Error('The Data Agent must not select tables: ' + ', '.join(sorted(tables)))
    if not functions:
        raise Error('The Data Agent selects no functions; an empty selection is not a safe fallback.')
    bad = sorted(name for name in functions
                 if name in never or not SAFE_ELEMENT.fullmatch(name) or name not in known_functions)
    if bad:
        raise Error('The Data Agent may select only installed SreAgent functions, not: ' + ', '.join(bad))


def check_agent_exposure(config, known_functions):
    """Fails when a tool, element, example or prompt would let an agent reach text-bearing data."""
    never = set(config['neverExposeToAgents'])
    exposed = set(config['dataAgentElements']['functions']) | set(config['dataAgentElements']['tables'])
    if exposed & never:
        raise Error('The Data Agent selects data that agents must never see: ' + ', '.join(sorted(exposed & never)))
    check_selection(config['dataAgentElements']['functions'], config['dataAgentElements']['tables'], known_functions, never)
    texts = [shot['query'] for shot in config['fewShots']] + [tool['query'] for tool in config['kustoTools']]
    for text in texts:
        reached = sorted(name for name in never if re.search(rf'\b{name}\b', text))
        if reached:
            raise Error('An example or tool query reads ' + ', '.join(reached) + '.')
    if len(config['kustoTools']) != len(TOOL_NAMES) or {t['name'] for t in config['kustoTools']} != TOOL_NAMES:
        raise Error('Expected exactly the six reviewed RTI AIOps Kusto tools.')
    for tool in config['kustoTools']:
        names = {p['name'] for p in tool['parameters']}
        if set(PLACEHOLDER.findall(tool['query'])) != names:
            raise Error(f'Tool {tool["name"]} must declare exactly the ##parameter## placeholders its query uses.')
        if re.search(r'\{\w+\}|\$\w+', tool['query']):
            raise Error(f'Tool {tool["name"]} uses a legacy placeholder; use ##name##.')
        if any(p['type'] != 'string' for p in tool['parameters']):
            raise Error(f'Tool {tool["name"]} parameters must be strings, the documented portal type.')
        function = 'SreAgent' + tool['name'].removeprefix('Aiops')
        if (function not in known_functions or len(names) != len(tool['parameters'])
                or not re.fullmatch(function + r'\((?:##\w+##|"##\w+##"|datetime\(##\w+##\)|24h|, )+\)', tool['query'])):
            raise Error(f'Tool {tool["name"]} must call only its installed SreAgent function.')
    texts = {name: read_prompt(name) for name in sorted(p.name for p in CONFIG.glob('*.md'))}
    texts['data source text'] = '\n'.join(datasource_text(config))
    for name, text in texts.items():
        # A bullet or paragraph is one unit, because wrapped lines continue the sentence that forbids the name.
        for block in re.split(r'\n(?=- )|\n\s*\n', text):
            if any(re.search(rf'\b{item}\b', block) for item in never) and not FORBIDDING.search(block.lower()):
                raise Error(f'{name} mentions data agents must not use ("{block.strip()[:60]}...") without forbidding it.')


def datasource_text(config):
    return [DATASOURCE_DESCRIPTION, DATASOURCE_INSTRUCTIONS]


def kusto_tools(config, connector, database):
    check_agent_exposure(config, set(function_names()))
    return [{'name': tool['name'], 'type': 'ExtendedAgentTool',
             'properties': {'type': 'KustoTool', 'connector': connector, 'mode': 'Query', 'database': database,
                            'description': tool['description'], 'toolMode': 'Auto', 'query': tool['query'],
                            'parameters': [{key: p[key] for key in ('name', 'type', 'description')} for p in tool['parameters']]}}
            for tool in config['kustoTools']]


def kusto_tools_yaml(config, connector, database):
    """Renders the documented ExtendedAgentTool YAML (Query mode, ##parameter## placeholders)."""
    documents = []
    for entry in kusto_tools(config, connector, database):
        tool = entry['properties']
        lines = ['api_version: azuresre.ai/v2', 'kind: ExtendedAgentTool', 'metadata:', f'  name: {entry["name"]}', 'spec:',
                 f'  type: {tool["type"]}', f'  connector: {connector}', f'  mode: {tool["mode"]}', f'  database: {json.dumps(database)}',
                 f'  description: {json.dumps(tool["description"])}', f'  toolMode: {tool["toolMode"]}', '  query: |-', f'    {tool["query"]}',
                 '  parameters:']
        for item in tool['parameters']:
            lines += [f'    - name: {item["name"]}', f'      type: {item["type"]}', f'      description: {json.dumps(item["description"])}']
        documents.append('\n'.join(lines))
    return '\n---\n'.join(documents) + '\n'


def ts_block(path, marker):
    text = path.read_text(encoding='utf-8')
    start = text.index(marker)
    return text[start:text.index('] as const', start)]


def contract_columns():
    block = ts_block(CONTRACT_FILE, 'export const LEDGER_COLUMNS = [')
    return [(name, kind) for name, kind in re.findall(r"\['(\w+)', '(\w+)'\]", block)]


def declared_secrets():
    required = re.findall(r"'([A-Z_]+)'", ts_block(SECRETS_FILE, 'export const REQUIRED_SECRETS = ['))
    optional = re.findall(r"'([A-Z_]+)'", ts_block(SECRETS_FILE, 'export const OPTIONAL_SECRETS = ['))
    return required, optional


def rayfin_secrets():
    return re.findall(r'^  - name: ([A-Z_]+)\s*$', RAYFIN_FILE.read_text(encoding='utf-8'), re.M)


# ---------------------------------------------------------------- definitions

def schema_ref(kind, style):
    version = SCHEMA_VERSIONS[kind]
    return version if style == 'version' else f'{SCHEMA_BASE}{kind}/{version}/schema.json'


def part(path, value):
    return bootstrap.definition_part(path, json.dumps(value, indent=2) + '\n')


def source_folder(database_name):
    return 'kusto-' + re.sub(r'[^A-Za-z0-9_-]', '-', database_name)


def data_agent_parts(target, database_name, *, style='url', publish=False):
    config = agent_config()
    # Fail closed: an unsafe selection, example or prompt stops the stage before anything is built or written.
    check_agent_exposure(config, set(function_names()))
    base_instructions = instructions('data-agent-instructions.md')
    folder = source_folder(database_name)
    datasource = {
        '$schema': schema_ref('dataSource', style),
        'artifactId': guid(target['databaseItemId'], 'database item id'),
        'workspaceId': guid(target['workspaceId'], 'workspace id'),
        'displayName': database_name,
        'type': 'kusto',
        'userDescription': DATASOURCE_DESCRIPTION,
        'dataSourceInstructions': DATASOURCE_INSTRUCTIONS,
        'elements': [
            {'id': str(uuid.uuid5(NAMESPACE, 'function:' + name)), 'is_selected': True,
             'display_name': name, 'type': 'kusto.functions'}
            for name in config['dataAgentElements']['functions']
        ],
    }
    fewshots = {'$schema': schema_ref('fewShots', style), 'fewShots': [
        {'id': str(uuid.uuid5(NAMESPACE, 'fewshot:' + shot['question'])), 'question': shot['question'], 'query': shot['query']}
        for shot in config['fewShots']]}
    stage = {'$schema': schema_ref('stageConfiguration', style), 'aiInstructions': base_instructions}
    parts = [part('Files/Config/data_agent.json', {'$schema': schema_ref('dataAgent', style)}),
             part('Files/Config/draft/stage_config.json', stage),
             part(f'Files/Config/draft/{folder}/datasource.json', datasource),
             part(f'Files/Config/draft/{folder}/fewshots.json', fewshots)]
    if publish:
        parts += [part('Files/Config/publish_info.json', {
                      '$schema': schema_ref('publishInfo', style),
                      'description': f'RTI AIOps data agent, prompt {PROMPT_VERSION}'}),
                  part('Files/Config/published/stage_config.json', stage),
                  part(f'Files/Config/published/{folder}/datasource.json', datasource),
                  part(f'Files/Config/published/{folder}/fewshots.json', fewshots)]
    return parts


def decode_parts(parts):
    decoded = {}
    for item in parts:
        if item.get('payloadType') != 'InlineBase64':
            raise Error('Unexpected definition part encoding.')
        decoded[item['path']] = json.loads(base64.b64decode(item['payload']))
    return decoded


def data_agent_state(parts):
    decoded = decode_parts(parts)
    sources = {path: value for path, value in decoded.items() if re.fullmatch(r'Files/Config/draft/[^/]+/datasource\.json', path)}
    stage = decoded.get('Files/Config/draft/stage_config.json')
    if len(sources) != 1 or not isinstance(stage, dict):
        raise Error('The Data Agent definition has no single draft data source and stage configuration.')
    path, source = next(iter(sources.items()))
    shots = decoded.get(path.replace('datasource.json', 'fewshots.json')) or {}
    published = [value for key, value in decoded.items() if re.fullmatch(r'Files/Config/published/[^/]+/datasource\.json', key)]
    selected = lambda src: sorted(e.get('display_name') for e in src.get('elements', []) if e.get('is_selected'))
    return {
        'instructions': stage.get('aiInstructions'),
        'source': {key: source.get(key) for key in ('artifactId', 'workspaceId', 'type')},
        'fewShots': sorted((s.get('question'), s.get('query')) for s in shots.get('fewShots', [])),
        'elements': selected(source),
        'publishedElements': [selected(src) for src in published],
        'published': 'Files/Config/published/stage_config.json' in decoded,
    }


def compare_data_agent(current, desired):
    return [name for name in ('instructions', 'source', 'fewShots', 'elements') if current[name] != desired[name]]


def require_safe_selection(state):
    """What Fabric stored, not what was sent, decides: any other selection, or none, fails closed."""
    wanted = sorted(agent_config()['dataAgentElements']['functions'])
    stored = [('draft', state['elements'])] + [('published', names) for names in state['publishedElements']]
    for stage, names in stored:
        if names != wanted:
            raise Error(f'The persisted {stage} Data Agent selects ' + (', '.join(names) or 'nothing') + ', not exactly the reviewed SreAgent functions. '
                        'Do not use it: fix the selection in Fabric (Data sources > select only those functions), or delete the item and rerun.')


def destination():
    recipient = os.environ.get('AIOPS_OPS_RECIPIENT', '').strip()
    team, channel = os.environ.get('AIOPS_OPS_TEAMS_TEAM_ID', '').strip(), os.environ.get('AIOPS_OPS_TEAMS_CHANNEL_ID', '').strip()
    if recipient and (team or channel):
        raise Error('Set either AIOPS_OPS_RECIPIENT or the Teams team and channel ids, not both.')
    if recipient:
        if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', recipient):
            raise Error('AIOPS_OPS_RECIPIENT must be a user principal name.')
        return {'kind': 'Recipient', 'recipient': recipient}
    if team or channel:
        if not (team and channel):
            raise Error('Set both AIOPS_OPS_TEAMS_TEAM_ID and AIOPS_OPS_TEAMS_CHANNEL_ID.')
        return {'kind': 'TeamsChannel', 'teamId': team, 'channelId': channel}
    return None


def ops_definition(target, current=None):
    configuration = {
        'instructions': instructions('ops-agent-instructions.md'),
        'dataSources': {'aiops': {'id': guid(target['databaseItemId'], 'database item id'), 'type': 'KustoDatabase',
                                  'workspaceId': guid(target['workspaceId'], 'workspace id')}},
        'actions': {},
    }
    message = destination()
    sponsor = os.environ.get('AIOPS_OPS_SPONSOR', '').strip()
    old = (current or {}).get('configuration', {})
    if message or old.get('messageDestination'):
        configuration['messageDestination'] = message or old['messageDestination']
    if sponsor or old.get('identity'):
        configuration['identity'] = {'sponsor': sponsor} if sponsor else old['identity']
    # A playbook generated in the portal is never overwritten, and a new agent always starts stopped.
    return {'configuration': configuration, 'playbook': (current or {}).get('playbook') or {}, 'shouldRun': False}


def role_definition(kind, subscription='<SUBSCRIPTION_ID>', resource_group='rg-aiops'):
    permissions = {'Actions': [], 'DataActions': [], 'NotActions': [], 'NotDataActions': []}
    permissions['Actions' if kind == 'action' else 'DataActions'] = ['Microsoft.App/agents/threads/write']
    return {'Name': ROLE_NAME, 'IsCustom': True,
            'Description': 'Write threads on the assigned SRE Agent. Review mode is configured on the trigger.',
            **permissions, 'AssignableScopes': [f'/subscriptions/{subscription}/resourceGroups/{resource_group}']}


# ---------------------------------------------------------------- Fabric and Kusto access

def resolve(client, args):
    def lookup(path, name):
        item = bootstrap.unique_named(client.list_all(path), name)
        if not item:
            raise Error(f'Missing or inaccessible target: {name}.')
        return item['id']

    workspace = lookup('/workspaces', args.workspace)
    if args.workspace_id and workspace.lower() != args.workspace_id:
        raise Error('The workspace name does not match the requested workspace ID.')
    base = '/workspaces/' + workspace
    eventhouse = lookup(base + '/eventhouses', args.eventhouse)
    database = lookup(base + '/kqlDatabases', args.database)
    status, _, item = client.request('GET', base + '/kqlDatabases/' + database)
    if (status != 200 or not isinstance(item, dict) or item.get('id') != database
            or item.get('displayName') != args.database):
        raise Error('Cannot confirm the selected database ID and name.')
    properties = item['properties']
    if properties.get('parentEventhouseItemId') != eventhouse:
        raise Error('The KQL database is not a child of the selected Eventhouse.')
    uri = properties['queryServiceUri']
    bootstrap.kusto_management_url(uri)
    return {'workspaceId': workspace, 'databaseItemId': database}, uri


kusto = bootstrap.kusto_rows


def require_contract(client, uri, database):
    names = ', '.join(f'"{name}"' for name in CONTRACT_FUNCTIONS)
    found = {row['Name'] for row in kusto(client, uri, database, f'.show functions | where Name in ({names}) | project Name', mgmt=True)}
    missing = sorted(set(CONTRACT_FUNCTIONS) - found)
    if missing:
        raise Error('Missing monitoring contract functions ' + ', '.join(missing)
                    + '. Install fabric/aiops-monitoring.kql first (scripts/deploy-aiops-monitoring.py --install-kql).')
    for name, expected in CONTRACT_FUNCTIONS.items():
        rows = kusto(client, uri, database, f'{name}(1m) | getschema | project ColumnName, ColumnType')
        actual = {row['ColumnName']: row['ColumnType'] for row in rows}
        wrong = sorted(column for column, kind in expected.items() if actual.get(column) != kind)
        if wrong:
            raise Error(f'{name} does not return the agreed columns and types: '
                        + ', '.join(f'{column}:{expected[column]}' for column in wrong) + '.')


def verify_kql(client, uri, database, commands):
    expected = ledger_columns(commands)
    schema = kusto(client, uri, database, f'{LEDGER} | getschema | project ColumnName, ColumnType, ColumnOrdinal | order by ColumnOrdinal asc')
    actual = [(row['ColumnName'], row['ColumnType']) for row in schema]
    if actual != expected:
        raise Error(f'{LEDGER} differs from the contract (columns, types and order must match exactly, with no extra columns). '
                    'Resolve it manually before the app can write.')
    installed = {row['Name'] for row in kusto(client, uri, database, '.show functions | project Name', mgmt=True)}
    missing = sorted(set(function_names(commands)) - installed)
    if missing:
        raise Error('Functions were not installed: ' + ', '.join(missing))
    retention = kusto(client, uri, database, f'.show table {LEDGER} policy retention', mgmt=True)
    policy = retention[0].get('Policy') if len(retention) == 1 else None
    if isinstance(policy, str):
        try:
            policy = json.loads(policy)
        except ValueError as exc:
            raise Error(f'Invalid retention policy for {LEDGER}.') from exc
    if not isinstance(policy, dict) or not re.fullmatch(r'90\.00:00:00(?:\.0{1,7})?', str(policy.get('SoftDeletePeriod'))):
        raise Error(f'Cannot verify 90-day retention for {LEDGER}.')
    return kusto(client, uri, database, 'SreAgentFreshness(15m)')


def grant_plan(args, drop=False):
    tenant = guid(args.tenant_id or '', 'tenant id') if (args.tenant_id or args.apply) else '<TENANT_ID>'
    writer = guid(args.ledger_client_id or '', 'ledger client id') if (args.ledger_client_id or args.apply) else '<LEDGER_CLIENT_ID>'
    reader = guid(args.agent_identity_client_id or '', 'agent identity client id') if (args.agent_identity_client_id or args.apply) else '<AGENT_IDENTITY_CLIENT_ID>'
    reserved = {os.environ.get('AZURE_DEPLOYMENT_APP_ID', '').lower(), os.environ.get('SRE_CALLER_CLIENT_ID', '').lower()}
    if not drop and (writer == reader or reserved.intersection((writer, reader))):
        raise Error('The ledger writer and read-only SRE Agent identity must be separate from one another, the deployment app and trigger caller.')
    database = 'database ' + kql_name(args.database)
    plan = [('table ' + LEDGER, 'Ingestor', f'aadapp={writer};{tenant}', 'RTI AIOps ledger writer'),
            (database, 'Viewer', f'aadapp={writer};{tenant}', 'RTI AIOps ledger reader')]
    if reader != writer:
        plan.append((database, 'Viewer', f'aadapp={reader};{tenant}', 'Azure SRE Agent (read-only)'))
    return plan


def grant_commands(args, drop=False):
    verb = '.drop' if drop else '.add'
    return [f"{verb} {scope} {role.lower()}s ('{principal}')" + ('' if drop else f" '{note}'")
            for scope, role, principal, note in grant_plan(args, drop)]


def ensure_grants(client, uri, args):
    if not bootstrap.valid_kusto_name(args.database):
        raise Error('Invalid database for SRE grant verification.')
    plan = grant_plan(args)
    principals = {principal for _, _, principal, _ in plan}

    def missing():
        absent = set(range(len(plan)))
        for scope in dict.fromkeys(entry[0] for entry in plan):
            table = scope.startswith('table ')
            expression = 'Role' if table else bootstrap.database_role_expression('Viewer')
            query = (f'.show {scope} principals\n'
                     f'| where PrincipalFQN in~ ({", ".join(map(json.dumps, sorted(principals)))})\n'
                     f'| project PrincipalFQN, Role = {expression}')
            for row in kusto(client, uri, args.database, query, mgmt=True):
                principal = str(row.get('PrincipalFQN')).lower()
                role = str(row.get('Role')).lower()
                if principal not in principals:
                    raise Error('Unexpected principal in the SRE grant readback.')
                if table and role in ('table viewer', f'table {LEDGER} viewer'.lower()):
                    continue
                for i, (target, kind, identity, _) in enumerate(plan):
                    prefix, name = ('Table', LEDGER) if table else ('Database', args.database)
                    if (target == scope and principal == identity
                            and role in (f'{prefix} {kind}'.lower(), f'{prefix} {name} {kind}'.lower())):
                        absent.discard(i)
                        break
                else:
                    raise Error('Unexpected SRE identity privileges. Review the database and ledger roles before continuing.')
        return absent

    pending = missing()
    if pending and args.stage == 'grants' and args.apply:
        for index, command in enumerate(grant_commands(args)):
            if index in pending:
                client.execute_schema_commands(uri, args.database, [command])
        pending = missing()
    if pending:
        detail = 'Unconfirmed Eventhouse grants: ' + ', '.join(plan[i][3] for i in sorted(pending)) + '.'
        if args.stage != 'grants':
            print(f'PENDING  {detail} Run --stage grants --apply with the verified identities first.')
            return False
        raise Error(detail)
    print('Verified database Viewer for the agent and ledger writer, and ledger Table Ingestor for the writer.')
    return True


# ---------------------------------------------------------------- items

def find_item(client, workspace_id, item_type, name):
    items = client.list_all(f'/workspaces/{workspace_id}/items?type={item_type}')
    return bootstrap.unique_named([i for i in items if i.get('type') == item_type], name)


def managed(item, name, adopt):
    if item.get('description') != OWNER + name and not adopt:
        raise Error(f'A same-name item {name!r} was not created by this script. Refusing to overwrite it; rename it or pass --adopt.')


def read_definition(client, path):
    result = client.mutate('POST', path + '/getDefinition', None, result=True)
    return result['definition']['parts']


def stage_data_agent(client, target, args):
    base = f'/workspaces/{target["workspaceId"]}/dataAgents'

    def existing_path():
        item = find_item(client, target['workspaceId'], 'DataAgent', args.data_agent)
        if not item:
            return None
        managed(item, args.data_agent, args.adopt)
        return f'{base}/{item["id"]}'

    path = existing_path()
    # The draft is written and its stored selection checked before anything is published.
    for publish in ((False, True) if args.publish else (False,)):
        parts = data_agent_parts(target, args.database, style=args.schema_style, publish=publish)
        desired = data_agent_state(parts)
        if path:
            current = data_agent_state(read_definition(client, path))
            if not compare_data_agent(current, desired) and (not publish or current['published']):
                require_safe_selection(current)
                print(f'data-agent: {args.data_agent} {"published and " if publish else ""}unchanged.')
                continue
            client.mutate('POST', path + '/updateDefinition', {'definition': {'parts': parts}})
        else:
            body = {'displayName': args.data_agent, 'description': OWNER + args.data_agent, 'definition': {'parts': parts}}
            try:
                created = client.mutate('POST', base, body, result=True)
                path = f'{base}/{created["id"]}'
            except bootstrap.FabricOperationNotFound as exc:
                print(f'data-agent: {exc}', file=sys.stderr)
                # Fabric accepted the create. Look for its effect without replaying the POST.
                path = existing_path()
                if not path:
                    print(f'data-agent: {args.data_agent} pending. Fabric accepted creation but no matching item is visible. '
                          'Check the workspace before retrying.', file=sys.stderr)
                    return False
        persisted = data_agent_state(read_definition(client, path))
        require_safe_selection(persisted)
        problems = compare_data_agent(persisted, desired)
        if problems:
            raise Error('The persisted Data Agent differs in ' + ', '.join(problems) + '. Inspect it in Fabric; try --schema-style version if Fabric rejected the definition.')
        print(f'data-agent: {args.data_agent} {"published" if publish else "draft"} verified, published={persisted["published"]}.')
    return True


def token_claims(token):
    try:
        payload = token.split('.')[1]
        return json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
    except (IndexError, ValueError, AttributeError):
        return {}


def require_delegated_user(client):
    claims = token_claims(client.token_provider())
    if claims.get('idtyp') == 'app' or not claims.get('scp'):
        raise Error('Operations Agent creation needs a signed-in user. Service principals and managed identities are not supported; run az login as a user.')


def ops_configuration(parts, part_path):
    for item in parts:
        if item.get('path') == part_path:
            return json.loads(base64.b64decode(item['payload']))
    raise Error(f'The Operations Agent definition has no {part_path} part. Pass --ops-part with the path Fabric returns.')


def stage_ops_agent(client, target, args):
    require_delegated_user(client)
    path = f'/workspaces/{target["workspaceId"]}/operationsAgents'
    item = find_item(client, target['workspaceId'], 'OperationsAgent', args.ops_agent)
    current = None
    if item:
        managed(item, args.ops_agent, args.adopt)
        path += '/' + item['id']
        current = ops_configuration(read_definition(client, path), args.ops_part)
        if current.get('shouldRun'):
            raise Error('The Operations Agent is running. Stop it in Fabric before changing its definition.')
    desired = ops_definition(target, current)
    parts = [bootstrap.definition_part(args.ops_part, json.dumps(desired))]
    old = (current or {}).get('configuration', {})
    if item and old.get('instructions') == desired['configuration']['instructions'] \
            and old.get('messageDestination') == desired['configuration'].get('messageDestination'):
        print(f'ops-agent: {args.ops_agent} unchanged and stopped.')
    else:
        if item:
            client.mutate('POST', path + '/updateDefinition', {'definition': {'parts': parts}})
        else:
            created = client.mutate('POST', path, {'displayName': args.ops_agent, 'description': OWNER + args.ops_agent,
                                                   'definition': {'parts': parts}}, result=True)
            path += '/' + created['id']
        persisted = ops_configuration(read_definition(client, path), args.ops_part)
        if persisted['configuration'].get('instructions') != desired['configuration']['instructions'] or persisted.get('shouldRun'):
            raise Error('The persisted Operations Agent differs from the definition or is running. Inspect and stop it in Fabric.')
        if persisted['configuration'].get('dataSources', {}).get('aiops', {}).get('id') != desired['configuration']['dataSources']['aiops']['id']:
            print('ops-agent: warning: the knowledge source reads back as a placeholder, which Fabric can do. Confirm it in the Build page.')
        print(f'ops-agent: {args.ops_agent} verified, stopped, no actions.')
    print('ops-agent: portal gate: confirm the knowledge source, let the playbook generate from OpsAgentIncidentBins, save, then start.')


# ---------------------------------------------------------------- checks and printing

def offline_checks():
    results = []

    def check(name, fn):
        try:
            detail = fn()
            results.append(('ok', name, detail or ''))
        except (Error, OSError, ValueError, KeyError, IndexError) as exc:
            results.append(('fail', name, str(exc) or type(exc).__name__))

    commands = kql_commands()
    check('kql commands', lambda: f'{len(commands)} commands, {len(function_names(commands))} functions')

    def parity():
        if ledger_columns(commands) != contract_columns():
            raise Error('fabric/sre-agent.kql and sre-contract.ts disagree on the ledger columns.')
        return f'{len(contract_columns())} columns match the Functions contract'
    check('ledger parity', parity)

    def secrets():
        required, optional = declared_secrets()
        if sorted(required + optional) != sorted(rayfin_secrets()):
            raise Error('rayfin.yml secret names differ from sre-config.ts.')
        return f'{len(required)} required and {len(optional)} optional secret names declared'
    check('secret names', secrets)

    def prompts():
        names = [p.name for p in CONFIG.glob('*.md')]
        trigger_prompt()
        for name in names:
            if name != 'trigger-prompt.md':
                read_prompt(name)
        agent_config()
        return f'{len(names)} prompts at {PROMPT_VERSION}'
    check('prompts', prompts)

    def definitions():
        target = {'workspaceId': NIL_GUID, 'databaseItemId': NIL_GUID}
        data = data_agent_parts(target, 'AIops', publish=True)
        ops = ops_definition(target)
        if ops['configuration']['actions'] or ops['shouldRun']:
            raise Error('The Operations Agent must have no actions and start stopped.')
        return f'Data Agent {len(data)} parts, Operations Agent stopped with no actions'
    check('definitions', definitions)

    def functions_resolve():
        known = set(function_names(commands)) | set(CONTRACT_FUNCTIONS)
        wanted = set(agent_config()['dataAgentElements']['functions'])
        if wanted - known:
            raise Error('Data Agent selects unknown functions: ' + ', '.join(sorted(wanted - known)))
        shots = ' '.join(shot['query'] for shot in agent_config()['fewShots'])
        unknown = sorted(set(re.findall(r'\b(SreAgent\w+|OpsAgent\w+)\(', shots)) - known)
        if unknown:
            raise Error('Few shots use unknown functions: ' + ', '.join(unknown))
    check('function references', functions_resolve)

    def exposure():
        config = agent_config()
        check_agent_exposure(config, set(function_names(commands)))
        return (f'{len(config["kustoTools"])} Kusto tools with ##parameter## placeholders; '
                f'{len(config["dataAgentElements"]["functions"])} Data Agent functions, none text-bearing')
    check('agent exposure', exposure)
    return results


def print_results(results):
    for status, name, detail in results:
        print(f'{status.upper():5} {name}' + (f': {detail}' if detail else ''))
    return all(status != 'fail' for status, _, _ in results)


def print_plan(args):
    print(f'DRY RUN (offline): {args.workspace} / {args.eventhouse} / {args.database} / app {args.app}')
    print(f'Azure resource group {args.resource_group}, SRE Agent {args.sre_agent}, Data Agent {args.data_agent}, Operations Agent {args.ops_agent}')
    print('Stages, in order (add --apply to the mutating ones; each is idempotent):')
    print(f'  0. scripts/provision-sre-agent.py   separate script: provision {args.sre_agent} in Review mode (dry run by default; plan, what-if, apply, verify)')
    print('  1. azure        print reviewed az commands and the portal gates (no writes)')
    print('  2. kql          install fabric/sre-agent.kql after the monitoring contract')
    print('  3. grants       Eventhouse ledger writer and read-only agent identity')
    print('  4. tools        print the Kusto tool definitions for the SRE Agent portal (no writes)')
    print('  5. trigger-prompt  print only the Trigger details to use after testing the connector and tools')
    print('  6. secrets      print the Rayfin secret names and commands (no values)')
    print('  7. data-agent   create or update the Data Agent definition (draft; --publish is explicit)')
    print('  8. ops-agent    create or update the Operations Agent definition, stopped, no actions')
    print('  9. integrate    guided SRE Agent and RTI AIOps setup (--apply) or read-only verification (--live)')
    print(' 10. smoke        offline consistency checks; --live also checks integration and both Fabric agents')
    print('  rollback        drop grants; --drop-functions; --delete-agents (managed items only)')
    print('Review only: no stage invokes an investigation. Only guided integration offers a dedicated caller credential.')
    return print_results(offline_checks())


def print_trigger_guidance():
    print('# Test the Eventhouse connector and Kusto tools before configuring Automation > HTTP triggers.')
    print('# Reuse the approved SRE_TRIGGER_NAME (default aiops-http-trigger). If none exists, obtain approval')
    print('# for a first Review-mode trigger. Guided integration checks the connector and tools before offering this.')


def print_azure(args):
    group = args.resource_group
    group_scope = f'/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/{group}'
    agent_scope = f'{group_scope}/providers/Microsoft.App/agents/{args.sre_agent}'
    print(f'# Reviewed commands for Azure resource group {group} and SRE Agent {args.sre_agent}. The script runs none of them.')
    print('# 1. The agent, its user-assigned identity and the three read roles are created by a separate, dry-run-by-default script (ARM, Review mode):')
    print(f'#      python scripts/provision-sre-agent.py --resource-group {group} --sre-agent {args.sre_agent}')
    print('#    Only a new agent gets SRE Agent Administrator for its verified human creator, scoped to that agent.')
    print('#    Follow its plan / what-if / apply / verify order. The main installer guides the separate integration checks.')
    print_trigger_guidance()
    print('#    If you created the agent in the portal instead, give its identity these roles yourself:')
    for role in ('Reader', 'Monitoring Reader', 'Log Analytics Reader'):
        print(f'az role assignment create --assignee-object-id <AGENT_IDENTITY_PRINCIPAL_ID> --assignee-principal-type ServicePrincipal --role "{role}" --scope {group_scope}')
    print('# 2. Register separate single-tenant caller and ledger apps. Store their secrets only in Rayfin.')
    print('#    Use the caller client ID in Rayfin. For Azure RBAC, use the service principal object ID returned here:')
    print('az ad sp show --id <SRE_CALLER_CLIENT_ID> --query id --output tsv')
    print('# 3. Guided integration offers a thread-only role on this agent. For manual setup instead, choose one option below.')
    print('#    Never grant the caller SRE Agent Administrator.')
    print('#    If approved, SRE Agent Standard User covers both thread operations but also allows knowledge and scheduled task changes.')
    print('#    Skip the remaining commands if using Standard User. For narrower access, use the custom role plus SRE Agent Reader.')
    print('az provider operation show --namespace Microsoft.App --output json   # find Microsoft.App/agents/threads/write and its isDataAction')
    print(json.dumps(role_definition(args.threads_write_kind, resource_group=group), indent=2))
    print('az role definition create --role-definition @sre-trigger-caller-role.json')
    for role in (ROLE_NAME, 'SRE Agent Reader'):
        print(f'az role assignment create --assignee-object-id <CALLER_SP_OBJECT_ID> --assignee-principal-type ServicePrincipal --role "{role}" --scope {agent_scope}')
    return True


def print_tools(args):
    config = agent_config()
    print(f'# Kusto tools for the SRE Agent {args.sre_agent}. Printed only; the script creates nothing.')
    print('# Create each in Build + setup > Agent Canvas > Create > Tool > Kusto tool, or paste the YAML where the portal accepts it.')
    print(f'# Connector {args.connector_name} must be the Azure Data Explorer connector for database {args.database}, hidden from the meta agent.')
    print(f'# Require a Connected test result, then test and attach only these {len(config["kustoTools"])} tools before editing the HTTP trigger.')
    print('# Placeholders use the documented ##parameter## syntax.')
    print(kusto_tools_yaml(config, args.connector_name, args.database), end='')
    return True


REVIEW_ATTESTATION_FORMAT = 'review-verified:<agent host>:<trigger id>'


def print_secrets(args):
    required, optional = declared_secrets()
    print(f'# From apps/rti-aiops, confirm {args.app} is the active deployment in the intended workspace and tenant.')
    print('# Run only the commands for missing or invalid settings. The script never reads or prints values.')
    print('# Prefer the masked prompt; `--stdin` or `--env-file` also work. Never put a value in a command line.')
    print('# With apps and SRE grants enabled, setup fills missing tenant, ledger and Eventhouse settings.')
    print('# Interactive setup also offers missing caller and operator settings and a portal-verified trigger.')
    print('# Use a separate trigger caller app for SRE_CALLER_CLIENT_ID and SRE_CALLER_CLIENT_SECRET, not the ledger app.')
    print_trigger_guidance()
    print('# Compare Trigger details with --stage trigger-prompt. If the name differs from aiops-http-trigger,')
    print('# set SRE_TRIGGER_NAME in Rayfin to the same display name used by setup for the ledger label only.')
    print('# Copy its Trigger URL to SRE_TRIGGER_URL. Set SRE_OPERATORS to approved emails or @domain suffixes.')
    print(f'# SRE_TRIGGER_REVIEW_VERIFIED is {REVIEW_ATTESTATION_FORMAT}: the lowercase host and the last path')
    print('# segment of SRE_TRIGGER_URL. There is no id-only form. Set it only after verifying in the portal that this')
    print('# trigger is in Review mode. It cannot detect a change made in place in the portal, so verify and set it again')
    print('# after any change to the trigger, its agent or its host.')
    for name in sorted(required, key=lambda name: name == 'SRE_TRIGGER_REVIEW_VERIFIED'):
        print(f'npx @microsoft/rayfin-cli@2.1.0 secret set {name}')
    print('# Optional:')
    for name in optional:
        print(f'npx @microsoft/rayfin-cli@2.1.0 secret set {name}')
    return True


# ---------------------------------------------------------------- stage runners

def stage_kql(client, target, uri, args):
    commands = kql_commands()
    require_contract(client, uri, args.database)
    client.execute_schema_commands(uri, args.database, commands)
    verify_kql(client, uri, args.database, commands)
    print(f'kql: installed and verified {len(commands)} commands in {args.database}.')


def stage_smoke(client, target, uri, args):
    ok = print_results(offline_checks())
    require_contract(client, uri, args.database)
    print('OK    live monitoring contract')
    rows = verify_kql(client, uri, args.database, kql_commands())
    print('OK    live ledger schema, retention and functions')
    signals = set()
    for row in rows:
        if row['State'] in ('seen', 'partial') and type(row.get('Rows')) is int and row['Rows'] > 0:
            signals.add(row['Signal'])
        if row['State'] != 'seen':
            reason = 'no rows' if row['State'] == 'no-data' else row['State']
            print(f'WARN  live {reason} from {row["Source"]} ({row["Signal"]}) in 15 minutes; check the collectors before trusting agent answers')
    if args.stage == 'smoke':
        for label, item_type, name in (('Data Agent', 'DataAgent', args.data_agent), ('Operations Agent', 'OperationsAgent', args.ops_agent)):
            item = find_item(client, target['workspaceId'], item_type, name)
            print(('OK    live ' + label + ' exists') if item else ('FAIL  live ' + label + ' is missing'))
            ok = ok and bool(item)
    if not ok:
        print('FAIL  Resolve the failed checks before verification. SRE integration not verified.')
        return 1
    if not all((args.subscription_id, args.tenant_id, args.ledger_client_id, args.agent_identity_client_id)):
        print('PENDING  Supply --subscription-id, --tenant-id, --ledger-client-id and --agent-identity-client-id '
              'to verify the SRE integration. No agent changes made.')
        return 3
    try:
        grants_confirmed = ensure_grants(client, uri, args)
    except bootstrap.FabricError as exc:
        print(f'PENDING  Cannot read Eventhouse grants: {exc}')
        return 3
    if not grants_confirmed:
        return 3
    if not {'logs', 'requests'} <= signals:
        print('PENDING  No usable logs or requests in the last 15 minutes. Check ingestion before testing the tools.')
        return 3
    import sre_integration
    try:
        return 0 if sre_integration.verify(args, target, uri) else 3
    except sre_integration.Pending as exc:
        print(f'PENDING  SRE integration: {exc}')
        return 3
    except (sre_integration.azure.Error, sre_integration.setup.Error) as exc:
        if args.live:
            print(f'PENDING  SRE integration not verified: {exc}')
            return 3
        raise Error(f'SRE integration not verified: {exc}') from exc


def stage_rollback(client, target, uri, args):
    for command in grant_commands(args, drop=True):
        client.execute_schema_commands(uri, args.database, [command])
        print('rollback: ran ' + command.split(' (')[0])
    if args.drop_functions:
        names = ', '.join(function_names())
        client.execute_schema_commands(uri, args.database, [f'.drop functions ({names})'])
        print('rollback: dropped the SreAgent and OpsAgent functions. The ledger table and its data were kept.')
    if args.delete_agents:
        for item_type, endpoint, name in (('DataAgent', 'dataAgents', args.data_agent), ('OperationsAgent', 'operationsAgents', args.ops_agent)):
            item = find_item(client, target['workspaceId'], item_type, name)
            if not item:
                print(f'rollback: {name} not found.')
                continue
            managed(item, name, False)
            client.request('DELETE', f'/workspaces/{target["workspaceId"]}/{endpoint}/{item["id"]}')
            print(f'rollback: deleted {name}.')


def print_offline(args):
    commands = kql_commands()
    if args.stage == 'kql':
        print(f'DRY RUN (offline): {len(commands)} KQL commands for {args.database}: ledger table, 90 day retention, {len(function_names(commands))} functions.')
        print('It first requires the monitoring contract functions AiopsLogs, AiopsRequests and AiopsRequestSources (by column name and type), then verifies the exact ledger schema.')
    elif args.stage == 'grants':
        print('DRY RUN (offline): commands that would run as a database admin:')
        for command in grant_commands(args):
            print('  ' + command)
    elif args.stage == 'integrate':
        print(f'DRY RUN (offline): verify {args.sre_agent}, {args.connector_name}, {args.database} and app {args.app}.')
        print('Use --live for checks only. With --apply, confirm the portal connector and six tool tests, '
              'approve missing caller/credential, instructions, tools, Review trigger, agent-only thread role '
              'and missing Rayfin settings separately. No investigation is run.')
    elif args.stage == 'data-agent':
        parts = data_agent_parts({'workspaceId': NIL_GUID, 'databaseItemId': NIL_GUID}, args.database, style=args.schema_style,
                                 publish=args.publish)
        print(f'DRY RUN (offline): Data Agent {args.data_agent} draft definition with {len(parts)} parts:')
        for item in parts:
            print('  ' + item['path'])
        print('Selected functions: ' + ', '.join(agent_config()['dataAgentElements']['functions']) + ' (no tables).')
        print('It checks the stored selection after every write, and publishes only with --publish, after the draft verifies.')
    elif args.stage == 'ops-agent':
        definition = ops_definition({'workspaceId': NIL_GUID, 'databaseItemId': NIL_GUID})
        print(f'DRY RUN (offline): Operations Agent {args.ops_agent} part {args.ops_part}: stopped, {len(definition["configuration"]["actions"])} actions, '
              f'destination {"set" if "messageDestination" in definition["configuration"] else "not set (configure in the portal)"}.')
        print('It needs a signed-in user token. Then the portal gate: confirm the knowledge source, generate the playbook, save, start.')
    elif args.stage == 'rollback':
        print('DRY RUN (offline): would run')
        for command in grant_commands(args, drop=True):
            print('  ' + command)
        print(f'  drop functions: {args.drop_functions}; delete managed agents: {args.delete_agents}. The ledger table is never dropped.')


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', choices=STAGES, default='plan')
    parser.add_argument('--apply', action='store_true', help='perform the stage; without it every stage is an offline dry run')
    parser.add_argument('--live', action='store_true', help='smoke or integrate: run read-only live checks')
    parser.add_argument('--interactive', action='store_true', help='include operator confirmations in a read-only live check')
    parser.add_argument('--subscription-id', default=os.environ.get('AZURE_SUBSCRIPTION_ID') or os.environ.get('SRE_SUBSCRIPTION_ID'))
    parser.add_argument('--workspace', default='AIops Workspace')
    parser.add_argument('--workspace-id', type=bootstrap.uuid_argument, help='Require this ID for the named workspace.')
    parser.add_argument('--eventhouse', default='AIops')
    parser.add_argument('--database', default='AIops')
    parser.add_argument('--app', default='rti-aiops-app')
    parser.add_argument('--item-id', type=bootstrap.uuid_argument, help='Require this active RTI AIOps Rayfin item ID.')
    parser.add_argument('--resource-group', default='rg-aiops')
    parser.add_argument('--sre-agent', default='sre-aiops')
    parser.add_argument('--connector-name', default=os.environ.get('SRE_CONNECTOR_NAME', 'aiops-eventhouse'),
                        help='name of the Azure Data Explorer connector in the SRE Agent portal')
    parser.add_argument('--data-agent', default='aiops-dataagent')
    parser.add_argument('--ops-agent', default='aiops-opsagent')
    parser.add_argument('--tenant-id', default=os.environ.get('SRE_TENANT_ID'))
    parser.add_argument('--ledger-client-id', default=os.environ.get('SRE_LEDGER_CLIENT_ID'))
    parser.add_argument('--agent-identity-client-id', default=os.environ.get('SRE_AGENT_IDENTITY_CLIENT_ID'))
    parser.add_argument('--publish', action='store_true', help='also write the published Data Agent stage, after the draft verifies')
    parser.add_argument('--adopt', action='store_true', help='allow updating a same-name item this script did not create')
    parser.add_argument('--schema-style', choices=('url', 'version'), default='url')
    parser.add_argument('--ops-part', default=OPS_PART)
    parser.add_argument('--threads-write-kind', choices=('action', 'dataAction'), default='dataAction')
    parser.add_argument('--drop-functions', action='store_true')
    parser.add_argument('--delete-agents', action='store_true')
    return parser


def main(argv=None, client=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.apply and args.stage in PRINT_ONLY + ('smoke',):
        parser.error(f'--stage {args.stage} never writes; omit --apply')
    if args.live and (args.stage not in ('smoke', 'integrate') or args.apply):
        parser.error('--live applies only to read-only smoke or integrate checks')
    if args.interactive and not args.live:
        parser.error('--interactive applies only to --live; integrate --apply always prompts for approvals')
    if args.stage == 'integrate' and args.apply:
        if not (args.workspace_id and args.item_id):
            parser.error('integrate --apply requires --workspace-id and --item-id')
        args.interactive = True
    if args.interactive and not sys.stdin.isatty():
        parser.error('Use an interactive terminal for integration confirmations, not piped input.')
    if args.stage == 'plan':
        return 0 if print_plan(args) else 1
    if args.stage == 'trigger-prompt':
        print(trigger_prompt())
        return 0
    if args.stage in ('azure', 'secrets', 'tools'):
        {'azure': print_azure, 'secrets': print_secrets, 'tools': print_tools}[args.stage](args)
        return 0
    if args.stage == 'smoke' and not args.live:
        return 0 if print_results(offline_checks()) else 1
    if not args.apply and not args.live:
        print_offline(args)
        return 0
    if args.stage in ('integrate', 'smoke'):
        args.tenant_id = args.tenant_id or os.environ.get('AZURE_TENANT_ID')
        args.operators = os.environ.pop('SRE_OPERATORS', '')
        for key in ('SRE_CALLER_CLIENT_SECRET', 'SRE_TRIGGER_URL', 'SRE_TRIGGER_REVIEW_VERIFIED'):
            os.environ.pop(key, None)
    client = client or bootstrap.FabricClient(request_headers={'x-ms-fabric-skill': 'eventhouse-cli'})
    target, uri = resolve(client, args)
    if args.stage == 'kql':
        stage_kql(client, target, uri, args)
    elif args.stage == 'grants':
        ensure_grants(client, uri, args)
    elif args.stage == 'data-agent':
        return 0 if stage_data_agent(client, target, args) else 3
    elif args.stage == 'ops-agent':
        stage_ops_agent(client, target, args)
    elif args.stage in ('smoke', 'integrate'):
        return stage_smoke(client, target, uri, args)
    elif args.stage == 'rollback':
        stage_rollback(client, target, uri, args)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (Error, bootstrap.FabricError) as exc:
        sys.exit(str(exc))
    except (EOFError, KeyboardInterrupt):
        sys.exit('SRE setup interrupted. Check persisted settings before retrying.')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as exc:
        sys.exit(f'SRE Agent setup failed ({type(exc).__name__}). Check configuration and persisted state.')
