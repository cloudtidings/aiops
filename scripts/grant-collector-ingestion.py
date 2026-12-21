#!/usr/bin/env python3
"""Grant and verify collector ingestor access using the deployment administrator."""

import argparse
import importlib.util
import json
from pathlib import Path
import re

SPEC = importlib.util.spec_from_file_location(
    "bootstrap_fabric", Path(__file__).with_name("bootstrap-fabric.py")
)
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)


def grant(client, target, client_id, tenant_id, apply=False):
    database = target["databaseName"]
    if not isinstance(database, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", database):
        raise bootstrap.FabricError("Invalid target database name.")
    uri = target["queryServiceUri"]
    principal = f"aadapp={bootstrap.uuid_argument(client_id)};{bootstrap.uuid_argument(tenant_id)}"
    command = f".add database ['{database}'] ingestors ('{principal}')"
    if not apply:
        bootstrap.kusto_management_url(uri)
        print(f"Preview only: {command}")
        return
    query = (f".show database ['{database}'] principals\n"
             f"| extend Role = {bootstrap.database_role_expression('Ingestor')}\n"
             f'| where Role == "Database Ingestor" or Role == "Database {database} Ingestor"\n'
             f'| where PrincipalFQN =~ "{principal}"\n'
             "| count")

    def assigned():
        table = bootstrap.kusto_table(client, uri, database, query, mgmt=True)
        columns, rows = table["Columns"], table["Rows"]
        if (len(columns) != 1 or columns[0]["ColumnName"] != "Count" or columns[0].get("ColumnType") != "long"
                or len(rows) != 1 or type(rows[0][0]) is not int or rows[0][0] < 0):
            raise bootstrap.FabricError("Invalid Database Ingestor verification result.")
        return rows[0][0] > 0

    if not assigned():
        client.execute_schema_commands(uri, database, [command])
        if not assigned():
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
