#!/usr/bin/env python3
"""Grant and verify collector ingestor access using the deployment administrator."""

import argparse
import importlib.util
import json
from pathlib import Path
import re
import urllib.error
import urllib.request

SPEC = importlib.util.spec_from_file_location(
    "bootstrap_fabric", Path(__file__).with_name("bootstrap-fabric.py")
)
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)


def grant(client, target, client_id, tenant_id, apply=False):
    database = target["databaseName"]
    if not isinstance(database, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", database):
        raise bootstrap.FabricError("Invalid target database name.")
    url = bootstrap.kusto_management_url(target["queryServiceUri"])
    principal = f"aadapp={bootstrap.uuid_argument(client_id)};{bootstrap.uuid_argument(tenant_id)}"
    command = f".add database ['{database}'] ingestors ('{principal}')"
    if not apply:
        print(f"Preview only: {command}")
        return
    client.execute_schema_commands(target["queryServiceUri"], database, [command])
    query = (f".show database ['{database}'] principals\n"
             f'| where Role == "Database Ingestor" or Role == "Database {database} Ingestor"\n'
             f'| where PrincipalFQN =~ "{principal}"\n'
             "| count")
    request = urllib.request.Request(
        url, data=json.dumps({"db": database, "csl": query}).encode(), method="POST",
        headers={"Authorization": "Bearer " + client.kusto_token_provider(),
                 "Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
    )
    try:
        with client.opener.open(request, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise bootstrap.FabricError(f"Cannot verify collector ingestor access (HTTP {exc.code}).") from exc
    except urllib.error.URLError as exc:
        raise bootstrap.FabricError("Cannot reach Fabric to verify the collector grant.") from exc
    tables = payload.get("Tables") if isinstance(payload, dict) else None
    table = tables[0] if isinstance(tables, list) and tables and isinstance(tables[0], dict) else {}
    columns, rows = table.get("Columns"), table.get("Rows")
    if (not isinstance(columns, list) or len(columns) != 1 or not isinstance(columns[0], dict)
            or columns[0].get("ColumnName") != "Count" or columns[0].get("ColumnType") != "long"
            or not isinstance(rows, list) or len(rows) != 1
            or not isinstance(rows[0], list) or len(rows[0]) != 1
            or type(rows[0][0]) is not int or rows[0][0] < 1):
        raise bootstrap.FabricError("Fabric did not confirm Database Ingestor access; runtime deployment must not proceed.")
    print("Collector Database Ingestor access verified.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True, help="Bootstrap output JSON.")
    parser.add_argument("--client-id", type=bootstrap.uuid_argument, required=True)
    parser.add_argument("--tenant-id", type=bootstrap.uuid_argument, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        target = json.loads(args.target.read_text(encoding="utf-8"))
        grant(bootstrap.FabricClient(), target, args.client_id, args.tenant_id, args.apply)
    except (bootstrap.FabricError, OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Collector grant stopped: {exc}\n")


if __name__ == "__main__":
    main()
