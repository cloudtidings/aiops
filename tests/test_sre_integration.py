"""Exercise the guided SRE hand-off with in-memory ARM, SRE and Rayfin responses."""

from contextlib import redirect_stdout
from email.message import Message
import importlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    integration = importlib.import_module("sre_integration")

azure, setup, settings = integration.azure, integration.setup, integration.settings
TENANT, CALLER, LEDGER, WORKSPACE, SUB, READER, ITEM, PRINCIPAL, DEPLOYER = (
    f"{n * 8}-{n * 4}-4{n * 3}-8{n * 3}-{n * 12}" for n in "123456789")
GROUP = f"/subscriptions/{SUB}/resourceGroups/rg-aiops"
AGENT = GROUP + "/providers/Microsoft.App/agents/sre-aiops"
IDENTITY = GROUP + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/reader"
ROLE = f"/subscriptions/{SUB}/providers/Microsoft.Authorization/roleDefinitions/00000000-0000-4000-8000-000000000001"
URI = "https://fixture-eventhouse.z0.kusto.fabric.microsoft.com"
ORIGIN = "https://sre-fixture--abc123.eastus2.azuresre.ai"
TRIGGER = "aiops-http-trigger"
URL = ORIGIN + "/api/v1/httptriggers/trigger/trigger-fixture"
# Interoperability vector from the signed-in status fixture in sre.test.mjs.
NOW, CHECK = 1779278400, "1779278400-ec275dc259655897"


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.args = setup.build_parser().parse_args([
            "--stage", "integrate", "--subscription-id", SUB, "--tenant-id", TENANT,
            "--ledger-client-id", LEDGER, "--agent-identity-client-id", READER,
            "--connector-name", "aiops-eventhouse", "--workspace-id", WORKSPACE, "--item-id", ITEM,
        ])
        self.args.operators = ""
        self.arm = azure.ArmReader(subscription=SUB)
        self.agent = {"id": AGENT, "properties": {"agentEndpoint": ORIGIN, "actionConfiguration": {"identity": IDENTITY}}}
        self.connector = AGENT + "/connectors/aiops-eventhouse"
        self.rights = {"actions": [], "dataActions": sorted(integration.THREADS)}
        self.assignment = {"principalId": PRINCIPAL, "principalType": "ServicePrincipal", "roleDefinitionId": ROLE, "scope": AGENT}
        self.resources = {
            AGENT: self.agent,
            self.connector: {"id": self.connector, "properties": {"provisioningState": "Succeeded",
                             "dataConnectorType": "Kusto", "endpoint": URI, "identity": IDENTITY}},
            ROLE: {"id": ROLE, "properties": {"type": "CustomRole", "permissions": [self.rights]}},
        }
        self.arm.get = Mock(side_effect=lambda path, _version, **_kw: self.resources[path])
        self.arm.cli = Mock(side_effect=self.cli)
        self.arm.opener.open = self.open_sre
        self.global_settings = {"customInstructions": setup.prompt_body("sre-agent-instructions.md"),
                                "toolPermissions": {"allow": [], "ask": [], "deny": ["unrelated"]},
                                "toolStatuses": [], "skillStatuses": [], "otherSetting": "keep"}
        self.trigger = {"name": TRIGGER, "id": "trigger-fixture", "agentPrompt": setup.trigger_prompt(),
                        "triggerUrl": URL, "agentMode": "review", "triggerEnabled": True, "description": "keep"}
        self.tools = setup.kusto_tools(setup.agent_config(), self.args.connector_name, self.args.database)
        self.items = {("tools", t["name"]): t for t in self.tools}
        self.items["globalSettings", "default"] = {"type": "GlobalSettings", "name": "default",
                                                   "properties": self.global_settings}
        self.items["httpTriggers", TRIGGER] = {"type": "HttpTrigger", "name": TRIGGER, "properties": self.trigger}
        self.puts = []
        self.names = set(settings.required)
        self.saved = {}
        self.output = io.StringIO()

    def cli(self, *cmd):
        if cmd[:2] == ("identity", "show"):
            return {"id": IDENTITY, "clientId": READER}
        if cmd[:3] == ("role", "assignment", "list"):
            self.assertEqual(cmd[cmd.index("--assignee-object-id") + 1], PRINCIPAL)
            self.assertEqual(cmd[cmd.index("--scope") + 1], AGENT)
            return [self.assignment]
        self.fail(f"Unexpected Azure operation: {cmd[:3]}")

    def open_sre(self, request, timeout):
        self.assertGreater(timeout, 0)
        self.assertTrue(request.full_url.startswith(ORIGIN + "/api/"))
        self.assertNotIn("/trigger/", request.full_url)
        headers = Message()
        headers["Content-Type"] = "application/json"
        status = 200
        if request.full_url == ORIGIN + "/api/v1/httptriggers":
            self.assertEqual(request.get_method(), "GET")
            data = [item["properties"] for (route, _), item in self.items.items() if route == "httpTriggers"]
        else:
            self.assertTrue(request.full_url.startswith(ORIGIN + "/api/v2/extendedAgent/"))
            route, name = request.full_url.rsplit("/", 2)[1:]
            if request.get_method() == "PUT":
                payload = json.loads(request.data)
                self.puts.append(payload)
                self.assertEqual(payload["name"], name)
                stored = json.loads(request.data)
                if route == "httpTriggers":
                    stored["properties"].update(name=name, id="trigger-fixture", triggerEnabled=True, triggerUrl=URL)
                self.items[route, name] = stored
                data, status = {"triggerId": name} if route == "httpTriggers" else {}, 202
            else:
                self.assertEqual(request.get_method(), "GET")
                if (route, name) not in self.items:
                    error = {"error": f"HTTP trigger {name} not found"} if route == "httpTriggers" else {"status": 404}
                    raise HTTPError(request.full_url, 404, "missing", headers, io.BytesIO(json.dumps(error).encode()))
                data = self.items[route, name]
        response = io.BytesIO(json.dumps(data).encode())
        response.headers, response.status = headers, status
        return response

    def verify(self, *answers, apply=False, code=CHECK):
        self.args.apply, self.args.live, self.args.interactive = apply, not apply, apply or bool(answers)
        profile = {"tenantId": TENANT, "id": SUB, "environmentName": "AzureCloud", "user": {"type": "user"}}
        env = {"AZURE_DEPLOYMENT_APP_ID": DEPLOYER, "AZURE_TENANT_ID": TENANT, "AZURE_SUBSCRIPTION_ID": SUB,
               "SRE_TRIGGER_NAME": TRIGGER, settings.CALLER: CALLER}

        def save(name, value):
            self.assertNotIn(name, self.names)
            self.saved[name] = value
            self.names.add(name)

        with patch.dict(os.environ, env), redirect_stdout(self.output), patch("builtins.input", side_effect=answers), \
                patch.object(azure, "ArmReader", return_value=self.arm), \
                patch.object(azure.bootstrap, "azure_json", return_value=profile), \
                patch.object(azure.bootstrap, "azure_cli_token", return_value="fixture-token"), \
                patch.object(integration.provision, "verify_agent", return_value=READER), \
                patch.object(settings, "verified_caller", return_value=(SUB, PRINCIPAL)), \
                patch.object(settings.rayfin, "active_item", return_value=ITEM), \
                patch.object(settings.rayfin, "secret_names", side_effect=self.names.copy), \
                patch.object(settings.rayfin, "set_secret", side_effect=save), \
                patch.object(settings.rayfin, "password_request", return_value={"keyId": ITEM, "secretText": "fixture-only-secret"}), \
                patch.object(integration.time, "time", return_value=NOW), \
                patch.object(settings, "masked", return_value=code) as masked:
            result = integration.verify(self.args, {"workspaceId": WORKSPACE}, URI)
            if not answers:
                masked.assert_not_called()
            return result

    def test_missing_settings_tools_and_prompt_repair_are_approved_read_back_and_idempotent(self):
        self.names.difference_update(settings.AGENT_SETTINGS)
        self.args.operators = "operator@fixture.test"
        self.trigger["agentPrompt"] = "not the reviewed prompt"
        self.global_settings["customInstructions"] = ""
        for tool in self.tools:
            del self.items["tools", tool["name"]]
        self.assertTrue(self.verify("USE", "SAVE", "CONNECTED", "INSTALL", "TESTED", "UPDATE", "REVIEW", "SAVE", apply=True))
        instructions, *tools, trigger = self.puts
        self.assertEqual(instructions["properties"]["otherSetting"], "keep")
        self.assertEqual(instructions["properties"]["toolPermissions"], self.global_settings["toolPermissions"])
        self.assertEqual({t["name"] for t in tools}, setup.TOOL_NAMES)
        self.assertTrue(all(t["properties"]["mode"] == "Query" for t in tools))
        self.assertEqual(trigger["properties"]["description"], "keep")
        self.assertEqual(trigger["properties"]["agentPrompt"], setup.trigger_prompt())
        self.assertNotIn("triggerEnabled", trigger["properties"])
        self.assertEqual(list(self.saved), [settings.OPERATORS, settings.CALLER, settings.PASSWORD, settings.TRIGGER, settings.REVIEW])
        self.assertEqual(self.saved[settings.CALLER], CALLER)
        self.assertEqual(self.saved[settings.TRIGGER], URL)
        self.assertTrue(self.verify("CONNECTED", "TESTED", "REVIEW", apply=True))
        self.assertEqual(len(self.puts), 8)
        self.assertNotRegex(self.output.getvalue(), r"trigger-fixture|fixture-token|review-verified:|old prompt|fixture-only-secret|operator@")

    def test_first_trigger_requires_confirmed_absence_and_uses_review(self):
        self.names.difference_update({settings.TRIGGER, settings.REVIEW})
        del self.items["httpTriggers", TRIGGER]
        self.assertTrue(self.verify("CONNECTED", "TESTED", "CREATE", "REVIEW", "SAVE", apply=True))
        trigger, = self.puts
        self.assertEqual(trigger["properties"]["agentMode"], "review")
        self.assertNotIn("threadId", trigger["properties"])

    def test_declining_either_settings_save_leaves_integration_pending(self):
        for missing, answers in (({settings.CALLER, settings.PASSWORD}, ("USE", "")),
                                 ({settings.TRIGGER, settings.REVIEW}, ("CONNECTED", "TESTED", "REVIEW", ""))):
            self.names = set(settings.required) - missing
            with self.subTest(missing=missing), self.assertRaisesRegex(integration.Pending, "No Rayfin settings saved"):
                self.verify(*answers, apply=True)
            self.assertEqual((self.puts, self.saved), ([], {}))

    def test_read_only_checks_never_write_or_pass_without_fresh_operator_confirmation(self):
        self.assertFalse(self.verify())
        self.assertTrue(self.verify("CONNECTED", "TESTED", "REVIEW"))
        self.assertFalse(self.verify("CONNECTED", "TESTED", "REVIEW", code=""))
        target = [TENANT, WORKSPACE, ITEM, CALLER, LEDGER, URL, URI, self.args.database]
        for current, started in ((NOW + 301, NOW), (NOW + 6, NOW + 6), (NOW - 6, NOW - 6)):
            with self.subTest(current=current, started=started), patch.object(integration.time, "time", return_value=current):
                self.assertFalse(integration.runtime_matches(CHECK, started, target))
        self.args.database = "unrelated"
        for tool in self.tools:
            tool["properties"]["database"] = self.args.database
        self.assertFalse(self.verify("CONNECTED", "TESTED", "REVIEW"))
        self.assertIn("No fresh matching runtime check", self.output.getvalue())
        self.assertEqual((self.puts, self.saved), ([], {}))

    def test_missing_unreadable_or_wrong_connector_is_not_evidence_of_connectivity(self):
        original = self.resources[self.connector]
        for overrides in (None, {"dataConnectorType": "LogAnalytics"}, {"identity": IDENTITY + "x"},
                          {"endpoint": URI + "/elsewhere"}, {"provisioningState": "Creating"}):
            self.resources[self.connector] = None if overrides is None else dict(
                original, properties={**original["properties"], **overrides})
            with self.subTest(overrides=overrides):
                self.assertFalse(self.verify("CONNECTED"))
        self.arm.get.side_effect = azure.Error("ARM HTTP 403")
        with self.assertRaisesRegex(azure.Error, "403"):
            integration.check_connector_metadata(self.arm, AGENT, IDENTITY, URI, self.args)
        self.assertEqual((self.puts, self.saved), ([], {}))

    def test_connector_must_still_match_when_the_operator_returns_with_the_code(self):
        def get(path, _version, **_kw):
            resource = self.resources[path]
            if path == self.connector:
                self.resources[path] = None
            return resource

        self.arm.get.side_effect = get
        with self.assertRaisesRegex(integration.Pending, "Missing Eventhouse"):
            self.verify("CONNECTED", "TESTED", "REVIEW")

    def test_disconnected_or_unconfirmed_portal_check_blocks_dependent_writes(self):
        self.names.difference_update({settings.TRIGGER, settings.REVIEW})
        del self.items["tools", self.tools[0]["name"]]
        self.trigger["agentPrompt"] = "old prompt"
        self.assertFalse(self.verify("", apply=True))
        self.resources[self.connector] = None
        self.assertFalse(self.verify("CONNECTED", apply=True))
        self.assertEqual((self.puts, self.saved), ([], {}))

    def test_drift_or_denied_tool_cannot_enable_investigations(self):
        self.names.remove(settings.REVIEW)
        for invalid in ({"query": "different"}, {"clusterUri": URI}, {"parameters": []}):
            with self.subTest(invalid=invalid), patch.dict(self.tools[0]["properties"], invalid):
                self.assertFalse(self.verify("CONNECTED", apply=True))
        self.global_settings["toolPermissions"]["deny"].append(self.tools[0]["name"])
        self.assertFalse(self.verify("CONNECTED", "TESTED", apply=True))
        self.assertEqual((self.puts, self.saved), ([], {}))

    def test_accepted_but_missing_tool_is_not_retried_or_reported_as_installed(self):
        with patch.object(azure.bootstrap, "azure_cli_token", return_value="fixture-token"):
            api = integration.Extensions(self.arm, AGENT, self.agent, before_write=Mock())
        tool = self.tools[0]
        with patch.object(api, "request", side_effect=[None, 202, None, None, None, None]) as send, \
                patch.object(integration.time, "sleep"), self.assertRaisesRegex(azure.Error, "Cannot confirm saved"):
            api.save(tool["type"], tool["name"], None, tool["properties"])
        self.assertEqual([c.args[2] for c in send.call_args_list if len(c.args) == 3], [tool])

    def test_disabled_autonomous_or_pinned_thread_is_never_repaired_automatically(self):
        self.names.remove(settings.REVIEW)
        for invalid in ({"agentMode": "autonomous"}, {"triggerEnabled": False}, {"threadId": ITEM}, {"agent": "other"}):
            with self.subTest(invalid=invalid), patch.dict(self.trigger, invalid):
                self.assertFalse(self.verify("CONNECTED", "TESTED", apply=True))
        self.assertEqual((self.puts, self.saved), ([], {}))

    def test_unrecognized_missing_response_cannot_authorize_creation(self):
        headers = Message()
        headers["Content-Type"] = "application/json"
        with patch.object(azure.bootstrap, "azure_cli_token", return_value="fixture-token"):
            api = integration.Extensions(self.arm, AGENT, self.agent, before_write=Mock())
        for kind, name, problem in (
            ("HttpTrigger", TRIGGER, {"error": "unknown route"}),
            ("HttpTrigger", TRIGGER, {"status": 404}),
            ("HttpTrigger", TRIGGER, {"status": 404, "error": "HTTP trigger other not found"}),
            ("ExtendedAgentTool", "AiopsFreshness", {"status": 404, "error": "unknown route"}),
        ):
            with self.subTest(kind=kind, problem=problem):
                error = HTTPError(ORIGIN, 404, "missing", headers, io.BytesIO(json.dumps(problem).encode()))
                self.arm.opener.open = Mock(side_effect=[error, AssertionError("Unexpected write after an ambiguous 404")])
                with self.assertRaisesRegex(azure.Error, "HTTP 404"):
                    api.save(kind, name, None, {})
                self.assertEqual(self.arm.opener.open.call_count, 1)
                self.assertEqual(self.arm.opener.open.call_args.args[0].get_method(), "GET")

    def test_incomplete_trigger_inventory_cannot_authorize_creation(self):
        self.names.difference_update({settings.TRIGGER, settings.REVIEW})
        del self.items["httpTriggers", TRIGGER]

        def incomplete(request, timeout):
            response = self.open_sre(request, timeout)
            if request.full_url == ORIGIN + "/api/v1/httptriggers":
                response.status = 202
            return response

        self.arm.opener.open = incomplete
        with self.assertRaisesRegex(azure.Error, "trigger list"):
            self.verify("CONNECTED", "TESTED", "CREATE", "REVIEW", "SAVE", apply=True)
        self.assertEqual((self.puts, self.saved), ([], {}))

    def test_inherited_conditional_or_excessive_caller_access_blocks_grants(self):
        for obj, change in ((self.assignment, {"scope": GROUP}), (self.assignment, {"condition": "restricted"}),
                            (self.rights, {"dataActions": ["*"]}), (self.rights, {"actions": ["*"]}),
                            (self.rights, {"notDataActions": ["Microsoft.App/agents/threads/write"]})):
            with self.subTest(change=change), patch.dict(obj, change), patch("builtins.input") as confirm:
                with self.assertRaises(integration.Pending):
                    integration.ensure_caller(self.arm, AGENT, CALLER, PRINCIPAL, True)
                confirm.assert_not_called()

    def test_grant_creates_only_an_agent_scoped_thread_role_and_rechecks_it(self):
        definitions, grants = [], []

        def cli(*cmd):
            if cmd[:3] == ("role", "assignment", "list"):
                return grants
            if cmd[:3] == ("provider", "operation", "show"):
                return {"resourceTypes": [{"operations": [{"name": op.lower(), "isDataAction": True}
                                                           for op in integration.THREADS]}]}
            if cmd[:3] == ("role", "definition", "list"):
                return definitions
            if cmd[:3] == ("role", "definition", "create"):
                body = json.loads(Path(cmd[-1]).read_text(encoding="utf-8"))
                self.assertEqual(body["AssignableScopes"], [GROUP])
                self.assertEqual(body["Actions"], [])
                self.assertEqual(body["DataActions"], ["Microsoft.App/agents/threads/read", "Microsoft.App/agents/threads/write"])
                definitions.append({"name": ROLE.rsplit("/", 1)[1], "roleType": "CustomRole", "roleName": body["Name"],
                                    "assignableScopes": [GROUP], "permissions": [self.rights]})
                return definitions[0]
            if cmd[:3] == ("role", "assignment", "create"):
                self.assertEqual(cmd[cmd.index("--assignee-object-id") + 1], PRINCIPAL)
                self.assertEqual(cmd[cmd.index("--scope") + 1], AGENT)
                self.assertEqual(cmd[cmd.index("--role") + 1], ROLE.rsplit("/", 1)[1])
                grants.append(self.assignment)
                return self.assignment
            self.fail(f"Unexpected role operation: {cmd[:3]}")

        self.arm.cli.side_effect = cli
        with redirect_stdout(self.output), patch("builtins.input", side_effect=["GRANT"]):
            with self.assertRaises(integration.Pending):
                integration.ensure_caller(self.arm, AGENT, CALLER, PRINCIPAL, False)
            for _ in range(2):
                self.assertTrue(integration.ensure_caller(self.arm, AGENT, CALLER, PRINCIPAL, True))
        self.assertEqual((len(definitions), len(grants)), (1, 1))
