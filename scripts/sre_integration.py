"""Guided, read-back-verified RTI AIOps integration. Never call the investigation endpoint."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

import azure_deployment as azure

settings = azure.load_script("configure-aiops-agents")
provision = settings.provision
rayfin = settings.rayfin
setup = settings.setup
Pending = settings.Pending
THREADS = {"Microsoft.App/agents/threads/read", "Microsoft.App/agents/threads/write"}
OWNERSHIP = {"sourcePluginInstallation", "workspacePath", "sourceCodeRepo", "isBuiltIn", "isSystem"}
READ_ONLY = OWNERSHIP | {"createdAt", "updatedAt", "etag"}


def require_confirmation(interactive, message, word):
    if not interactive:
        raise Pending(message + f" Requires interactive {word} confirmation.")
    print(message)
    if input(f"Type {word} to confirm, or Enter to leave pending: ") != word:
        raise Pending(f"Missing {word} confirmation.")


class Extensions:
    """Only the named configuration routes in Microsoft's terraform-provider-sreagent contracts."""

    def __init__(self, arm, agent_id, agent, before_write=None):
        self.arm = arm
        self.agent_id = agent_id
        self.agent = agent
        self.before_write = before_write
        self.origin = provision.agent_origin(agent_id, agent)
        self.token = azure.bootstrap.azure_cli_token("https://azuresre.dev", subscription=arm.subscription, profile=arm.profile)

    def request(self, kind, name, body=None):
        if body is not None and not self.before_write:
            raise azure.Error("SRE configuration is read-only for this check.")
        route = {"ExtendedAgentTool": "tools", "HttpTrigger": "httpTriggers", "GlobalSettings": "globalSettings"}[kind]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,127}", name):
            raise azure.Error("Invalid SRE configuration name.")
        url = f"{self.origin}/api/v2/extendedAgent/{route}/{urllib.parse.quote(name)}"
        request = urllib.request.Request(url, method="GET" if body is None else "PUT",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": "Bearer " + self.token, "Accept": "application/json",
                                                  "Content-Type": "application/json"})
        try:
            with self.arm.opener.open(request, timeout=30) as response:
                if response.headers.get_content_type() == "text/html":
                    raise azure.Error(f"SRE route {route} returned HTML. Inspect the portal before retrying.")
                if body is not None:
                    if response.status not in (200, 201, 202, 204):
                        raise azure.Error(f"Unexpected {route} update status. Check persisted state.")
                    return response.status
                if response.status != 200:
                    raise azure.Error(f"Unexpected {route} read status. Check portal access.")
                item = json.load(response)
        except urllib.error.HTTPError as exc:
            with exc:
                if (body is None and exc.code == 404 and kind != "GlobalSettings"
                        and exc.headers.get_content_type() in ("application/json", "application/problem+json")):
                    try:
                        problem = json.load(exc)
                    except ValueError as invalid:
                        raise azure.Error(f"Unconfirmed {route} lookup. Refusing to create {name}.") from invalid
                    if kind == "ExtendedAgentTool" and problem == {"status": 404}:
                        return None
                    if (kind == "HttpTrigger" and isinstance(problem, dict)
                            and problem.get("error") == f"HTTP trigger {name} not found"):
                        return None
            raise azure.Error(f"SRE {request.get_method()} {route} failed (HTTP {exc.code}). Check access and persisted state.") from exc
        except (ValueError, OSError, http.client.HTTPException) as exc:
            raise azure.Error(f"Cannot confirm SRE {route} response. Inspect the portal before retrying.") from exc
        if (not isinstance(item, dict) or item.get("name") != name or item.get("type") != kind
                or not isinstance(item.get("properties"), dict)):
            raise azure.Error(f"Unexpected SRE {route} readback for {name}. No matching definition confirmed.")
        if any(obj.get(key) for obj in (item, item["properties"]) for key in OWNERSHIP):
            raise Pending(f"{name} is externally managed. Review it with its owner.")
        return item["properties"]

    def save(self, kind, name, before, properties):
        if not self.before_write:
            raise azure.Error("SRE configuration is read-only for this check.")
        self.before_write()
        if self.request(kind, name) != before:
            raise azure.Error(f"{name} changed during review. Refusing to overwrite it.")
        status = self.request(kind, name, {"name": name, "type": kind, "properties": properties})
        # A 202 or a trigger ID is only an acknowledgement. Never replay a PUT.
        after = self.request(kind, name)
        if status == 202:
            for delay in (1, 2, 4):
                if after != before:
                    break
                time.sleep(delay)
                after = self.request(kind, name)
        if not after or after == before:
            raise azure.Error(f"Cannot confirm saved {name}. Check the portal before retrying.")
        return after


def check_connector_metadata(arm, agent_id, identity_id, uri, args):
    path = agent_id + "/connectors/" + args.connector_name
    connector = arm.get(path, provision.API_AGENT, optional=True)
    if not connector:
        raise Pending(f"Missing Eventhouse connector {args.connector_name}; a Log Analytics connector is not a substitute.")
    props = connector.get("properties")
    if str(connector.get("id")).lower() != path.lower() or not isinstance(props, dict):
        raise Pending("Cannot confirm the selected connector resource.")
    # ARM can return the cluster origin alone. It does not prove which database the group uses.
    endpoint = str(props.get("endpoint")).removesuffix("/").removesuffix("/" + args.database)
    if (props.get("provisioningState") != "Succeeded"
            or str(props.get("identity")).lower() != identity_id.lower()
            or str(props.get("dataConnectorType")).lower() not in ("kusto", "azuremcpkusto")
            or endpoint.lower().removesuffix(":443") != uri.rstrip("/").lower().removesuffix(":443")):
        raise Pending("Cannot confirm the named Kusto connector, its endpoint, identity and provisioning state. "
                      "Inspect the cluster groups in the portal. Do not use a legacy connector as a workaround.")


def check_connector(arm, agent_id, identity_id, uri, args):
    name = args.connector_name
    if not provision.AGENT_NAME.fullmatch(name):
        raise azure.Error("Invalid SRE connector name.")
    target = uri.rstrip("/") + "/" + args.database
    action = "Select or create" if args.apply else "Inspect"
    print(f"Portal: Build + setup > Extensions > Connectors. {action} Azure Data Explorer (Azure MCP Kusto) "
          f"connector {name} on {args.sre_agent} for {target}. Use {identity_id} for the connector and cluster group.")
    if args.interactive:
        require_confirmation(True, "Confirm the saved Azure MCP Kusto connector is hidden from the meta agent, the only "
                             "cluster uses this identity and database, and Test connection shows Connected.", "CONNECTED")
    check_connector_metadata(arm, agent_id, identity_id, uri, args)
    if not args.interactive:
        raise Pending("ARM metadata cannot prove cluster connectivity, group identity or meta-agent visibility. "
                      "Confirm these in the portal with --live --interactive or guided setup.")
    return True


def matches_tool(actual, expected):
    if not actual or any(actual.get(key) != value for key, value in expected.items() if key != "parameters"):
        return False
    if any(actual.get(key) is not None for key in ("clusterUri", "clusterHint", "function", "file", "regionalClusterGroups")):
        return False
    parameters = actual.get("parameters")
    if not isinstance(parameters, list) or not all(isinstance(p, dict) and p.get("value") is None for p in parameters):
        return False
    fields = ("name", "type", "description")
    return (len(parameters) == len(expected["parameters"])
            and all(any(all(p.get(k) == required[k] for k in fields) for p in parameters)
                    for required in expected["parameters"]))


def tool_inventory(api, args):
    tools = setup.kusto_tools(setup.agent_config(), args.connector_name, args.database)
    missing = []
    for tool in tools:
        actual = api.request(tool["type"], tool["name"])
        if actual is None:
            missing.append(tool)
        elif not matches_tool(actual, tool["properties"]):
            raise Pending(f'{tool["name"]} differs from the reviewed Query tool. Compare --stage tools; not overwriting it.')
    current = api.request("GlobalSettings", "default")
    instructions = setup.prompt_body("sre-agent-instructions.md")
    saved = current.get("customInstructions")
    if not isinstance(saved, str) or (saved.strip() and saved.replace("\r\n", "\n").strip() != instructions):
        raise Pending("Review agent-wide custom instructions against sre-agent-instructions.md; not overwriting them.")
    permissions = current.get("toolPermissions")
    statuses = current.get("toolStatuses")
    if not isinstance(statuses, list) or not all(isinstance(s, dict) and isinstance(s.get("name"), str) for s in statuses):
        raise Pending("Incomplete global tool settings. Check the agent's enabled tools.")
    if permissions is not None:
        for key in ("allow", "ask", "deny"):
            rules = permissions.get(key) if isinstance(permissions, dict) else None
            if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
                raise Pending("Incomplete global tool permissions. Check the settings in the portal.")
    denied = permissions["deny"] if permissions is not None else []
    if ("*" in denied or any(name in denied for name in setup.TOOL_NAMES)
            or any(s["name"] in setup.TOOL_NAMES and s.get("enabled") is not True for s in statuses)):
        raise Pending("A required Kusto tool is disabled or denied. Check the agent's tool settings.")
    return missing, current


def verify_tools(api, args):
    missing, current = tool_inventory(api, args)
    if missing or not current["customInstructions"].strip():
        raise Pending("A tool or the agent instructions changed during verification. Test again.")


def check_tools(api, args, can_edit, connected):
    missing, current = tool_inventory(api, args)
    needs_instructions = not current["customInstructions"].strip()
    if missing or needs_instructions:
        plan = [t["name"] for t in missing] + (["empty agent-wide custom instructions"] if needs_instructions else [])
        require_confirmation(can_edit and connected, "Install only missing definitions: " + ", ".join(plan) + ".", "INSTALL")
        if needs_instructions:
            if not isinstance(current.get("skillStatuses"), list):
                raise Pending("Incomplete global settings. Set custom instructions in the portal.")
            desired = {k: v for k, v in current.items() if k not in READ_ONLY}
            desired["customInstructions"] = setup.prompt_body("sre-agent-instructions.md")
            readback = api.save("GlobalSettings", "default", current, desired)
            if not readback or any(readback.get(k) != v for k, v in desired.items()):
                raise azure.Error("Global settings were not confirmed unchanged apart from the instructions. Inspect the portal.")
        for tool in missing:
            actual = api.save(tool["type"], tool["name"], None, tool["properties"])
            if not matches_tool(actual, tool["properties"]):
                raise azure.Error(f'Cannot verify saved tool {tool["name"]}. Inspect the tool before retrying.')
    if not connected:
        raise Pending("The six tool definitions do not prove a working connector.")
    require_confirmation(args.interactive, "Confirm all six tools passed Test with real inputs in Agent Canvas and only "
                         "these Kusto tools are attached. Verify the agent cannot list tables, run ad hoc KQL or read raw log text.", "TESTED")
    verify_tools(api, args)
    return True


def read_trigger(api, name):
    items = provision.trigger_inventory(api.arm, api.agent_id, api.agent)
    matches = [item for item in items if item["name"].casefold() == name.casefold()]
    properties = api.request("HttpTrigger", name)
    if not items and properties is None:
        return None, None
    if len(matches) != 1 or matches[0]["name"] != name or not properties:
        raise Pending("No unique matching HTTP trigger in both inventories. Check SRE_TRIGGER_NAME; do not create a duplicate.")
    item = matches[0]
    url = provision.checked_trigger_url(api.origin, item)
    if (properties.get("triggerUrl") != url or properties.get("id", item["id"]) != item["id"]
            or properties.get("name", name) != name or not isinstance(item.get("agentPrompt"), str)
            or properties.get("agentPrompt") != item["agentPrompt"]
            or any(t.get("triggerEnabled") is not True or str(t.get("agentMode")).lower() != "review"
                   or t.get("agent") not in (None, "") or t.get("threadId") not in (None, "") for t in (item, properties))):
        raise Pending("In Automation > HTTP triggers confirm Review, default agent, new thread per run, matching "
                      "metadata and On. Only the portal can enable the trigger. Recheck after saving.")
    return properties, url


def check_trigger(api, args, can_edit, tested):
    name = provision.trigger_name()
    before, url = read_trigger(api, name)
    prompt = setup.trigger_prompt()
    if not before or before["agentPrompt"].replace("\r\n", "\n").strip() != prompt:
        action = "Update only the RTI prompt on" if before else "Create the first Review-mode trigger"
        require_confirmation(can_edit and tested, f"{action} {name}. Review --stage trigger-prompt, execution history and other callers first. "
                             "Keep investigations disabled. This will not run the trigger.", "UPDATE" if before else "CREATE")
        if read_trigger(api, name) != (before, url):
            raise azure.Error("Trigger inventory changed during review. No trigger update attempted.")
        excluded = READ_ONLY | {"name", "id", "createdBy", "triggerUrl", "triggerEnabled", "threadId"}
        properties = {k: v for k, v in (before or {}).items() if k not in excluded}
        properties.update(agentPrompt=prompt, agentMode="review", agent="")
        api.save("HttpTrigger", name, before, properties)
        current, saved_url = read_trigger(api, name)
        if (not current or current["agentPrompt"].replace("\r\n", "\n").strip() != prompt
                or any(current.get(k) != v for k, v in properties.items() if k not in ("agent", "agentMode", "agentPrompt"))
                or (url and saved_url != url)):
            raise azure.Error("Cannot confirm the saved trigger and prompt. Check Automation > HTTP triggers.")
        url = saved_url
    if not tested:
        raise Pending("Trigger metadata alone is insufficient. Verify the connector and six tools first.")
    require_confirmation(args.interactive, f"Reopen {name} on {api.origin} in Automation. Verify On, Review, default agent, "
                         "new thread for each run and the RTI prompt.", "REVIEW")
    return url


def thread_role(arm, scope, principal):
    granted = set()
    for item in azure.bootstrap.role_assignments(arm.cli, principal, scope, "--include-inherited"):
        if (item["scope"].lower() != scope.lower() or item.get("condition")
                or item.get("principalType") != "ServicePrincipal"):
            raise Pending("Review inherited, conditional or unexpected caller assignments. No automatic grant.")
        role = arm.get(item["roleDefinitionId"], provision.API_ROLE)
        if str(role.get("id")).lower() != item["roleDefinitionId"].lower():
            raise Pending("Caller role definition ID mismatch.")
        props = role.get("properties") or {}
        permissions = props.get("permissions")
        if not isinstance(permissions, list) or len(permissions) != 1 or not isinstance(permissions[0], dict):
            raise Pending("Unrecognized caller permissions. Check the agent's IAM page.")
        rights = permissions[0]
        data = rights.get("dataActions")
        if (not isinstance(data, list) or not all(isinstance(a, str) for a in data)
                or rights.get("notDataActions") or rights.get("notActions") or rights.get("condition")):
            raise Pending("Caller permissions are conditional, have exclusions or are incomplete.")
        allowed = {a.lower() for a in data}
        builtin = props.get("type") == "BuiltInRole" and props.get("roleName") in ("SRE Agent Reader", "SRE Agent Standard User")
        if not builtin and (props.get("type") != "CustomRole" or rights.get("actions")
                            or allowed - {a.lower() for a in THREADS}):
            raise Pending("Unexpected caller privileges. Do not use a deployment or administrator identity.")
        granted.update(a for a in THREADS if a.lower() in allowed)
    return granted


def ensure_caller(arm, scope, client_id, principal, can_edit):
    if thread_role(arm, scope, principal) == THREADS:
        return True
    group = scope.rsplit(provision.AGENT_PATH, 1)[0]
    name = "RTI AIOps SRE threads " + hashlib.sha256(group.lower().encode()).hexdigest()[:12]
    require_confirmation(can_edit, f"Grant {client_id} (service principal {principal}) thread read/write only at {scope}. "
                         f"Create custom role '{name}' if absent (assignable in {group}, no group grant).", "GRANT")
    provider = arm.cli("provider", "operation", "show", "--namespace", "Microsoft.App")
    required = {a.lower() for a in THREADS}
    operations = [op for resource in provider.get("resourceTypes", []) for op in resource.get("operations", [])
                  if str(op.get("name")).lower() in required]
    if {op["name"].lower() for op in operations} != required or any(op.get("isDataAction") is not True for op in operations):
        raise Pending("Microsoft.App did not confirm both thread data actions. Ask a role administrator to review them.")
    definition = {"Name": name, "Description": "Read and write SRE Agent threads only.", "Actions": [], "NotActions": [],
                  "DataActions": sorted(THREADS), "NotDataActions": [], "AssignableScopes": [group]}

    def lookup():
        roles = arm.cli("role", "definition", "list", "--name", name, "--scope", group)
        if not isinstance(roles, list) or len(roles) > 1:
            raise azure.Error("Cannot uniquely identify the caller role definition.")
        return roles[0] if roles else None

    role = lookup()
    if role is None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "role.json"
            path.write_text(json.dumps(definition), encoding="utf-8")
            arm.cli("role", "definition", "create", "--role-definition", str(path))
        role = lookup()
    if (not role or role.get("roleType") != "CustomRole" or role.get("roleName") != name
            or [s.lower() for s in role.get("assignableScopes", [])] != [group.lower()]
            or not provision.GUID.fullmatch(str(role.get("name"))) or len(role.get("permissions", [])) != 1):
        raise azure.Error("Cannot confirm the exact custom thread role and assignable scope. No grant attempted.")
    rights = role["permissions"][0]
    if (not isinstance(rights, dict) or any(rights.get(k) for k in ("actions", "notActions", "notDataActions", "condition"))
            or not isinstance(rights.get("dataActions"), list)
            or {str(a).lower() for a in rights["dataActions"]} != required):
        raise azure.Error("The caller role has unexpected privileges. No grant attempted.")
    azure.grant_and_verify(arm.cli, principal, "ServicePrincipal", scope, role["name"], name)
    if thread_role(arm, scope, principal) != THREADS:
        raise azure.Error("Caller thread read/write not confirmed after assignment.")
    return True


def runtime_matches(code, started, target):
    if not re.fullmatch(r"[0-9]{10}-[a-f0-9]{16}", code):
        return False
    timestamp = int(code.split("-")[0])
    now = int(time.time())
    if not max(started - 5, now - 300) <= timestamp <= now + 5:
        return False
    payload = json.dumps(["sre-setup-v1", timestamp, *target], separators=(",", ":"))
    return code == f"{timestamp}-{hashlib.sha256(payload.encode()).hexdigest()[:16]}"


def verify(args, target, uri):
    tenant = setup.guid(args.tenant_id, "tenant ID")
    workspace = setup.guid(target["workspaceId"], "workspace ID")
    arm = azure.ArmReader(subscription=setup.guid(args.subscription_id, "subscription ID"))
    profile = azure.bootstrap.azure_json("account", "show")
    if (profile.get("environmentName") != "AzureCloud" or str(profile.get("id")).lower() != arm.subscription
            or str(profile.get("tenantId")).lower() != tenant):
        raise azure.Error("Check the active Azure CLI subscription, tenant and cloud before integration.")
    if not provision.AGENT_NAME.fullmatch(args.sre_agent):
        raise azure.Error("Invalid SRE Agent name.")
    group = arm.group(args.resource_group)
    scope = group + provision.AGENT_PATH + args.sre_agent

    def read_agent():
        agent = arm.get(scope, provision.API_AGENT)
        action = (agent.get("properties") or {}).get("actionConfiguration") or {}
        identity_id = action.get("identity")
        prefix = group + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/"
        if (not isinstance(identity_id, str) or not identity_id.lower().startswith(prefix.lower())
                or not provision.IDENTITY_NAME.fullmatch(identity_id[len(prefix):])):
            raise azure.Error("Cannot verify the agent's managed identity in the selected group.")
        identity = arm.cli("identity", "show", "--resource-group", args.resource_group, "--name", identity_id[len(prefix):])
        reader = provision.verify_agent(agent, scope, identity, identity_id, arm.cli)
        if reader != args.agent_identity_client_id.lower():
            raise azure.Error("The agent identity does not match the Eventhouse reader grant.")
        return agent, identity_id

    agent, identity_id = read_agent()
    print(f"PASS  {scope}: Running, Review/Low, verified managed identity and direct group roles.")
    item = rayfin.active_item(workspace, tenant, args.app)
    if args.item_id and args.item_id != item:
        raise azure.Error("The active Rayfin item ID differs from the selected deployment.")

    def check_target():
        if rayfin.active_item(workspace, tenant, args.app) != item:
            raise azure.Error("The active Rayfin deployment changed during verification.")

    caller = None
    deployment_id = os.environ.get("AZURE_DEPLOYMENT_APP_ID", "").lower()
    if args.apply:
        if profile.get("user", {}).get("type") != "user":
            raise Pending("Use an Azure CLI user login to approve SRE Agent integration changes.")
        if azure.required_env("AZURE_SUBSCRIPTION_ID").lower() != arm.subscription:
            raise azure.Error("Guided writes require a signed-in user in the selected AZURE_SUBSCRIPTION_ID.")
        if not provision.GUID.fullmatch(deployment_id):
            raise azure.Error("Set AZURE_DEPLOYMENT_APP_ID to exclude the deployment principal from caller setup.")
        caller = settings.seed_missing(tenant, check_target, True, integration=args)
    names = rayfin.secret_names()
    check_target()
    missing = set(settings.required) - names
    print(f"Rayfin {args.app} ({item}): missing required names: " + (", ".join(sorted(missing)) or "none; values not checked"))
    if args.apply and settings.REVIEW in names:
        print("An existing Review record protects live definitions. Disable investigations before changing the agent.")
    can_edit = args.apply and settings.REVIEW not in names

    def before_write():
        check_target()
        if settings.REVIEW in rayfin.secret_names():
            raise azure.Error("The Review record appeared during setup. Refusing to change live agent definitions.")

    api = Extensions(arm, scope, agent, before_write if can_edit else None)

    def check(label, action):
        try:
            result = action()
        except Pending as exc:
            print(f"PENDING  {label}: {exc}")
            return None
        print("PASS  " + label)
        return result

    connected = check("Eventhouse connector", lambda: check_connector(arm, scope, identity_id, uri, args))
    tested = check("Instructions and six tested Kusto tools", lambda: check_tools(api, args, can_edit, connected))
    url = check("Review trigger and prompt", lambda: check_trigger(api, args, can_edit, tested))
    pinned = caller or os.environ.get(settings.CALLER, "").lower()
    caller = pinned or settings.find_caller(args.sre_agent)
    if not caller:
        print("PENDING  Dedicated caller not found. Select SRE_CALLER_CLIENT_ID or register it with interactive setup.")
        return False
    if not provision.GUID.fullmatch(deployment_id):
        raise Pending("Set AZURE_DEPLOYMENT_APP_ID to verify separation from the caller.")
    reserved = {args.agent_identity_client_id.lower(), args.ledger_client_id.lower(), deployment_id}
    _, principal = settings.verified_caller(caller, reserved)
    check_target()
    can_grant = args.apply and url and pinned and not missing.intersection({settings.CALLER, settings.PASSWORD})
    approved = check("Agent-scoped caller thread role assignments",
                     lambda: ensure_caller(arm, scope, caller, principal, can_grant))
    if not approved and not pinned:
        print("Set SRE_CALLER_CLIENT_ID to the dedicated registration before granting a role. A name match is not enough.")
    if not (connected and tested and url and approved):
        print("PENDING  Runtime verification requires all preceding checks.")
        return False

    def verify_trigger():
        current, current_url = read_trigger(api, provision.trigger_name())
        if not current or current_url != url or current["agentPrompt"].replace("\r\n", "\n").strip() != setup.trigger_prompt():
            raise azure.Error("Trigger changed during verification. Check again.")

    if can_edit and settings.REVIEW in missing and not missing - {settings.TRIGGER, settings.REVIEW}:
        verify_trigger()
        values = {settings.REVIEW: settings.review_value(url)}
        if settings.TRIGGER in missing:
            values[settings.TRIGGER] = url
        if provision.trigger_name() != "aiops-http-trigger" and "SRE_TRIGGER_NAME" not in names:
            values["SRE_TRIGGER_NAME"] = provision.trigger_name()
        settings.validate({**values, settings.TRIGGER: url})
        names = settings.save_missing(check_target, names, values, True)
        missing = set(settings.required) - names
    if missing:
        print("PENDING  Use Settings > Agent setup to repair: " + ", ".join(sorted(missing)))
        return False
    check_target()
    started = int(time.time())
    print("In this signed-in RTI AIOps item, open Settings > Agent setup > Check again. "
          "Use only the new installer check code; never enter a password, token or URL.")
    code = settings.masked("Installer check", optional=True)
    expected = [tenant, workspace, item, caller, args.ledger_client_id.lower(), url,
                uri.rstrip("/").lower().removesuffix(":443"), args.database]
    if not code or not runtime_matches(code, started, expected):
        print("PENDING  No fresh matching runtime check. Check operator access, both caller tokens, ledger and selected targets.")
        return False
    check_target()
    current_agent, current_identity = read_agent()
    if current_identity.lower() != identity_id.lower() or provision.agent_origin(scope, current_agent) != api.origin:
        raise Pending("The agent identity or endpoint changed during setup. Verify the selected agent again.")
    check_connector_metadata(arm, scope, identity_id, uri, args)
    verify_tools(api, args)
    verify_trigger()
    if thread_role(arm, scope, principal) != THREADS:
        raise Pending("Caller role assignments changed during verification. Check the agent IAM page.")
    if set(settings.required) - rayfin.secret_names():
        raise azure.Error("Required settings changed during verification. Check again.")
    check_target()
    print("PASS  Operator-confirmed runtime settings, caller tokens and ledger for the selected RTI AIOps item.")
    return True
