"""Azure deployment metadata and scoped role grants using the selected CLI login."""

from fnmatch import fnmatchcase
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bootstrap = load_script("bootstrap-fabric")
Error = bootstrap.FabricError
ARM = "https://management.azure.com"
ASSIGN = "Microsoft.Authorization/roleAssignments/write"


def required_env(name):
    value = os.environ.get(name, "")
    if not value.strip():
        raise Error(f"Set {name} before deployment.")
    return value


def account(profile=None):
    subscription = required_env("AZURE_SUBSCRIPTION_ID").lower()
    tenant = required_env("AZURE_TENANT_ID").lower()
    options = [] if profile else ["--subscription", subscription]
    selected = bootstrap.azure_json("account", "show", *options, profile=profile)
    if (not isinstance(selected, dict) or selected.get("environmentName") != "AzureCloud"
            or selected.get("tenantId", "").lower() != tenant
            or (not profile and selected.get("id", "").lower() != subscription)):
        raise Error("Azure CLI cloud, tenant or subscription mismatch. Check the selected login.")
    if not profile:
        # Entra commands use the active tenant, not the subscription selected for ARM.
        active = bootstrap.azure_json("account", "show")
        if not isinstance(active, dict) or active.get("tenantId", "").lower() != selected["tenantId"].lower():
            raise Error('Azure CLI active tenant mismatch. Run az account set --subscription "$AZURE_SUBSCRIPTION_ID" '
                        'in the deployment profile and retry.')
    return selected["user"]


def reader_identity():
    profile = required_env("KEY_VAULT_READER_PROFILE")
    user = account(profile)
    if not user or user.get("type") != "user":
        raise Error("KEY_VAULT_READER_PROFILE must be signed in as a user in the selected tenant.")
    value = bootstrap.azure_json("ad", "signed-in-user", "show", "--query", "id", profile=profile)
    return user, str(uuid.UUID(str(value)))


def fabric_client(profile=None, *, azmon=False):
    def token(resource):
        return bootstrap.azure_cli_token(resource, profile=profile,
                                         subscription=None if profile else os.environ["AZURE_SUBSCRIPTION_ID"])

    return bootstrap.FabricClient(
        token_provider=lambda: token("https://api.fabric.microsoft.com"),
        kusto_token_provider=lambda: token("https://kusto.kusto.windows.net"),
        request_headers={"x-ms-fabric-skill": "azmon-mirroredcatalogs-operations-cli" if azmon or profile else "eventhouse-cli"},
    )


def resource_name(name):
    if not re.fullmatch(r"[\w.()-]{1,90}", name) or name.endswith("."):
        raise Error(f"Invalid Azure resource or group name: {name!r}.")
    return name


def grant_and_verify(cli, principal, kind, scope, role, label, *, managed_by_bicep=False):
    if not managed_by_bicep:
        print(f"Granting {label} on {scope} to {kind} {principal}.", flush=True)
        try:
            cli("role", "assignment", "create", "--assignee-object-id", principal,
                "--assignee-principal-type", kind, "--role", role, "--scope", scope)
        except Error as exc:
            raise Error(f"Cannot grant {label}. The setup login needs {ASSIGN} at {scope}. {exc}") from exc
    for delay in (0, 2, 4, 8):
        if delay:
            time.sleep(delay)
        if bootstrap.has_assignment(cli, principal, scope, role):
            print(f"Verified {label} on {scope} for {principal}.")
            return
    raise Error(f"{label} on {scope} for {principal} not confirmed. Check RBAC propagation and retry.")


class ArmReader:
    def __init__(self, profile=None, *, subscription=None):
        if subscription is None:
            subscription = os.environ["AZURE_SUBSCRIPTION_ID"]
        self.subscription = str(uuid.UUID(subscription))
        self.root = "/subscriptions/" + self.subscription
        self.profile = profile
        self.opener = urllib.request.build_opener(bootstrap.NoRedirect)
        self._token = None

    def group(self, name):
        return self.root + "/resourceGroups/" + resource_name(name)

    def cli(self, *args):
        if args[0] == "ad":
            return bootstrap.azure_json(*args, profile=self.profile)
        return bootstrap.azure_json(*args, "--subscription", self.subscription, profile=self.profile)

    def deployment_principal(self):
        return bootstrap.deployment_principal(self.cli, str(uuid.UUID(os.environ["AZURE_DEPLOYMENT_APP_ID"])),
                                              str(uuid.UUID(os.environ["FABRIC_ADMIN_PRINCIPAL_ID"])))

    def action_statuses(self, scope, actions, *, data_plane=False):
        def matches(action, patterns):
            return any(fnmatchcase(action.lower(), pattern.lower()) for pattern in patterns)

        statuses = dict.fromkeys(actions, "not granted")
        for entry in self.list(scope + "/providers/Microsoft.Authorization/permissions", "2022-04-01"):
            grants = entry.get("dataActions", []) if data_plane else entry.get("actions")
            exclusions = entry.get("notDataActions" if data_plane else "notActions", [])
            if (not isinstance(grants, list) or not isinstance(exclusions, list)
                    or not all(isinstance(a, str) and a for a in grants + exclusions)):
                raise Error(f"Invalid Azure permissions response for {scope}.")
            # Exclusions apply only to this grant. An unconditional grant wins across roles.
            for action, status in statuses.items():
                if status != "granted" and matches(action, grants) and not matches(action, exclusions):
                    statuses[action] = "conditional" if entry.get("condition") else "granted"
        return statuses

    def _read(self, url, path, optional=False):
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != "management.azure.com"
                or urllib.parse.unquote(parsed.path).lower() != path.lower()
                or not path.lower().startswith(self.root + "/") or parsed.fragment):
            raise Error("Refusing an unexpected ARM metadata or pagination URL.")
        if not self._token:
            self._token = bootstrap.azure_cli_token(ARM + "/", subscription=self.subscription, profile=self.profile)
        request = urllib.request.Request(url, headers={"Authorization": "Bearer " + self._token})
        try:
            with self.opener.open(request, timeout=60) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            exc.close()
            if optional and exc.code == 404:
                return None
            raise Error(f"Cannot read {path} (ARM HTTP {exc.code}). Check access and provider registration.") from exc
        except (OSError, http.client.HTTPException) as exc:
            detail, _ = bootstrap.network_error_details(exc, parsed.netloc)
            raise Error(f"Cannot read ARM metadata for {path}. {detail}") from exc
        except ValueError as exc:
            raise Error(f"Invalid ARM JSON response for {path}. Check for an unexpected proxy response.") from exc
        if not isinstance(result, dict):
            raise Error(f"Invalid ARM response for {path}.")
        return result

    def get(self, path, version, *, optional=False):
        url = ARM + urllib.parse.quote(path) + "?api-version=" + version
        return self._read(url, path, optional)

    def list(self, path, version):
        url = ARM + urllib.parse.quote(path) + "?api-version=" + version
        seen = set()
        items = []
        while url:
            if not isinstance(url, str) or url in seen:
                raise Error(f"Invalid ARM pagination for {path}.")
            seen.add(url)
            page = self._read(url, path)
            if not isinstance(page.get("value"), list) or not all(isinstance(i, dict) for i in page["value"]):
                raise Error(f"Incomplete ARM list for {path}.")
            items.extend(page["value"])
            url = page.get("nextLink")
        return items
