#!/usr/bin/env python3
"""Provision the Azure SRE Agent for RTI AIOps in Review mode, from a reviewed ARM template.

Offline and read-only by default. The script renders one resource group deployment: a user-assigned
identity, Reader / Monitoring Reader / Log Analytics Reader on that resource group, and one
Microsoft.App/agents@2026-07-01 resource with actionConfiguration.mode Review and accessLevel Low.
After creation only, grant SRE Agent Administrator on the agent to its verified human creator.
Nothing here can select Autonomous mode or High access. It never creates the resource group, a
connector, an HTTP trigger, a credential or a role for the trigger caller; see the separate
integration stage in docs/sre-agent.md. Writes need --apply, the digest of the reviewed template and a typed
region approval. An ambiguous deployment outcome is never retried.
"""
import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import azure_deployment as azure

Error = azure.Error
API_AGENT = '2026-07-01'
API_IDENTITY = '2023-01-31'
API_ROLE = '2022-04-01'
MODE = 'Review'
ACCESS_LEVEL = 'Low'
MANAGED_TAG = {'managedBy': 'rti-aiops-sre-provision'}
ADMIN_ROLE = 'e79298df-d852-4c6d-84f9-5d13249d1e55'
SUPPORTED_REGIONS = ('australiaeast', 'eastus2', 'swedencentral')
ROLES = (
    ('Reader', 'acdd72a7-3385-48ef-bd42-f606fba81ae7'),
    ('Monitoring Reader', '43d0d8ad-25c7-4714-9337-8ba259a9fe05'),
    ('Log Analytics Reader', '73c42c96-874c-492b-b04d-ab87d138a893'),
)
AGENT_PATH = '/providers/Microsoft.App/agents/'
AGENT_NAME = re.compile(r'^[A-Za-z]([-A-Za-z0-9]{0,30}[A-Za-z0-9])$')
AGENT_ENDPOINT = re.compile(r'https://(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:azuresre\.ai|sre\.azure\.com)/?', re.I | re.ASCII)
IDENTITY_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{2,127}$')
GROUP_NAME = re.compile(r'^(?=.{1,90}$)[\w.()-]*[\w()-]$')
LOCATION = re.compile(r'^[a-z][a-z0-9]{2,30}$')
GUID = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
MODEL_WORD = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
STAGES = ('plan', 'what-if', 'apply', 'verify', 'rollback')
PLACEHOLDER_SUBSCRIPTION = '<SUBSCRIPTION_ID>'


class Settings:
    def __init__(self, args):
        self.subscription = args.subscription_id or PLACEHOLDER_SUBSCRIPTION
        self.tenant = args.tenant_id
        self.group = args.resource_group
        self.location = args.location.lower()
        self.agent = args.sre_agent
        self.identity = args.identity_name or f'id-{args.sre_agent}-reader'
        self.channel = args.upgrade_channel
        self.model = (args.model_provider, args.model_name) if args.model_provider else None
        self.has_subscription = bool(args.subscription_id)
        self.validate(args)

    def validate(self, args):
        if self.has_subscription and not GUID.match(self.subscription):
            raise Error('--subscription-id must be a GUID.')
        if self.tenant and not GUID.match(self.tenant):
            raise Error('--tenant-id must be a GUID.')
        if not GROUP_NAME.match(self.group):
            raise Error('--resource-group is not a valid resource group name.')
        if not AGENT_NAME.match(self.agent):
            raise Error('--sre-agent must be 2-32 letters, digits or hyphens, start with a letter and not end with a hyphen.')
        if not IDENTITY_NAME.match(self.identity):
            raise Error('--identity-name must be 3-128 letters, digits, hyphens or underscores.')
        if not LOCATION.match(self.location):
            raise Error('--location must be an Azure region name such as australiaeast.')
        if self.location not in SUPPORTED_REGIONS and not args.allow_unlisted_region:
            raise Error(f'{self.location} is not in the documented SRE Agent regions ({", ".join(SUPPORTED_REGIONS)}). '
                        'Check https://learn.microsoft.com/azure/sre-agent/overview, then pass --allow-unlisted-region.')
        if bool(args.model_provider) != bool(args.model_name):
            raise Error('--model-provider and --model-name go together; omit both to use the service default.')
        if self.model and not all(MODEL_WORD.match(word) for word in self.model):
            raise Error('--model-provider and --model-name must be simple names.')

    @property
    def scope(self):
        return f'/subscriptions/{self.subscription}/resourceGroups/{self.group}'

    @property
    def agent_id(self):
        return self.scope + AGENT_PATH + self.agent

    @property
    def deployment(self):
        return f'provision-{self.agent}'[:64]


# ---------------------------------------------------------------- template

IDENTITY_ID = "[resourceId('Microsoft.ManagedIdentity/userAssignedIdentities', parameters('identityName'))]"


def assignment_name(role_id):
    return f"guid(resourceGroup().id, parameters('identityName'), '{role_id}')"


def build_template(settings):
    properties = {
        'actionConfiguration': {'mode': MODE, 'accessLevel': ACCESS_LEVEL, 'identity': IDENTITY_ID},
        'knowledgeGraphConfiguration': {'identity': IDENTITY_ID, 'managedResources': ['[resourceGroup().id]']},
        'upgradeChannel': "[parameters('upgradeChannel')]",
    }
    parameters = {
        'agentName': {'type': 'string'},
        'identityName': {'type': 'string'},
        'location': {'type': 'string'},
        'upgradeChannel': {'type': 'string', 'allowedValues': ['Stable', 'Preview']},
    }
    if settings.model:
        parameters['modelProvider'] = {'type': 'string'}
        parameters['modelName'] = {'type': 'string'}
        properties['defaultModel'] = {'provider': "[parameters('modelProvider')]", 'name': "[parameters('modelName')]"}
    assignments = [{
        'type': 'Microsoft.Authorization/roleAssignments',
        'apiVersion': API_ROLE,
        'name': f'[{assignment_name(role_id)}]',
        'dependsOn': [IDENTITY_ID],
        'properties': {
            'roleDefinitionId': f"[subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '{role_id}')]",
            'principalId': f"[reference({IDENTITY_ID[1:-1]}, '{API_IDENTITY}').principalId]",
            'principalType': 'ServicePrincipal',
        },
    } for _, role_id in ROLES]
    return {
        '$schema': 'https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#',
        'contentVersion': '1.0.0.0',
        'metadata': {'description': 'RTI AIOps Azure SRE Agent, Review mode. Generated by scripts/provision-sre-agent.py.'},
        'parameters': parameters,
        'resources': [
            {'type': 'Microsoft.ManagedIdentity/userAssignedIdentities', 'apiVersion': API_IDENTITY,
             'name': "[parameters('identityName')]", 'location': "[parameters('location')]", 'tags': dict(MANAGED_TAG)},
            *assignments,
            {'type': 'Microsoft.App/agents', 'apiVersion': API_AGENT, 'name': "[parameters('agentName')]",
             'location': "[parameters('location')]", 'tags': dict(MANAGED_TAG),
             'identity': {'type': 'UserAssigned', 'userAssignedIdentities': {IDENTITY_ID: {}}},
             'dependsOn': [IDENTITY_ID] + [f"[resourceId('Microsoft.Authorization/roleAssignments', {assignment_name(r)})]" for _, r in ROLES],
             'properties': properties},
        ],
        'outputs': {
            'agentId': {'type': 'string', 'value': "[resourceId('Microsoft.App/agents', parameters('agentName'))]"},
            'identityClientId': {'type': 'string', 'value': f"[reference({IDENTITY_ID[1:-1]}, '{API_IDENTITY}').clientId]"},
            'identityPrincipalId': {'type': 'string', 'value': f"[reference({IDENTITY_ID[1:-1]}, '{API_IDENTITY}').principalId]"},
        },
    }


def build_parameters(settings):
    values = {'agentName': settings.agent, 'identityName': settings.identity, 'location': settings.location,
              'upgradeChannel': settings.channel}
    if settings.model:
        values['modelProvider'], values['modelName'] = settings.model
    return {
        '$schema': 'https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#',
        'contentVersion': '1.0.0.0',
        'parameters': {name: {'value': value} for name, value in values.items()},
    }


def digest(settings):
    payload = {'scope': settings.scope, 'template': build_template(settings), 'parameters': build_parameters(settings),
               'newAgentCreatorGrant': {'role': ADMIN_ROLE, 'scope': settings.agent_id, 'principalType': 'User'}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def write_files(settings, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = (folder / 'sre-agent.template.json', folder / 'sre-agent.parameters.json')
    for path, content in zip(paths, (build_template(settings), build_parameters(settings))):
        path.write_text(json.dumps(content, indent=2) + '\n', encoding='utf-8')
    return paths


# ---------------------------------------------------------------- az

def az_runner(argv, timeout=900):
    executable = shutil.which('az')
    if not executable:
        raise Error('Azure CLI (az) is required for this stage.')
    try:
        result = subprocess.run([executable, *argv], capture_output=True, text=True, encoding='utf-8', timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 124, '', 'timed out'
    return result.returncode, result.stdout, result.stderr


def first_line(text):
    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    return lines[0][:300] if lines else 'no error text'


def az_json(runner, argv):
    code, out, err = runner([*argv, '--only-show-errors', '-o', 'json'])
    if code != 0:
        raise Error(f'az {" ".join(argv[:2])} failed: {first_line(err)}')
    try:
        return json.loads(out) if out.strip() else None
    except ValueError as exc:
        raise Error(f'az {" ".join(argv[:2])} returned unreadable output.') from exc


def preflight(runner, settings, args, *, adoption=True):
    """Read-only checks that the deployment targets the intended account, group, region and agent name."""
    account = az_json(runner, ['account', 'show'])
    if account.get('id', '').lower() != settings.subscription.lower():
        raise Error('The signed-in Azure CLI subscription is not --subscription-id. Run az login / az account set first.')
    if settings.tenant and account.get('tenantId', '').lower() != settings.tenant.lower():
        raise Error('The signed-in Azure CLI tenant is not --tenant-id.')
    if account.get('environmentName') != 'AzureCloud':
        raise Error('Only the Azure public cloud is supported by this script.')
    group = az_json(runner, ['group', 'show', '--name', settings.group, '--subscription', settings.subscription])
    if (group.get('location') or '').lower() != settings.location:
        raise Error(f'Resource group {settings.group} is in {group.get("location")}, not {settings.location}. Not changing region.')
    if group.get('properties', {}).get('provisioningState') != 'Succeeded':
        raise Error(f'Resource group {settings.group} is not in a Succeeded state.')
    state = az_json(runner, ['provider', 'show', '--namespace', 'Microsoft.App', '--subscription', settings.subscription,
                             '--query', 'registrationState'])
    if state != 'Registered':
        raise Error(f'Resource provider Microsoft.App is {state}. Register it with an administrator; this script does not.')
    agents = az_json(runner, ['resource', 'list', '--resource-group', settings.group, '--subscription',
                              settings.subscription, '--resource-type', 'Microsoft.App/agents'])
    if not isinstance(agents, list) or not all(isinstance(item, dict) and isinstance(item.get('name'), str)
                                               and item['name'] for item in agents):
        raise Error('Cannot verify whether the SRE Agent already exists.')
    existing = [item for item in agents if item['name'].lower() == settings.agent.lower()]
    if adoption and existing and (existing[0].get('tags') or {}).get('managedBy') != MANAGED_TAG['managedBy'] and not args.adopt:
        raise Error(f'An agent named {settings.agent} already exists and was not created by this script. Pass --adopt to update it.')
    caller = account.get('user')
    return bool(existing), isinstance(caller, dict) and caller.get('type') == 'user'


def signed_in_creator(runner):
    user = az_json(runner, ['ad', 'signed-in-user', 'show', '--query', '{id:id,userPrincipalName:userPrincipalName}'])
    if (not isinstance(user, dict) or not GUID.fullmatch(str(user.get('id')))
            or not isinstance(user.get('userPrincipalName'), str) or not user['userPrincipalName'].strip()):
        raise Error('Cannot verify the signed-in creator in Microsoft Entra. No deployment attempted.')
    return user['id'].lower(), user['userPrincipalName'].lower()


def read_agent(runner, settings):
    return az_json(runner, ['resource', 'show', '--ids', settings.agent_id, '--api-version', API_AGENT])


def grant_creator_admin(runner, settings, creator):
    principal, upn = creator
    agent = read_agent(runner, settings)
    system = agent.get('systemData') if isinstance(agent, dict) else None
    if (not isinstance(system, dict) or str(agent.get('id')).lower() != settings.agent_id.lower()
            or system.get('createdByType') != 'User' or str(system.get('createdBy')).lower() not in (principal, upn)):
        raise Error('Cannot verify the signed-in user as the new agent creator. No Administrator role granted. '
                    'Check the agent resource and its creator in Azure.')

    def cli(*args):
        return az_json(runner, [*args, '--subscription', settings.subscription])

    for assignment in azure.bootstrap.role_assignments(cli, principal, settings.agent_id, '--role', ADMIN_ROLE):
        if (assignment['scope'].lower() == settings.agent_id.lower()
                and assignment['roleDefinitionId'].rsplit('/', 1)[-1].lower() == ADMIN_ROLE):
            if assignment.get('condition'):
                raise Error('Review conditional SRE Agent Administrator access for the creator before granting access.')
            print(f'Verified existing SRE Agent Administrator for the creator on {settings.agent_id}.')
            return
    azure.grant_and_verify(cli, principal, 'User', settings.agent_id, ADMIN_ROLE, 'SRE Agent Administrator')


def require_live(settings, args):
    if not settings.has_subscription:
        raise Error('--subscription-id (or SRE_SUBSCRIPTION_ID) is required for live stages.')


def trigger_name():
    name = os.environ.get('SRE_TRIGGER_NAME', 'aiops-http-trigger').strip()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,127}', name):
        raise Error('SRE_TRIGGER_NAME must be a simple HTTP trigger name, not a URL.')
    return name


# ---------------------------------------------------------------- stages

GATES = (
    'SRE Agent Administrator allows management and action approval. No user role is granted on updates, adoption '
    'or service principal deployments.',
    'After provisioning (docs/sre-agent.md): test the Azure Data Explorer connector for the selected database '
    '(mandatory, hidden from the meta agent) and Kusto tools before approving the trigger, caller role and secrets.',
    'No connector is created here because its tool-access and meta-agent visibility settings have no documented ARM property, so '
    'a connector made without them could expose raw tables to the agent.',
)


def stage_plan(settings, args):
    print(f'DRY RUN (offline): Azure SRE Agent {settings.agent} in {settings.group} ({settings.location}), mode {MODE}, access {ACCESS_LEVEL}.')
    print(f'  1. Microsoft.ManagedIdentity/userAssignedIdentities {settings.identity} ({API_IDENTITY})')
    for role, _ in ROLES:
        print(f'  2. {role} for that identity on {settings.scope}')
    print(f'  3. Microsoft.App/agents {settings.agent} ({API_AGENT}): actionConfiguration.mode {MODE}, accessLevel {ACCESS_LEVEL}, upgrade channel {settings.channel}'
          + (f', model {settings.model[0]}/{settings.model[1]}' if settings.model else ', service default model'))
    print(f'  4. New agent only: grant SRE Agent Administrator to the verified signed-in human creator on {settings.agent_id} only.')
    print(f'  Verify (user login): check existing HTTP trigger {trigger_name()} under Automation > HTTP triggers. '
          'This ARM stage never creates, edits or invokes it. A person must confirm Review mode.')
    if args.setup_values:
        print(f'SRE_REVIEWED_SHA256={digest(settings)}')
        print(f'SRE_APPROVED_REGION={settings.location}')
    else:
        print(f'Template and parameters digest (pass to apply): {digest(settings)}')
    if not settings.has_subscription:
        print(f'The digest is final only with --subscription-id; it currently uses {PLACEHOLDER_SUBSCRIPTION}.')
    if args.out:
        template, parameters = write_files(settings, args.out)
        print(f'Wrote {template} and {parameters}. They hold no secrets.')
    print('Approval gates before --stage apply:')
    print(f'  - Region: SRE Agent data is stored in {settings.location}. Verify the Fabric capacity region and your residency rules before any cross-geo access;')
    print('    the default model provider can process data globally (not covered by EU Data Boundary). Pass --approve-region once approved.')
    print('  - Cost: SRE Agent is billed separately. Review pricing before creating it.')
    print('  - Permission: the deployer needs Owner, or Contributor plus User Access Administrator, on the group; Microsoft.App must be registered.')
    for line in GATES:
        print(f'  - {line}')
    print('Order: --stage plan, --stage what-if --live, review, --stage apply --apply, --stage verify --live, then the portal gates.')
    return 0


def stage_what_if(runner, settings, args):
    require_live(settings, args)
    existing, user_login = preflight(runner, settings, args)
    print(f'what-if: agent {settings.agent} {"exists (managed)" if existing else "does not exist yet"}. Running ARM what-if (read-only).')
    if user_login and not existing:
        print(f'After creation, outside ARM what-if: SRE Agent Administrator for the verified creator on {settings.agent_id} only.')
    with tempfile.TemporaryDirectory() as folder:
        template, parameters = write_files(settings, folder)
        code, out, err = runner(['deployment', 'group', 'what-if', '--resource-group', settings.group, '--subscription', settings.subscription,
                                 '--template-file', str(template), '--parameters', f'@{parameters}', '--no-prompt', 'true', '--only-show-errors'])
    if code != 0:
        raise Error(f'what-if failed: {first_line(err)}')
    print(out)
    print(f'Digest for apply: {digest(settings)}')
    return 0


def stage_apply(runner, settings, args):
    require_live(settings, args)
    if args.reviewed_sha256 != digest(settings):
        raise Error('--reviewed-sha256 must equal the digest printed by --stage plan for these exact inputs.')
    if (args.approve_region or '').lower() != settings.location:
        raise Error(f'--approve-region must be {settings.location}, typed to confirm the region, data residency, model and cost approval.')
    existing, user_login = preflight(runner, settings, args)
    creator = signed_in_creator(runner) if user_login and not existing else None
    with tempfile.TemporaryDirectory() as folder:
        template, parameters = write_files(settings, folder)
        code, out, err = runner(['deployment', 'group', 'create', '--resource-group', settings.group, '--subscription', settings.subscription,
                                 '--name', settings.deployment, '--template-file', str(template), '--parameters', f'@{parameters}',
                                 '--no-prompt', 'true', '--only-show-errors', '-o', 'json'])
    if code != 0:
        raise Error(f'The deployment request failed or its outcome is unknown ({first_line(err)}). It is not retried. Inspect '
                    f'`az deployment group show -g {settings.group} -n {settings.deployment}`, then run --stage verify --live.')
    try:
        outputs = json.loads(out)['properties']['outputs']
        deployed_id = outputs['agentId']['value']
    except (ValueError, KeyError, TypeError) as exc:
        raise Error('Cannot confirm the deployed agent ID. Inspect the deployment before retrying.') from exc
    if str(deployed_id).lower() != settings.agent_id.lower():
        raise Error('The deployed agent ID does not match the approved agent. Check the deployment before retrying.')
    print(f'apply: deployment {settings.deployment} accepted. Agent: {deployed_id}')
    if creator:
        grant_creator_admin(runner, settings, creator)
    client = outputs.get('identityClientId', {}).get('value')
    print(f'Agent identity client id (use for the Eventhouse viewer grant, not a secret): {client or "see az identity show"}')
    print('Next: --stage verify --live, then the portal gates in docs/sre-agent.md (connector, Kusto tools, HTTP trigger).')
    return 0


def identity_state(runner, settings):
    return az_json(runner, ['identity', 'show', '--resource-group', settings.group, '--name', settings.identity, '--subscription', settings.subscription])


def agent_origin(agent_id, agent):
    properties = agent.get('properties')
    endpoint = properties.get('agentEndpoint') if isinstance(properties, dict) else None
    if (str(agent.get('id')).lower() != agent_id.lower()
            or not isinstance(endpoint, str) or not AGENT_ENDPOINT.fullmatch(endpoint)):
        raise Error('cannot verify the agent endpoint. Check Automation > HTTP triggers in the portal.')
    return endpoint.removesuffix('/').lower()


def trigger_inventory(arm, agent_id, agent):
    origin = agent_origin(agent_id, agent)
    try:
        token = azure.bootstrap.azure_cli_token('https://azuresre.dev', subscription=arm.subscription, profile=arm.profile)
        request = urllib.request.Request(origin + '/api/v1/httptriggers', headers={'Authorization': 'Bearer ' + token})
        with arm.opener.open(request, timeout=30) as response:
            status = response.status
            items = json.load(response)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise Error(f'listing triggers failed (HTTP {exc.code}). Check the signed-in user and portal access.') from exc
    except (Error, OSError, http.client.HTTPException) as exc:
        raise Error('cannot read the trigger list. Check Azure CLI sign-in and the SRE Agent data endpoint.') from exc
    except ValueError as exc:
        raise Error('invalid response from the trigger list. Expected JSON.') from exc
    if status != 200 or not isinstance(items, list) or not all(isinstance(t, dict) and isinstance(t.get('name'), str) for t in items):
        raise Error('invalid response from the trigger list. Check Automation > HTTP triggers.')
    return items


def checked_trigger_url(origin, trigger):
    trigger_id = trigger.get('id')
    if (not isinstance(trigger_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', trigger_id)
            or trigger.get('triggerUrl') != f'{origin}/api/v1/httptriggers/trigger/{trigger_id}'):
        raise Error('cannot confirm the trigger URL belongs to this agent and trigger ID.')
    return trigger['triggerUrl']


def report_http_trigger(arm, agent_id, agent, unverified):
    label = 'SRE HTTP trigger'
    try:
        name = trigger_name()
        label += ' ' + name
        items = trigger_inventory(arm, agent_id, agent)
    except Error as exc:
        unverified(f'{label}: {exc}')
        return
    if not items:
        unverified(f'{label}: no HTTP triggers visible. Confirm the tenant, agent and access in Automation > HTTP triggers. '
                   'If none exists, test the Eventhouse connector and all six Kusto tools, then obtain approval '
                   'for a first Review-mode trigger in the integration stage.')
        return
    matches = [t for t in items if t['name'].casefold() == name.casefold()]
    if len(matches) != 1 or matches[0]['name'] != name:
        reason = 'not found' if not matches else 'multiple matches'
        unverified(f'{label}: {reason}. Clear search and status filters in Automation > HTTP triggers and '
                   'check SRE_TRIGGER_NAME. Do not create a duplicate.')
        return
    trigger = matches[0]
    try:
        url = checked_trigger_url(agent_origin(agent_id, agent), trigger)
    except Error as exc:
        unverified(f'{label}: {exc}')
        return
    enabled, mode, prompt = (trigger.get(key) for key in ('triggerEnabled', 'agentMode', 'agentPrompt'))
    if not isinstance(enabled, bool) or not isinstance(mode, str) or not isinstance(prompt, str):
        unverified(f'{label}: missing status, autonomy or prompt. Inspect the existing trigger in Automation.')
        return
    setup = azure.load_script('setup-sre-agent')
    try:
        same_prompt = prompt.replace('\r\n', '\n').strip() == setup.trigger_prompt()
    except (setup.Error, OSError, UnicodeError):
        unverified(f'{label}: cannot read the local RTI prompt. Check scripts/sre-agent-config/trigger-prompt.md.')
        return
    review = mode.lower() == 'review'
    summary = (f'{label}: {"On" if enabled else "Off"}; {"Review" if review else "not Review"}; '
               f'RTI prompt {"matches" if same_prompt else "differs"}.')
    if enabled and review and same_prompt:
        print('PASS: ' + summary + ' Metadata only; a person must still confirm Review in the portal.')
        return url
    else:
        unverified(summary + ' After testing the Eventhouse connector and all six Kusto tools, review the existing trigger in Automation > HTTP triggers. '
                   'Print the expected prompt with python scripts/setup-sre-agent.py --stage trigger-prompt.')


def report_portal_access(arm, agent_id, unverified, *, agent=None):
    label = f'SRE Agent portal RBAC for the signed-in Azure CLI user at {agent_id}'
    read = 'Microsoft.App/agents/threads/read'
    write = 'Microsoft.App/agents/threads/write'
    try:
        if agent is None:
            agent = arm.get(agent_id, API_AGENT, optional=True)
        if agent is None:
            unverified(f'{label}: agent not found. Check again after provisioning.')
            return
        report_http_trigger(arm, agent_id, agent, unverified)
        access = arm.action_statuses(agent_id, (read, write), data_plane=True)
    except azure.Error as exc:
        unverified(f'{label}: {exc}')
        return
    message = f'{label}: view threads={access[read]}; chat={access[write]}.'
    if access[read] == access[write] == 'granted':
        print('PASS: ' + message)
    else:
        unverified(message + ' SRE Agent Reader allows viewing. SRE Agent Standard User adds chat and other '
                   'permissions. This check does not assign user roles.')


def verify_agent(agent, agent_id, identity, identity_id, cli):
    scope = agent_id.rsplit(AGENT_PATH, 1)[0]
    properties = agent.get('properties') or {}
    action = properties.get('actionConfiguration') or {}
    graph = properties.get('knowledgeGraphConfiguration') or {}
    problems = []
    if str(agent.get('id')).lower() != agent_id.lower():
        raise Error('verify failed: the agent ID does not match the selected resource.')
    for key, expected in (('provisioningState', 'Succeeded'), ('runningState', 'Running'), ('powerState', 'Running')):
        if properties.get(key) != expected:
            problems.append(f'{key} is not {expected}')
    if action.get('mode') != MODE:
        problems.append(f'run mode is {action.get("mode")}, not {MODE}')
    if action.get('accessLevel') != ACCESS_LEVEL:
        problems.append(f'access level is {action.get("accessLevel")}, not {ACCESS_LEVEL}')
    client_id = identity.get('clientId') if isinstance(identity, dict) else None
    if not isinstance(client_id, str) or not GUID.fullmatch(client_id):
        raise Error('verify failed: missing or invalid client ID for the managed identity.')
    principal = identity.get('principalId')
    if (not isinstance(principal, str) or not GUID.fullmatch(principal)
            or str(identity.get('id')).lower() != identity_id.lower()):
        raise Error('verify failed: missing or mismatched identity or principal ID.')
    assigned = (agent.get('identity') or {}).get('userAssignedIdentities')
    if (not isinstance(assigned, dict) or {key.lower() for key in assigned} != {identity_id.lower()}
            or any(str(config.get('identity')).lower() != identity_id.lower() for config in (action, graph))):
        problems.append('the agent does not use the expected user-assigned identity')
    if [str(r).lower() for r in graph.get('managedResources') or []] != [scope.lower()]:
        problems.append('the managed resources do not match the selected resource group')
    roles = {role_id: name for name, role_id in ROLES}
    granted = set()
    for assignment in azure.bootstrap.role_assignments(cli, principal, scope):
        role_id = assignment['roleDefinitionId'].rsplit('/', 1)[-1].lower()
        if assignment['scope'].lower() != scope.lower() or assignment.get('condition'):
            problems.append('unexpected scope or conditional role on the managed identity')
        elif role_id not in roles:
            problems.append('unexpected roles: ' + str(assignment.get('roleDefinitionName') or role_id))
        else:
            granted.add(roles[role_id])
    missing = set(roles.values()) - granted
    if missing:
        problems.append('missing roles: ' + ', '.join(sorted(missing)))
    if problems:
        raise Error('verify failed: ' + '; '.join(problems) + '.')
    return client_id.lower()


def stage_verify(runner, settings, args):
    require_live(settings, args)
    _, user_login = preflight(runner, settings, args, adoption=False)
    agent = read_agent(runner, settings)
    expected = f'{settings.scope}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{settings.identity}'
    client_id = verify_agent(agent, settings.agent_id, identity_state(runner, settings), expected,
                             lambda *cmd: az_json(runner, [*cmd, '--subscription', settings.subscription]))
    print(f'verify: {settings.agent} is Running in {MODE} mode, access {ACCESS_LEVEL}, using {settings.identity}. '
          f'Direct role assignments on {settings.group}: {", ".join(name for name, _ in ROLES)}. Inherited access is not checked.')
    print(f'SRE_AGENT_IDENTITY_CLIENT_ID={client_id}' if args.setup_values else f'Agent identity client id: {client_id}')
    if user_login:
        report_portal_access(azure.ArmReader(subscription=settings.subscription), settings.agent_id,
                             lambda message: print('UNVERIFIED: ' + message), agent=agent)
    print('Infrastructure only, not RTI AIOps readiness. Run the integration checks for the connector, tools, trigger, caller and app.')
    return 0


def stage_rollback(runner, settings, args):
    steps = [f'az resource delete --ids {settings.agent_id} --api-version {API_AGENT}',
             f'az role assignment delete --ids <the Reader roles listed for the identity on {settings.scope}>',
             f'az identity delete --resource-group {settings.group} --name {settings.identity}']
    if not args.apply:
        print('DRY RUN (offline): rollback would run, only for resources tagged managedBy=' + MANAGED_TAG['managedBy'] + ':')
        for step in steps:
            print('  ' + step)
        print('Also remove, by hand, anything you created from the portal gates: connector, HTTP trigger, tools, caller role assignment.')
        return 0
    require_live(settings, args)
    if args.confirm_delete != settings.agent:
        raise Error(f'--confirm-delete must equal the agent name {settings.agent}.')
    preflight(runner, settings, args, adoption=False)
    agent = read_agent(runner, settings)
    identity = identity_state(runner, settings)
    for label, item in (('agent', agent), ('identity', identity)):
        if (item.get('tags') or {}).get('managedBy') != MANAGED_TAG['managedBy']:
            raise Error(f'The {label} was not created by this script; delete it yourself.')
    assignments = az_json(runner, ['role', 'assignment', 'list', '--assignee', identity['principalId'], '--scope', settings.scope,
                                   '--query', '[].id']) or []
    code, _, err = runner(['resource', 'delete', '--ids', settings.agent_id, '--api-version', API_AGENT, '--only-show-errors'])
    if code != 0:
        raise Error(f'Deleting the agent failed: {first_line(err)}. Nothing else was removed.')
    for assignment in assignments:
        runner(['role', 'assignment', 'delete', '--ids', assignment, '--only-show-errors'])
    runner(['identity', 'delete', '--resource-group', settings.group, '--name', settings.identity, '--subscription', settings.subscription, '--only-show-errors'])
    print(f'rollback: removed {settings.agent}, {len(assignments)} role assignment(s) and {settings.identity}. Remove the portal-created items by hand.')
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--stage', choices=STAGES, default='plan')
    parser.add_argument('--apply', action='store_true', help='perform apply or rollback; every stage is otherwise offline or read-only')
    parser.add_argument('--live', action='store_true', help='allow the read-only Azure calls of what-if and verify')
    parser.add_argument('--subscription-id', default=os.environ.get('SRE_SUBSCRIPTION_ID'))
    parser.add_argument('--tenant-id', default=os.environ.get('SRE_TENANT_ID'))
    parser.add_argument('--resource-group', default='rg-aiops')
    parser.add_argument('--location', default='australiaeast')
    parser.add_argument('--sre-agent', default='sre-aiops')
    parser.add_argument('--identity-name', help='default: id-<sre-agent>-reader')
    parser.add_argument('--upgrade-channel', choices=('Stable', 'Preview'), default='Stable')
    parser.add_argument('--model-provider', help='optional, with --model-name; default is the service default model')
    parser.add_argument('--model-name')
    parser.add_argument('--allow-unlisted-region', action='store_true')
    parser.add_argument('--adopt', action='store_true', help='update a same-name agent this script did not create')
    parser.add_argument('--reviewed-sha256', help='digest from --stage plan, required by apply')
    parser.add_argument('--approve-region', help='type the region to confirm the region, residency, model and cost approval')
    parser.add_argument('--confirm-delete', help='type the agent name to confirm rollback --apply')
    parser.add_argument('--out', help='plan only: write the template and parameters to this folder')
    parser.add_argument('--setup-values', action='store_true',
                        help='Print named setup.sh values: digest and region for plan, identity client ID for verify.')
    return parser


def main(argv=None, runner=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.apply and args.stage not in ('apply', 'rollback'):
        parser.error(f'--stage {args.stage} never writes; omit --apply')
    if args.stage == 'apply' and not args.apply:
        parser.error('--stage apply needs --apply; without it use --stage plan or what-if')
    if args.live and args.stage not in ('what-if', 'verify'):
        parser.error('--live applies only to --stage what-if and verify')
    if args.stage in ('what-if', 'verify') and not args.live:
        parser.error(f'--stage {args.stage} calls Azure read-only and needs --live')
    settings = Settings(args)
    if args.setup_values and (args.stage not in ('plan', 'verify') or not settings.has_subscription):
        parser.error('--setup-values requires a subscription ID and --stage plan or --stage verify')
    if args.stage == 'plan':
        return stage_plan(settings, args)
    if args.stage == 'rollback' and not args.apply:
        return stage_rollback(None, settings, args)
    runner = runner or az_runner
    return {'what-if': stage_what_if, 'apply': stage_apply, 'verify': stage_verify, 'rollback': stage_rollback}[args.stage](runner, settings, args)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Error as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.exit(f'SRE Agent provisioning failed ({type(exc).__name__}). Check the inputs and Azure state; nothing was retried.')
