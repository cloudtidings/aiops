# RTI On-Call and RTI AIOps on Rayfin

Use **RTI On-Call** to explore simulated paging and schedules with a fictional
roster. Use **RTI AIOps** for [live telemetry, a real-user roster and shared pages](#rti-aiops-real-user-roster)
with Entra sign-in. Both apps use telemetry from Fabric Eventhouse and can
author [live Activator alerts](#alert-rules-built-in-the-app) through Fabric
Functions. The simulated page workflow does not deliver notifications.

```mermaid
flowchart LR
  E[(Fabric Eventhouse<br/>OTELTraces, OTELLogs, OTELMetrics)]
  M[Azure Monitor mirror] -->|KQL table shortcuts| E
  E -->|read-only KQL, your az token| A[apps/telemetry<br/>loopback API 127.0.0.1:8787]
  E -->|read-only KQL, signed-in viewer| L[Shared browser client<br/>Entra SPA authentication + auto-refresh]
  E -->|npm run snapshot| S[telemetry.snapshot.json]
  A -->|dev: 30 s refresh| R[rti-oncall]
  L --> R
  L --> I[rti-aiops]
  S -.->|labeled fallback| R
  O[apps/oncall<br/>shared on-call engine] -.-> R
  O -.-> I
```

## Layout

| Path | Purpose |
| --- | --- |
| [`apps/telemetry/`](../apps/telemetry/) | Shared `@telemetry` client, bounded KQL, telemetry bundle builder, loopback API and snapshot exporter. |
| [`apps/oncall/`](../apps/oncall/) | Shared `@oncall` engine: schedules, routing, escalation, monitors, page actions, analytics and Fabric capabilities. |
| [`apps/rti-oncall/`](../apps/rti-oncall/) | Demo teams, schedules, page timelines and escalation flows over service health history. |
| [`apps/rti-aiops/`](../apps/rti-aiops/) | Standalone app with an Eventhouse roster, team and schedule setup, escalation policies and workload evidence. |

Each app has `rayfin/rayfin.yml` (static hosting from `packages/frontend`) and a
Vite, React, and TypeScript frontend. The `apps/` npm workspace builds RTI
On-Call and provides shared dependencies. Build RTI AIOps separately.

## Run RTI On-Call locally

Requirements: Node.js 24, Azure CLI signed in to an account that can
read the KQL database, and the AKS demo running so that data is flowing.

```bash
cd apps
npm ci --ignore-scripts
npm ci --ignore-scripts --prefix rti-oncall/packages/functions
npm test                      # telemetry, on-call engine and alerting tests
npm run api                   # read-only API on http://127.0.0.1:8787
# In another terminal, also from apps/:
npm run dev:rti-oncall        # http://localhost:5184
```

The Functions packages are not npm workspaces. For RTI AIOps, also run
`npm ci --ignore-scripts --prefix rti-aiops/packages/functions` from `apps/`.

The API reads `KUSTO_CLUSTER_URI` and `KUSTO_DATABASE`, or the
`queryServiceUri` and `databaseName` fields of `output/fabric.local.json` that
the bootstrap script writes. In development RTI On-Call polls it every 30 seconds
and falls back to the bundled snapshot when it is not running.

On Windows, the local API and snapshot exporter launch Azure CLI through
`cmd.exe` to support the standard `az.cmd` installation. If the API reports an
Eventhouse query failure, check its terminal for the underlying error and verify
`az login` with an account that can read the database. Restart the API after
updating its source. To create the optional fallback snapshot from Eventhouse,
run `npm run snapshot` from `apps`; without it, both a live-query failure and a
missing snapshot leave the dashboard without data.

RTI AIOps requires [delegated Eventhouse access](#rti-aiops-real-user-roster).
It does not use the loopback API, a snapshot or a sample preview.

## Deploy to Fabric with Rayfin

Use the [pinned CLI and encrypted token storage](deployment.md#rayfin-token-storage)
in the same user session as setup.

The examples use the default item names. If setup used a
[workspace-suffixed name after a 409](deployment.md#rayfin-app-names), use that
app's recorded `itemName` for `--item-name` in both dry runs and deployments.
Check the new hosting URL and configure any required secrets on the new item.

Both apps pin `@microsoft/fabric-user-data-functions` to 2.1.0 to match Rayfin
CLI 2.1.0. The CLI writes runtime metadata schema 3.0, which the 1.36.2 worker
cannot read. Keep each app's `packages/functions/host.json` in source control:
its `2.0` version refers to the Azure Functions host configuration, not the
runtime metadata. Setup restores both Functions packages from their lockfiles.
For manual deployments, [restore the selected app's Functions package](#run-rti-on-call-locally)
before running `up`.

The deployed visualization pages can query Eventhouse directly as the signed-in
viewer and refresh automatically. This uses a single-tenant Microsoft Entra SPA
registration with delegated Azure Data Explorer `user_impersonation`, authorization
code flow with PKCE, and no client secret or custom hosted query API. Eventhouse
permissions still apply to every viewer. RTI On-Call's optional snapshot is a
point-in-time fallback. It cannot replace the live roster required by RTI AIOps.

First deploy the selected app with Rayfin to generate its hosting URL and
ignored `rayfin/.deployments.json`. Then configure live access from the
repository root. The default is RTI On-Call; use `--apps rti-aiops` for RTI
AIOps or `--apps rti-oncall rti-aiops` for both deployments:

```bash
python3 scripts/configure-mock-live.py
```

If this reports missing deployment metadata, complete the initial deployment
for each selected app first; do not create the metadata files or guess hosting URLs
manually. Localhost development does not need this script.

The script creates or reuses the **Fabric RTI Mock Telemetry** app registration,
registers each deployed app's `/auth-redirect.html` SPA callback, and writes public
configuration to the selected frontends' ignored `.env.local` and
`.env.production.local` files without replacing their
Rayfin settings. It discovers the Eventhouse from `output/fabric.local.json`.
The Azure CLI user needs permission to register an Entra application. The script
does not create secrets, grant database access, or grant tenant-wide consent.

| Frontend variable | Purpose |
| --- | --- |
| `VITE_ENTRA_CLIENT_ID` | The SPA application's public client ID. |
| `VITE_ENTRA_TENANT_ID` | The owning Microsoft Entra tenant. |
| `VITE_KUSTO_CLUSTER_URI` | The trusted Fabric Eventhouse HTTPS query endpoint. |
| `VITE_KUSTO_DATABASE` | The KQL database name. |
| `VITE_TELEMETRY_MODE=live` | Enable automatic live updates. Only RTI On-Call supports `snapshot`. |
| `VITE_AIOPS_SOURCES` | RTI AIOps: `otel` (standalone default) or `combined` for the Azure Monitor mirror and OpenTelemetry in one database. |

Build and redeploy the selected apps after configuring them so their bundles include
the public live settings. Open each app and select
**Connect live data** to sign in and consent if requested. Allow the sign-in popup.
If tenant policy requires administrator consent, that approval must be completed
before live queries work. The app silently renews its tokens and refreshes while
open; it never launches a sign-in popup from a timer. No recurring snapshot
deployment is required for a connected live session.

RTI On-Call's authenticated alert backend separately creates live Activator KQL
sources; alert execution is independent of the visualization refresh.

```bash
cd apps
npm run snapshot -- 60                      # optional RTI On-Call fallback, plus 7 days of service health
npm run build                               # typecheck and build RTI On-Call
export RAYFIN_TELEMETRY_OPTOUT=1            # optional
cd rti-oncall                               # RTI On-Call only; RTI AIOps deploys from apps/rti-aiops, see below
npx @microsoft/rayfin-cli@2.1.0 login --tenant <tenant-id>      # interactive sign-in
npx @microsoft/rayfin-cli@2.1.0 up -n --workspace-id <workspace-id> --item-name rti-oncall   # dry run
npx @microsoft/rayfin-cli@2.1.0 up --workspace-id <workspace-id> --item-name rti-oncall
```

Use the signed-in user identity; do not create a service principal
or secret for this.
Static assets are deployed with `assetAccess: protected`, so the apps are
private. Each item gets a generated hosting URL of the form
`https://<generated-name>.webapp.fabricapps.net`. It is not derived from the item
name. `rayfin up` prints
the real one as `hostingUrl` (and a Fabric portal link as `fabricDeepLink`) and
records both, with the item ID, in `rayfin/.deployments.json` (git-ignored):

```bash
grep '"hostingUrl"' */rayfin/.deployments.json     # run from apps/
```

If the Fabric item exists but its deployment record has no `hostingUrl`, publish
the frontend from that app's directory with
`npx @microsoft/rayfin-cli@2.1.0 up staticapp deploy`. This also adds the generated
hosting origin to `services.auth.allowedRedirectUris` and applies the runtime
settings. Open the returned hosting URL, not the Fabric item editor URL or a
hostname copied from another deployment.

Opening that URL in a browser shows a Fabric "Sign in to continue" page. Allow
popups, select **Sign in**, and sign in with an account that can open the
workspace. Requests without a browser session, such as `curl`, get
`401 Authentication required`. Static-hosting sign-in and the **Connect live data**
action are separate: the latter authorizes direct Eventhouse reads. Re-run
`npm run snapshot` and `rayfin up` only to update the fallback snapshot or app
code, not to refresh an already connected live feed.

## On-call workflows in Fabric

RTI On-Call illustrates how to implement each workflow. The paging flows and
tables below are design examples, not resources created by opening the app.

| Workflow | Fabric implementation |
| --- | --- |
| Monitor with warning and alert thresholds | KQL over `OTELTraces` and an Activator rule with two conditions |
| Missing data | Activator heartbeat rule |
| Team, handle, and routing rules | Team roster and routing table in Eventhouse, evaluated by the paging flow |
| Escalation policy | Power Automate flow with notify, wait for acknowledgment, and repeat steps |
| Push, SMS, voice, and email | Teams and Outlook through Activator and Power Automate; SMS and voice through Azure Communication Services |
| Acknowledge from chat | Teams adaptive card buttons that write the acknowledgment back to Eventhouse |
| Schedules and overrides | Shift and override tables in Eventhouse, maintained by the app, with ICS export |
| On-Call Analytics | KQL over the page events and a Real-Time Dashboard |

RTI On-Call uses the [shared engine](../apps/oncall/) to simulate pages from
seven days of five-minute service health data. Each monitor
evaluates real error rates and latency, and the nightly AKS stop shows up as
missing-data pages. Two seeded manual pages are always open, one escalating
and one acknowledged, so a demo always has live work. Teams, people, schedules,
and responder behaviour are fictional and simulated. Actions in RTI On-Call
(acknowledge, reassign, snooze, comment, page) are stored in that browser
only and can be reset from the app.

### RTI AIOps real-user roster

The standalone [`rti-aiops`](../apps/rti-aiops/) app requires live Eventhouse
sign-in and uses actual Entra users instead of RTI On-Call's fictional roster.
The [extension guide](extending.md#existing-telemetry-inputs-for-rti-aiops)
describes the telemetry inputs and their limits.

With [combined inputs](aiops-monitoring.md#4-install-kql-pin-the-inventory-then-opt-in-the-app),
**Telemetry** (`#/telemetry`) and **Overview** show the same 60-minute totals
and source breakdown for OpenTelemetry and the Azure Monitor mirror. Matching
trace and span IDs count once, preferring the OpenTelemetry server span.
Log and metric counts are records, not unique events or sums of metric values.
The app identifies requests marked synthetic. Ingested demo traffic is not
evidence of production health.

**Telemetry** also shows a shared UTC timeline. Filter by requests, logs,
metrics or other external tables. It shows up to two samples per table, not
the full counts. Request rows summarize a service at its latest request time
and can show both copies of a matched request. **Data Agent** (`#/data-agent`)
searches the loaded logs locally; opening the native Fabric agent is separate.

**Analytics** (`#/analytics`) measures `OTELTraces` server spans by service
over 24 hours, 7 days or 30 days, subject to retention. It does not add
mirrored requests. **On-call activity** requires both page tables below and
actual recorded pages. Missing tables or access errors are shown separately
from an empty time range. Failed requests and Activator notifications do not
automatically create pages.

**Overview > Refresh** rereads Eventhouse. It does not sync the Azure Monitor
catalog or register new tables. Use [Settings > Troubleshooting](#troubleshoot-the-azure-monitor-mirror)
to check the catalog. If no tables are registered, first verify recent streaming
data in the selected Log Analytics workspace. The OTLP demo writes directly to
Eventhouse. Have the deployment operator preview and apply the
[catalog-only sync](deployment.md#use-the-existing-eventhouse), then select
**Refresh**. Do not grant app viewers database administrator rights.

Its **SRE Agent** page (`#/sre-agent`) is live. It lists the investigations that
operators started with **Investigate with SRE Agent** on a monitoring page,
read from the `SreAgentInvestigations` ledger as the signed-in viewer, and shows
loading, empty, unconfigured and error states instead of sample data. It needs the
live Eventhouse sign-in and the `sreAgent` function, and the command stays
disabled until both are configured. Setup, permissions, costs and rollback are in
the [SRE Agent runbook](sre-agent.md); the Eventhouse and alerting prerequisites
are in [AIOps infrastructure](aiops-infrastructure.md) and
[AIOps monitoring](aiops-monitoring.md).

**Deploy identity.** RTI AIOps defaults to the Fabric item **`rti-aiops-app`**
(the `id` in [`apps/rti-aiops/rayfin/rayfin.yml`](../apps/rti-aiops/rayfin/rayfin.yml)),
separate from RTI On-Call's `rti-oncall`. Its committed redirect URIs are
localhost only; `rayfin up` adds this item's own hosting origin and nothing is
inherited from another app. Run every AIOps Rayfin command from `apps/rti-aiops`
and pass the selected AIOps item name explicitly to `up` so a changed `id` cannot
retarget another item. Do not run these commands from `apps/rti-oncall`, and do not copy
a hosting URL between the apps' configurations.

1. As a database administrator, run [`fabric/oncall.kql`](../fabric/oncall.kql)
   in the same KQL database configured for the app. It creates or extends
   `OnCallRoster`, `OnCallTeams`, `OnCallEscalationPolicies`, `OnCallSchedules`,
   `OnCallPages` and `OnCallPageEvents`. It does not load sample records.
2. Keep the existing public Entra/Kusto settings described above, and provide
   database read access plus **Table Ingestor on `OnCallRoster`** to the intended
   app users or an explicitly approved Entra group. Table Ingestor is sufficient
   for appending profile revisions; do not grant database administrator just
   for registration. Role grants are an administrator decision and are not
   automatically expanded by the app.
   When deploying both apps through [setup.sh](../setup.sh), supply the
   approved Entra object ID in `ONCALL_PRINCIPAL_ID` and set
   `ONCALL_PRINCIPAL_TYPE` to `Group` (default) or `User`. Setup prepares
   and checks all six tables, then grants and verifies Database Viewer
   and Table Ingestor on `OnCallRoster` for that principal. Test delegated
   access as an app user separately. Grant Table Ingestor on the other
   tables only to users who edit those records.

   To configure just this deployment, run
   `python scripts/configure-mock-live.py --apps rti-aiops` from the repository
   root. This reuses or creates the shared secretless SPA registration (one
   registration for the RTI mock apps), adds only this app's hosting callback to
   it, and preserves existing Rayfin settings. It does
   not change other apps, grant data roles, or grant tenant-wide consent.
   The public live inputs are also written to `.env.production.local`, because
   Rayfin regenerates `.env.local` during deployment builds. Keep the production
   file local and rerun configuration when changing the target.
   Add `--aiops-sources combined` after installing the monitoring functions
   and verifying each viewer's OneLake access. Use `--aiops-sources otel` to
   switch back; omitting the option preserves the current setting. The main
   setup script always selects `combined` for RTI AIOps. Without registered
   mirrors it still shows OpenTelemetry; [syncing the catalog](deployment.md#use-the-existing-eventhouse)
   adds available mirrored inputs on refresh without republishing.
3. Build from `apps/rti-aiops/packages/frontend` with `npm run build`. For the
   first deployment, from `apps/rti-aiops`, dry-run and then create the item:

   ```bash
   cd apps/rti-aiops
   npx @microsoft/rayfin-cli@2.1.0 up -n --workspace-id <workspace-id> --item-name rti-aiops-app   # dry run
   npx @microsoft/rayfin-cli@2.1.0 up --workspace-id <workspace-id> --item-name rti-aiops-app
   ```

   Check the dry run: the item must be `rti-aiops-app` or its recorded
   workspace-suffixed name, never an RTI On-Call item. Then deploy
   static content from `apps/rti-aiops` with
   `npx @microsoft/rayfin-cli@2.1.0 up staticapp deploy --skip-build`. Use the existing
   deployment record. If Functions are new or have changed (including the
   `catalogMirroring` function), first run
   `npm --prefix apps/rti-aiops/packages/functions test` from the repository
   root, then `npx @microsoft/rayfin-cli@2.1.0 up functions deploy` from
   `apps/rti-aiops`. The standalone Functions entry point is compiled under
   `dist/rti-aiops/`, not RTI On-Call's `dist/rti-oncall/` directory.
4. Open the protected app and select **Connect live data**. This explicitly
   authorizes the Eventhouse account used for the roster and telemetry.
   `current_principal_details()` supplies the tenant/object ID, display name,
   and sign-in address; the app never accepts a fictional persona or a supplied
   email as proof of identity. Service principals cannot register as people.

Signing in saves a profile revision, then reads it back before showing the app.
`UserId` is `<tenant-id>:<object-id>`; `UpdatedAt` identifies the latest revision.
Returning users keep their existing `Teams`, `Preferences`, and `TimeZone`.
New users have no team/shift assignment, use the browser's time zone, and
default to immediate email preferences, without inventing phone numbers.
**Teams > People** lists the registered users, the header shows the current
user, and Settings shows their persisted profile. The roster refreshes every
30 seconds while visible. A denied or failed write is an error, not a local
success or a return to the fictional roster.

New and copied live alert drafts default both native email and Teams recipients
to the signed-in roster user's email, even before the separate alert backend
sign-in completes. Editing an existing alert preserves its saved recipients;
the builder still allows an explicit recipient change before publishing.

**Settings > Recommend pages and escalations with AI** (`#/settings/recommend`)
uses the same live `OTELTraces` analysis as the Activator suggestions. Eventhouse
anomaly detection and a nearest-neighbor model in the browser must agree on
unusual error rates, p95 latency or traffic in the last hour compared with the
previous 23 hours. No external AI service or Fabric Data Agent is required.

- **Pages** groups the evidence by service. Review the readings and UTC times,
  team, urgency and description before selecting **Create page**. An open page
  for that service or one resolved since the finding is linked instead. The
  saved page retains the service but is manual, not an Activator run.
- **Escalations** checks each affected service's saved team and links existing
  policies. A suggested policy uses currently staffed team schedules and
  registered team members, with no automatic resolution. Error or latency
  findings default to high urgency and a five-minute wait; traffic changes
  alone default to low urgency and ten minutes. These defaults are editable.
  Review and save it, then link it separately in team setup.

Running the analysis does not write records, send notifications or start
escalations. Insufficient samples or no detected anomalies do not prove health.

Verify persistence in a Fabric KQL queryset:

```kusto
OnCallRoster
| summarize arg_max(UpdatedAt, *) by UserId
| project UserId, Name, Email, TimeZone, Teams, Preferences, UpdatedAt
| order by Name asc
```

Open **Teams > Set up teams** (`#/teams/setup`) to configure real teams:

1. Select **Initialize / upgrade OnCallTeams** to create or extend the table.
   This explicit operation needs Database User/Admin; it inserts no sample rows.
2. Provide a stable lowercase team ID, name, on-call handle, optional chat
   channel, owned services, an optional saved escalation policy, and members
   selected from the real signed-in-user roster.
   **Owned services** is an editable comma/newline-separated list of exact
   `service.name` values, including custom services (1-128 characters, without
   whitespace, commas or semicolons). Clear it to remove ownership. This does
   not expand the built-in service catalog supported by native alert authoring.
3. Select **Save team to Eventhouse**. Saving needs database read access and
   Table Ingestor on `OnCallTeams`; the app reads the saved record back before
   reporting success. Select a saved team to edit it; IDs cannot be renamed.

The table stores `TeamId`, `Name`, `Handle`, `EscalationPolicyId`, `ChatChannel`,
`Services:dynamic`, `MemberIds:dynamic`, and `UpdatedAt:datetime`. Read the latest
revision with:

```kusto
OnCallTeams
| summarize arg_max(UpdatedAt, *) by TeamId
| project TeamId, Name, Handle, ChatChannel, Services, MemberIds, EscalationPolicyId
```

In the standalone app, `OnCallTeams.MemberIds` is the canonical membership
source; the legacy `OnCallRoster.Teams` field is preserved but not used to assign
memberships. Team configuration refreshes every 30 seconds while visible.
Missing tables and read/write errors remain explicit; there is no fallback to
fictional teams. Services may have only one owner, and handles must be unique.
Saves append revisions with last-save-wins semantics, not transactional
compare-and-swap; coordinate concurrent edits. Deleting teams is not supported.

Team setup does not deploy flows, assign shifts, change existing alert owners,
or grant team-admin status. Policy options come from `OnCallEscalationPolicies`; configure
a real schedule source and operational workflow before paging. Team membership
and native alert team IDs are display/routing metadata, not authorization.
The backend accepts validated custom team IDs for native alerts, but does not
use team metadata to authorize workspace access or publish simulated paging.

Open **Schedules > Create / edit schedules** (`#/schedules/setup`):

1. Explicitly initialize/upgrade `OnCallSchedules` (Database User/Admin).
   No sample schedules or people are imported. Create a saved team first.
2. Enter an immutable schedule ID, name, owning team and IANA time zone.
   Add, remove and reorder rotation layers; later layers take precedence.
3. Give each layer a name, ISO UTC rotation anchor and positive shift duration
   in half-hour multiples. Select real roster people explicitly, then order
   them using Move up/down. Empty member lists stay unassigned. The anchor
   starts member 1's turn in a repeating rotation projected both before and
   after that anchor; it is not an activation date.
4. Optionally restrict coverage to weekdays and whole-hour ranges in the
   schedule's time zone. Use separate layers for overnight ranges. Add
   explicitly assigned overrides with UTC start/end on half-hour boundaries;
   overrides take precedence over layers, and later overlapping overrides win.
5. Save using database read access plus Table Ingestor on `OnCallSchedules`.
   Success requires exact read-back, including member/layer/override order.
   Team schedule links derive from the saved owning team without changing
   team membership. Saved schedules become available as policy targets.

The table stores `ScheduleId:string`, `Name:string`, `TeamId:string`,
`TimeZone:string`, `Layers:dynamic`, `Overrides:dynamic` and `UpdatedAt:datetime`.
Layer and override shapes match the shared `Schedule` model in
[`apps/oncall/src/types.ts`](../apps/oncall/src/types.ts). Read the latest
revision with:

```kusto
OnCallSchedules
| summarize arg_max(UpdatedAt, *) by ScheduleId
| project ScheduleId, Name, TeamId, TimeZone, Layers, Overrides
```

Schedule reads refresh every 30 seconds while visible. Missing tables,
malformed rows and read/write errors are explicit, not seeded-data fallbacks.
Revisions are append-only and last-save-wins, not transactional compare-and-swap;
coordinate edits. IDs cannot be renamed and deletion is not supported.
Timelines, upcoming shifts and ICS exports are computed locally on a 30-minute
preview grid; local-time coverage edges can be approximate in time zones whose
offsets are not half-hour aligned. **Saving definitions does not materialize
`OnCallShifts`, deploy handover/notification jobs, or alter native Activator
actions.** The Schedules page shows **No schedules configured** until a real
definition is saved. Creating a team does not assign people to shifts.

Open **Escalations > Create / edit policies** (`#/escalations/setup`) or follow
**Create or edit escalation policies** in team setup:

1. Explicitly initialize/upgrade `OnCallEscalationPolicies` (Database User/Admin).
   No fictional policies are imported. Create a team with no policy first if
   no real teams exist.
2. Enter an immutable policy ID, name and owning team. Add, remove and reorder
   escalation steps. Each step selects current roster people, saved teams or
   saved schedule definitions, a positive whole-minute escalation wait, and
   notify-all or round-robin assignment. Schedule targets use their explicit
   real-person assignments; external policy execution remains simulated.
3. Configure additional repeat cycles (0 runs the steps once) and whether the
   simulated page resolves after exhaustion. Save and read back the ordered
   configuration, using database read access plus Table Ingestor on the policy
   table. Select **Edit policy** in the escalation table to change a saved row.
4. Select the saved policy in team setup and save that team to link it. Saving
   a policy does not automatically rewrite team records or other policies.

The policy table stores `PolicyId:string`, `Name:string`, `TeamId:string`,
`Steps:dynamic`, `Repeat:int`, `ResolveAfterExhausted:bool` and
`UpdatedAt:datetime`. Each ordered step contains `id`, `escalateAfterMinutes`,
`assignment` and `targets` (`{kind: "user"|"team"|"schedule", id: "..."}`).
Read the latest revision with:

```kusto
OnCallEscalationPolicies
| summarize arg_max(UpdatedAt, *) by PolicyId
| project PolicyId, Name, TeamId, Steps, Repeat, ResolveAfterExhausted
```

Policy reads refresh every 30 seconds while visible. Missing tables, invalid
rows and read/write errors are explicit, not a fallback to seeded policies.
IDs cannot be renamed and deletion is not supported. Revisions use the same
last-save-wins semantics as teams, not transactional compare-and-swap.
**Persisting policies does not deploy or run Power Automate flows, send
notifications, assign shifts, or change existing native Activator actions.**
Policy target resolution and page execution remain simulations.

This is a trusted-workspace sample, not a row-isolated identity directory.
Table Ingestors can append rows outside the app too, including other user IDs;
do not grant that role to untrusted callers. Introduce a server-validated,
row-authorized registration service before using the roster as a security
boundary. Names and sign-in addresses are personal data: obtain the necessary
organizational approval and set appropriate table access, retention, and
deletion procedures. Profile revisions are append-only and must always be
queried with `arg_max`; they are not hard upserts.

**Pages** reads shared pages opened in the past 30 days. Creating a page for
a saved team requires Table Ingestor on `OnCallPages`. Acknowledging,
commenting, reassigning and resolving require Table Ingestor on
`OnCallPageEvents`. The app checks the saved action by reading it back.
Recording a page or action does not send notifications or run an escalation.
Published Activator alerts remain the separate execution path described below.

### Troubleshoot the Azure Monitor mirror

In RTI AIOps, open **Settings > Troubleshooting** (`#/settings`). Select
**Sign in to Fabric** if prompted, then **Find catalogs**. Select the Azure
Monitor catalog in the app workspace, or paste its item ID, **not** the
connection ID. A single match is selected automatically.

- [Get mirroring status](https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/monitoring/get-mirroring-status)
  shows the catalog state, last sync attempt and any error code.
- [List tables mirroring status](https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/monitoring/list-tables-mirroring-status)
  reads all pages. With live combined inputs, compare each table name with
  the latest Eventhouse inventory. A name match alone does not prove that
  the table is accelerated, readable or contains recent rows. If a running
  table is missing, have the deployment operator rerun
  [catalog-only sync](deployment.md#use-the-existing-eventhouse) to create missing KQL shortcuts.
- [Refresh catalog metadata](https://learn.microsoft.com/en-us/rest/api/fabric/mirroredcatalog/refresh/refresh-catalog-metadata)
  requires confirmation. The app polls accepted requests for up to a minute.
  If completion is unconfirmed, check status before retrying. A successful
  refresh does not backfill data or [register external Delta tables](deployment.md#use-the-existing-eventhouse).

**Copy Azure CLI commands** works without a Rayfin session. Use `az login`
with your own authorized account. Before a catalog is selected, the panel
provides a lookup command. Each list command returns one page.

Deploy both Functions and the frontend to the same active RTI AIOps item.
The authenticated `catalogMirroring` function uses the app owner's Fabric
permissions. Only share Execute access with users trusted to see catalog and
table names and status in that workspace. Listing needs workspace Viewer;
status needs catalog read access. Refresh also needs catalog write access and
is **disabled by default**. To enable it, run the following from
[`apps/rti-aiops`](../apps/rti-aiops/) and enter approved Fabric sign-in
emails at the masked prompt (comma-separated; `@domain` allows the whole domain):

```bash
npx @microsoft/rayfin-cli@2.1.0 secret set AIOPS_MIRROR_REFRESH_OPERATORS
```

Use the literal `authenticated` only if **every authenticated caller with
Execute access** is approved to refresh metadata using the owner's permissions.
Setup accepts this value or a comma-separated list of individual emails and
only seeds an absent setting. This policy applies only to in-app metadata
refresh, not to shortcut creation, CLI calls or SRE Agent access. It is not
needed to read existing telemetry.

### Alert rules built in the app

Open `#/rules/new`, select **Sign in to Fabric**, and use the Fabric SSO popup.
Choose error rate, p95 latency, request rate or missing data, a service, an
evaluation window, warning/alert thresholds, and native Teams or email actions.
Recipients must be real addresses; demo `.example` addresses are rejected.
**Save stopped in Fabric** persists without activating notifications.
**Save and start in Fabric** enables the rules and can send real notifications.
No CLI command or manual action attachment is needed.

The authenticated `alertRules` function in
[`packages/functions`](../apps/rti-oncall/packages/functions/) calls the Fabric
REST API using a platform-issued Fabric token. It creates a scheduled KQL
source on the workspace's `observability` database and one native rule per
threshold/action. The editable configuration is stored in the Activator
definition, not browser storage. Save completes only after a definition
read-back. The list reloads persisted alerts, and edit, start/stop and delete
operate on the same live items. Stale revisions are rejected; retrying a create
does not create another copy.

**Open in Activator** leads to execution history and delivery errors. The
historical preview uses the bundled snapshot, not delivery telemetry. Live
alerts are not replayed through the demo page engine and continue running when
the browser closes. Request-rate drop rules emit zero-value buckets even when
all service data is absent. The p95 preview is a request-weighted approximation of
five-minute percentiles; it is not the exact percentile over the entire window.
**Suggest from data** remains a historical threshold aid, not a guarantee of
future notification frequency.

Native actions here are Teams and email only. Power Automate paging, SMS,
rotations and escalation remain simulated features, not hidden
manual deployment steps. Legacy browser-only rules remain labeled **Local
demo**; **Publish to Fabric** opens them in the builder with the unsupported
paging action removed and requires real notification recipients. Resetting
demo rules in RTI On-Call's Settings never deletes live alerts. The
standalone RTI AIOps Settings page has no Demo panel or demo-reset buttons.

For deployment, `services.functions` must be enabled with `auth.type:
application`; the checked-in Rayfin configuration supplies this. Run the normal
full `rayfin up` so authentication settings and function code are both applied.
The Fabric app owner needs Contributor access to the workspace and read access
to the Eventhouse. Browser users need Execute access to this app and authenticate
through Fabric SSO. Azure CLI tokens without `Item.Execute.All` cannot be used
for Rayfin's external token exchange; this does not replace browser SSO.

## Security notes

* The API binds to `127.0.0.1`, accepts only `GET`, sends `request_readonly`
  KQL, and uses your existing `az` sign-in. It stores and exposes no secret.
* The snapshot and the apps contain only the synthetic telemetry that the demo
  already generates.
* The alert function uses the app owner's external-resource permissions. Share
  app Execute access only with trusted on-call operators: they can manage the
  app's shared alerts and recipients. The function accepts structured rules,
  not arbitrary KQL, URLs or item definitions, confines operations to its own
  workspace, and will not edit/delete items without its app-specific marker.
  Fabric resource tokens remain server-side.
* The AKS cluster is stopped by a tenant policy at night, so take the snapshot
  while the cluster is running if you want fresh data.
