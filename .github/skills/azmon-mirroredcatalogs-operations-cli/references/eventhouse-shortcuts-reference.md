# Eventhouse & OneLake shortcuts reference

How the mirrored Azure Monitor tables become **queryable** in an Eventhouse / KQL
database, and the queryability requirement that must be verified before any
correlation logic.

> **Generic Eventhouse/KQL mechanics live in common.** For cluster/query-URI
> discovery, the `az rest` query pattern, `getschema`, and `.show` commands, see
> [EVENTHOUSE-CONSUMPTION-CORE.md § Connection Fundamentals](../../../common/EVENTHOUSE-CONSUMPTION-CORE.md#connection-fundamentals).
> This reference covers only the AzMon-specific shortcut and queryability rules.

## Eventhouse / KQL database

- **Eventhouse / KQL database selection is a user decision.** Always present the
  discovered options and require explicit confirmation. Never auto-select, even
  when discovery has a recommended default.
- The Eventhouse query URI (`queryServiceUri`) is where `getschema`, sampling,
  and validation queries run during schema verification - see the common
  reference above for how to discover and query it.

## Eventhouse targeting options

The user chooses which Eventhouse hosts the LA-table shortcuts. Both options are
writable and create shortcuts; always show the target explicitly and confirm
before creating:

- **A specific existing Eventhouse** (e.g. holding business data) - create
  LA-table shortcuts there to colocate telemetry with business data.
- **A new Eventhouse** - create it + shortcuts; starts empty.

## OneLake shortcuts - the queryability requirement (CRITICAL)

In a **KQL database**, a OneLake shortcut is queried as an **external table** via
the `external_table('<name>')` function - it appears under `.show external tables`
(never `.show tables`), and `<Name> | take 1` will NOT work. The **Core Items
Shortcuts API** (`POST .../items/{itemId}/shortcuts`) creates only the OneLake
**storage link**; it does **not** register a queryable external table in the KQL
engine, so on its own the shortcut is not queryable (`external_table('<name>')`
returns `BadRequest`). Making a mirrored table queryable therefore requires
registering it as an **external Delta table** in the target KQL database (see
below). Notes:

- **Exact source table name** - keep the mirrored table's exact name so
  `external_table('<name>')` and downstream KQL match.
- **Mirrored AzMon tables live under a `dbo` schema folder** - in the mirrored
  catalog item's OneLake they are at `Tables/dbo/<TableName>`, not
  `Tables/<TableName>`. The external-table Delta URI must include the `dbo`
  segment. Confirm by listing `Tables/` first (typically a single `dbo` folder).

## KQL table shortcut prerequisites

The [Mirror Azure Monitor tutorial](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial#add-the-mirrored-data-to-an-existing-eventhouse)
documents accelerated OneLake shortcuts in an existing KQL database. The
[KQL shortcut creation API](https://learn.microsoft.com/en-us/rest/api/fabric/kqldatabase/table-shortcuts/create-shortcut#onelake)
lists Lakehouse, KQLDatabase and Warehouse as OneLake source items, not
MirroredCatalog. Do not assume acceptance. The repository's
[catalog sync](../../../../docs/deployment.md#use-the-existing-eventhouse)
previews missing shortcuts and requests creation on apply. If Fabric rejects
the source or cannot verify a shortcut, **stop** and report the failure.
A direct external Delta table with `;impersonate` is
**not equivalent**: Kusto rejects query acceleration with impersonation
except on shortcuts.

1. [List KQL table shortcuts](https://learn.microsoft.com/en-us/rest/api/fabric/kqldatabase/table-shortcuts/list-shortcuts)
   in the confirmed database. Check the exact name, OneLake workspace, catalog
   item ID and relative path, including the schema segment. After confirmation,
   for each free name use `POST /v1/workspaces/{workspaceId}/kqlDatabases/{databaseItemId}/shortcuts`
   with `name`, `enableQueryAcceleration: true` and `target.oneLake` containing
   the source `workspaceId`, catalog `itemId` and verified item-relative `path`.
   Wait for `201` or a successful `202` operation. [Read the shortcut back by name](https://learn.microsoft.com/en-us/rest/api/fabric/kqldatabase/table-shortcuts/get-shortcut)
   and verify the target and acceleration before continuing.
2. Match the Delta table in `.show external tables`. Compare the shortcut's
   `enableQueryAcceleration` with the policy in `.show external tables details`.
   Stop on missing tables, conflicting sources or inconsistent policy state.
3. Check the table's inferred schema against the Delta types:

   | Delta type | Eventhouse type |
   |---|---|
   | `string`, `binary` | `string` |
   | `long` | `long` |
   | `integer`, `short` | `int` |
   | `byte`, `float`, `double` | `real` |
   | `decimal` | `decimal` |
   | `boolean` | `bool` |
   | `date`, `timestamp`, `timestamp_ntz` | `datetime` |
   | `struct`, `array`, `map` | `dynamic` |

4. **Verify queryability** as each intended reader, including any agent.
   Access as the setup caller alone does not prove all consumers have access.

**KQL-DB shortcut limitations**:
one shortcut at a time, one subfolder/table per shortcut, shortcuts can't be
renamed, and you can't shortcut a table with `*` in a column name.

## External delta table registration planning and creation (stage rules)

- **Registration planning happens before schema verification or join logic.** Present
  the plan and STOP for confirmation.
- **External delta table registration requires explicit confirmation.**
- **Handle "already exists" idempotently.** If external-table registration or a
  OneLake link already exists, do **not** treat it as a failure and do **not**
  overwrite. Verify the existing external table points to the intended OneLake
  source, is accelerated and is queryable (`.show external tables` +
  `external_table('<Table>') | take 1`). Stop on conflicts. Never automatically
  drop or replace existing tables or links.
- After registration, **verify queryability** with a lightweight query before
  building any correlation logic. Stage 11 validates **queryability, NOT table
  size**, so use a single-row probe rather than a full scan:

  ```kusto
  external_table('<Table>')
  | take 1
  ```

  (`| limit 1` is equivalent.) Avoid `count` here - on large external Delta tables
  a `count` forces an unnecessary full scan, causing long execution times and
  validation delays.

- If a table is not queryable → **STOP** and return to external delta table
  registration planning / creation. Do not build correlation logic on screenshots
  or assumed schema.
- A brand-new AzMon item won't surface tables until its mirror has materialized
  them (allow about 15 minutes for a first-time mirror); wait/refresh before
  expecting queryable tables.

## External delta table query acceleration policy (MUST always be `true`)

Query acceleration is a [policy on external delta tables](https://learn.microsoft.com/en-us/kusto/management/query-acceleration-policy?view=microsoft-fabric)
and MUST **always be enabled** (`Acceleration Enabled = true`). Only issue
`.alter external table <name> policy query_acceleration` on a **verified KQL
shortcut** after confirmation. For an unaccelerated plain table left by a
failed run, setup warns and skips that name only if the exact Delta source
matches. It continues with other tables but does not count the skipped table
as verified. The occupied name requires administrator review, not another
policy attempt.

When registering ANY external delta table:

1. Determine whether acceleration is **supported**.
2. Determine the **current** acceleration status.
3. **Always enable the query acceleration policy (`true`)** - this is required for
   every external delta table, not conditional.
4. **Report** the acceleration status (expected: enabled).

During external Delta table registration planning (Stage 10), show for each table:
Table Name, Source, Target, Acceleration Supported (Yes/No), Acceleration Enabled
(always Yes). Every external delta table is registered with acceleration = true.

In the rare case the environment does **not** support acceleration for a given
external delta table, the Skill MUST surface that explicitly and explain the
potential impact on queryability validation, schema verification, telemetry
sampling, correlation analysis, and Operations Agent preparation - it MUST NOT
silently register an external delta table without applying the acceleration policy.

## Verify external table registration

After adding tables, confirm registration and queryability:

```kusto
.show external tables
```

```kusto
external_table('<Table>')
| take 1
```

Stage 11 validates queryability, NOT table size. Prefer the single-row probe
`external_table('<Table>') | take 1` (or `| limit 1`). Avoid `count`, which
forces a full scan of large external Delta tables and slows validation.

If a table is missing from `.show external tables`, stop and check the
[KQL table shortcut prerequisites](#kql-table-shortcut-prerequisites).
