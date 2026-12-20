# Mock observability apps on Rayfin

This optional extension adds three small web apps that imitate the look and
workflow of Datadog, Coralogix, and groundcover, backed by the telemetry that
the AKS demo already stores in the Fabric Eventhouse. They are built as
Rayfin (the Microsoft Fabric Apps SDK and CLI) projects, so each one can be
deployed to the Fabric workspace as a static app item.

A fourth app, `rti-oncall`, is the Fabric Real-Time Intelligence side of an
on-call comparison: the Datadog mock has a Datadog On-Call section and
`rti-oncall` shows the same pages, schedules, and escalations built with Fabric
components. See [On-Call: Datadog and Fabric RTI side by side](#on-call-datadog-and-fabric-rti-side-by-side).

> **Unofficial demo mocks.** They are original code written to resemble the
> public web interfaces of those products and are not affiliated with or
> endorsed by Datadog, Inc., Coralogix Ltd., or groundcover Inc. No vendor logo,
> image, or source code is included. Each app shows a disclaimer.

```mermaid
flowchart LR
  E[(Fabric Eventhouse<br/>OTELTraces, OTELLogs, OTELMetrics)]
  E -->|read-only KQL, your az token| A[apps/telemetry<br/>loopback API 127.0.0.1:8787]
  E -->|read-only KQL, signed-in viewer| L[Shared browser client<br/>Entra SPA authentication + auto-refresh]
  E -->|npm run snapshot| S[telemetry.snapshot.json]
  A -->|dev: live, 15 s refresh| D[datadog-mock]
  A --> C[coralogix-mock]
  A --> G[groundcover-mock]
  A --> R[rti-oncall]
  L -->|deployed build| D
  L --> C
  L --> G
  L --> R
  S -.->|labeled fallback| D
  S -.-> C
  S -.-> G
  S -.-> R
  O[apps/oncall<br/>shared on-call engine] -.-> D
  O -.-> R
```

## Layout

| Path | Purpose |
| --- | --- |
| [`apps/telemetry/`](../apps/telemetry/) | Shared data layer: read-only Node and authenticated browser Kusto clients, shared bounded KQL, a pure bundle builder (services, dependency edges, traces, joined logs, metric series), a loopback API, a snapshot exporter, and the typed client (`useTelemetry`, query parser, formatters) that all four apps import as `@telemetry`. |
| [`apps/datadog-mock/`](../apps/datadog-mock/) | Log Explorer, APM service catalog and service pages, service map, trace flame graph and waterfall, Metrics Explorer, a dashboard, Monitors, and On-Call (pages, incidents, teams, schedules, escalation policies, analytics, and settings). |
| [`apps/oncall/`](../apps/oncall/) | Shared, deterministic on-call engine imported as `@oncall`: seeded teams, schedules, routing rules, escalation policies, and monitors; pages derived from seven days of real service health; viewer actions; analytics; the Datadog and Fabric capability matrix; and cross-links between the two apps. |
| [`apps/rti-oncall/`](../apps/rti-oncall/) | On-call management for Fabric Real-Time Intelligence: the same pages and schedules expressed as Activator rules, Eventhouse tables, and Power Automate paging flows, plus a capability matrix and a side-by-side page comparison. |
| [`apps/rti-aiops/`](../apps/rti-aiops/) | Standalone Fabric on-call experience with pages, schedules, escalation flows, Activator rules and analytics, without vendor comparison pages or mock-app cross-links. |
| [`apps/coralogix-mock/`](../apps/coralogix-mock/) | Dark APM service catalog with derived SLO and health, service drill-down, service map, Explore Logs, Explore Tracing, plus local-only alert definitions for metrics, logs, traces and simulated email/Teams/PagerDuty destinations. |
| [`apps/groundcover-mock/`](../apps/groundcover-mock/) | Workloads, map, Logs, Traces, Metrics, and Dashboards in the light groundcover layout. |

Each app has `rayfin/rayfin.yml` (static hosting from `packages/frontend`) and a
Vite, React, and TypeScript frontend with hand-written SVG charts. One hoisted
install in `apps/` serves all four frontends. RTI On-Call also uses the Rayfin
client/Fabric authentication SDK and a separately installed Functions package
for persistent alert authoring.

## What is real and what is derived

* **Real:** service names, request counts, error rates, latency percentiles,
  dependency edges, traces and spans, logs, and the two metrics
  (`demo.requests`, `demo.request.duration`).
* **Derived deterministically from those numbers:** Apdex (T = 500 ms), SLO and
  health status, monitor and issue badges.
* **Not available, so not invented:** CPU and memory, hosts beyond the AKS node,
  and users. The AKS shop emits varied synthetic log lines (DEBUG to ERROR) from
  a fixed catalog, with `event.name`, `error.type` and HTTP attributes; the
  apps show those plus service, pod, node, version, scenario, outcome, and
  trace and span IDs. The Container Apps job still sends a single fixed body. Navigation entries that the real products have but this
  data cannot back are visible and show a "Not part of this mock" toast.

## Run locally

Requirements: Node.js 24 or later, Azure CLI signed in to an account that can
read the KQL database, and the AKS demo running so that data is flowing.

```bash
cd apps
npm ci
npm ci --ignore-scripts --prefix rti-oncall/packages/functions
npm ci --ignore-scripts --prefix migration-advisor/packages/functions
npm test                      # telemetry, on-call engine and alerting tests
npm run api                   # read-only API on http://127.0.0.1:8787
npm run dev:datadog           # http://localhost:5181
npm run dev:coralogix         # http://localhost:5182
npm run dev:groundcover       # http://localhost:5183
npm run dev:rti-oncall        # http://localhost:5184
```

The function packages are not npm workspaces; install their dependencies
separately as shown above to resolve the Fabric SDK imports before building
or running tests.

The API reads `KUSTO_CLUSTER_URI` and `KUSTO_DATABASE`, or the
`queryServiceUri` and `databaseName` fields of `output/fabric.local.json` that
the bootstrap script writes. In dev the apps poll it every 15 seconds and fall
back to the bundled snapshot when it is not running.

On Windows, the local API and snapshot exporter launch Azure CLI through
`cmd.exe` to support the standard `az.cmd` installation. If the API reports an
Eventhouse query failure, check its terminal for the underlying error and verify
`az login` with an account that can read the database. Restart the API after
updating its source. To create the optional fallback snapshot from Eventhouse,
run `npm run snapshot` from `apps`; without it, both a live-query failure and a
missing snapshot leave the dashboard without data.

The Coralogix mock's **Alerts > Alert Definitions** page saves rules in the
browser and evaluates their current signal against the telemetry window. Its
**Alerts > Incidents** view records alert-generated incidents locally: a
triggered condition opens an incident, acknowledgment and assignment are
simulated, snooze records a local reminder time, and alert recovery resolves it.
A later trigger edge creates a new incident. This is separate from Datadog's
manually declared, On-Call Page-linked incidents. Email, Microsoft Teams and
PagerDuty are simulated notification destinations only; this mock does not
deliver messages or manage on-call schedules. Coralogix's documented PagerDuty
connector routes alerts to PagerDuty, where schedules and escalations are
managed.

## Deploy to Fabric with Rayfin

The deployed visualization pages can query Eventhouse directly as the signed-in
viewer and refresh automatically. This uses a single-tenant Microsoft Entra SPA
registration with delegated Azure Data Explorer `user_impersonation`, authorization
code flow with PKCE, and no client secret or custom hosted query API. Eventhouse
permissions still apply to every viewer. The bundled snapshot is a labeled,
point-in-time fallback, not a live feed.

Deployment is a two-pass process: first deploy all four apps with the Rayfin
commands below to generate their hosting URLs and ignored
`rayfin/.deployments.json` files. Then configure live access:

```bash
python3 scripts/configure-mock-live.py
```

If this reports missing deployment metadata, complete the initial deployment
for every app first; do not create the metadata files or guess hosting URLs
manually. Localhost development does not need this script.

The script creates or reuses the **Fabric RTI Mock Telemetry** app registration,
registers each deployed app's `/auth-redirect.html` SPA callback, and writes public
configuration to each frontend's ignored `.env.local` without replacing its
Rayfin settings. It discovers the Eventhouse from `output/fabric.local.json`.
The Azure CLI user needs permission to register an Entra application. The script
does not create secrets, grant database access, or grant tenant-wide consent.

| Frontend variable | Purpose |
| --- | --- |
| `VITE_ENTRA_CLIENT_ID` | The SPA application's public client ID. |
| `VITE_ENTRA_TENANT_ID` | The owning Microsoft Entra tenant. |
| `VITE_KUSTO_CLUSTER_URI` | The trusted Fabric Eventhouse HTTPS query endpoint. |
| `VITE_KUSTO_DATABASE` | The KQL database name. |
| `VITE_TELEMETRY_MODE=live` | Enable automatic live updates; `snapshot` explicitly opts out. |

Build and redeploy all four apps after configuring them so their bundles include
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
npm run snapshot -- 60                      # last 60 minutes (plus 7 days of service health) into each app's public/ folder
npm run build                               # typecheck and build all four
export RAYFIN_TELEMETRY_OPTOUT=1            # optional
cd datadog-mock
npx @microsoft/rayfin-cli login --tenant <tenant-id>      # interactive sign-in
npx @microsoft/rayfin-cli up -n --workspace-id <workspace-id>   # dry run
npx @microsoft/rayfin-cli up --workspace-id <workspace-id>
```

Repeat the last two commands in `coralogix-mock`, `groundcover-mock`, and
`rti-oncall`. Use the signed-in user identity; do not create a service principal
or secret for this.
Static assets are deployed with `assetAccess: protected`, so the apps are
private. Each item gets a generated hosting URL of the form
`https://<generated-name>.webapp.fabricapps.net`. It is not derived from the item
name: a guessed host such as `datadog-mock-<region>.webapp.fabricapps.net`
returns `404 The requested application could not be found`. `rayfin up` prints
the real one as `hostingUrl` (and a Fabric portal link as `fabricDeepLink`) and
records both, with the item ID, in `rayfin/.deployments.json` (git-ignored):

```bash
grep '"hostingUrl"' */rayfin/.deployments.json     # run from apps/
```

If the Fabric item exists but its deployment record has no `hostingUrl`, publish
the frontend from that app's directory with
`npx @microsoft/rayfin-cli up staticapp deploy`. This also adds the generated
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

A snapshot keeps every log line in its window but only a sample of traces (the
newest, every error, and the slowest), so older minutes of the trace histograms
lean towards errors; the apps say so next to the chart. The live API keeps the
newest 2,500 logs plus up to 600 error logs, so in dev mode the log histogram
over a long window overstates errors in its older minutes.

## On-Call: Datadog and Fabric RTI side by side

The Datadog mock has a Datadog On-Call section modelled on the public
[Datadog On-Call documentation](https://docs.datadoghq.com/service_management/on-call/):
monitors page a team through its `@oncall-<team>` handle, ordered routing rules
pick an escalation policy and urgency (with support hours), the policy notifies
schedule, user, or team targets step by step until someone acknowledges, and
responders acknowledge, reassign, snooze, comment, declare a page-linked
incident, or resolve. Declared incidents have a separate browser-local
On-Call > Incidents workflow for acknowledgment, assignment, resolution, and
history; these actions do not create external incidents or change page
escalation state. Schedules have layers, restrictions, and overrides; analytics report
MTTA, MTTR, escalations, and responder load.

`rti-oncall` applies the same methodology with Fabric Real-Time Intelligence:

| Datadog On-Call | Fabric RTI equivalent in `rti-oncall` |
| --- | --- |
| Monitor with warning and alert thresholds | KQL over `OTELTraces` and an Activator rule with two conditions |
| Missing data | Activator heartbeat rule |
| Team, handle, and routing rules | Team roster and routing table in Eventhouse, evaluated by the paging flow |
| Escalation policy | Power Automate flow with notify, wait for acknowledgment, and repeat steps |
| Push, SMS, voice, and email | Teams and Outlook through Activator and Power Automate; SMS and voice through Azure Communication Services |
| Acknowledge from Slack or the mobile app | Teams adaptive card buttons that write the acknowledgment back to Eventhouse |
| Schedules and overrides | Shift and override tables in Eventhouse, maintained by the app, with ICS export |
| On-Call Analytics | KQL over the page events and a Real-Time Dashboard |

Both apps render one deterministic model from [`apps/oncall/`](../apps/oncall/),
so page numbers, responders, and timestamps match. The model is built from the
seven days of five-minute service health in the snapshot: each monitor
evaluates real error rates and latency, and the nightly AKS stop shows up as
missing-data pages. Two seeded manual pages are always open, one escalating
and one acknowledged, so a demo always has live work. Teams, people, schedules,
and responder behaviour are fictional and simulated. Actions you take in either
app (acknowledge, reassign, snooze, comment, page) are stored in that browser
only and can be reset from the app.

### RTI AIOps real-user roster

The standalone [`rti-aiops`](../apps/rti-aiops/) app differs from the comparison
apps: it requires live Eventhouse sign-in and replaces fictional People with
actual Entra users. The comparison apps retain their original fictional roster.
The [extension guide](extending.md#existing-telemetry-inputs-for-rti-aiops)
describes the existing OpenTelemetry inputs and their limits.

The standalone app also has an **AI chat** page. It is disabled: a Foundry
model and a verified, read-only Operations Agent integration using each
operator's permissions are not yet configured. The page sends no messages or
telemetry to an AI service and does not establish mirrored-catalog queryability.

Its **SRE Agent** page (`#/sre-agent`) is a static design mockup for the
proposed [Azure SRE Agent integration](sre-agent.md). It does not need live
sign-in, sends no requests, and every investigation and value on it is
fictional.

1. As a database administrator, run [`fabric/oncall.kql`](../fabric/oncall.kql)
   in the same KQL database configured for the app. It creates or extends
   `OnCallRoster`, `OnCallTeams`, `OnCallEscalationPolicies` and `OnCallSchedules`; it does not load fictional records.
2. Keep the existing public Entra/Kusto settings described above, and provide
   database read access plus **Table Ingestor on `OnCallRoster`** to the intended
   app users or an explicitly approved Entra group. Table Ingestor is sufficient
   for appending profile revisions; do not grant database administrator just
   for registration. Role grants are an administrator decision and are not
   automatically expanded by the app.
   To configure just this deployment, run
   `python scripts/configure-mock-live.py --apps rti-aiops` from the repository
   root. This reuses or creates the secretless SPA registration, registers the
   actual hosting callback, and preserves existing Rayfin settings. It does
   not change other apps, grant data roles, or grant tenant-wide consent.
   The public live inputs are also written to `.env.production.local`, because
   Rayfin regenerates `.env.local` during deployment builds. Keep the production
   file local and rerun configuration when changing the target.
3. Build from `apps/rti-aiops/packages/frontend` with `npm run build`, then deploy
   static content from `apps/rti-aiops` with
   `npx @microsoft/rayfin-cli up staticapp deploy --skip-build`. Use the existing
   deployment record. If the item has no deployed Functions (the alert panel
   reports this explicitly), first run
   `npm --prefix apps/rti-aiops/packages/functions test` from the repository
   root, then `npx @microsoft/rayfin-cli@2.1.0 up functions deploy` from
   `apps/rti-aiops`. The standalone Functions entry point is compiled under
   `dist/rti-aiops/`, not the comparison app's `dist/rti-oncall/` directory.
   The standalone backend uses Functions SDK 2.1.0 with CLI 2.1.0. CLI 2.x writes
   runtime metadata that the older 1.36.2 worker cannot read; upgrade and restore
   the standalone Functions package before deploying it with CLI 2.x. Keep its
   checked-in `host.json`: CLI 2.x requires this Azure Functions host
   configuration before it will publish the backend.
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

Page actions are isolated in browser storage by the current tenant/object ID.
They still **do not** persist `OnCallPages`/`OnCallPageEvents`, send
notifications, or control a real Power Automate flow. Invented manual pages and
simulated human acknowledgments are disabled in this standalone app. Published
Activator alerts remain the separate execution path described below.

Routes are aligned, and each view links to its counterpart in the other app:

| Datadog mock | `rti-oncall` |
| --- | --- |
| `#/on-call` | `#/` |
| `#/on-call/pages[/<id>]` | `#/pages[/<id>]` |
| `#/on-call/teams[/<id>]` | `#/teams[/<id>]` |
| `#/on-call/schedules[/<id>]` | `#/schedules[/<id>]` |
| `#/on-call/escalation-policies[/<id>]` | `#/escalations[/<id>]` |
| `#/on-call/analytics` | `#/analytics` |
| `#/on-call/settings` | `#/settings` |
| `#/monitors[/<id>]` | `#/rules[/<id>]` |
| (no counterpart) | `#/rules/new`, `#/rules/<id>/edit` |

`rti-oncall` also has `#/compare`, a 27-row capability matrix, and
`#/compare/<page-id>`, which lays out one page's lifecycle in Datadog terms next
to the Fabric components that perform each step. Each row carries one of four
labels: **Native in Fabric** (6), **Activator + Power Automate** (9), **Built on
Fabric data** (9), or **Gap** (3). The gaps are declaring an incident (hand off
to an ITSM tool instead), a dedicated on-call mobile app (Teams mobile
notifications instead), and cross-organisation paging.

The comparison's schedules, paging and escalation flow are a design demonstration.
It does not create Power Automate flows or on-call Eventhouse tables. Alert
authoring is different: the rule builder now creates real Activator items and
native Teams/email actions directly from the web UI.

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
rotations and escalation remain simulated comparison features, not hidden
manual deployment steps. Legacy browser-only rules remain labeled **Local
demo**; **Publish to Fabric** opens them in the builder with the unsupported
paging action removed and requires real notification recipients. Resetting
demo rules in the comparison app's Settings never deletes live alerts. The
standalone RTI AIOps Settings page has no Demo panel or demo-reset buttons.

For deployment, `services.functions` must be enabled with `auth.type:
application`; the checked-in Rayfin configuration supplies this. Run the normal
full `rayfin up` so authentication settings and function code are both applied.
The Fabric app owner needs Contributor access to the workspace and read access
to the Eventhouse. Browser users need Execute access to this app and authenticate
through Fabric SSO. Azure CLI tokens without `Item.Execute.All` cannot be used
for Rayfin's external token exchange; this does not replace browser SSO.

The hosted URLs in [`apps/oncall/src/links.ts`](../apps/oncall/src/links.ts)
drive the cross-links. After the first `rayfin up` of each app, put its
`hostingUrl` there, add the `rti-oncall` URL to `allowedRedirectUris` in
`apps/rti-oncall/rayfin/rayfin.yml`, then build and deploy both apps again.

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
