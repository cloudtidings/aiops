# RTI AIOps: Eventhouse monitoring and Fabric Activator

This is an **opt-in** profile. Fabric Activator evaluates the rules independently
of open browsers, demo shifts, and Grafana. Nothing here creates a workspace,
changes permissions, starts a collector, or sends a notification by default.
The app's rule simulator is not the production evaluator. For investigation,
Rayfin, the Fabric Data Agent and Operations Agent, see [SRE agent](sre-agent.md).

## 1. Establish the boundary and run offline checks

Use Python 3.10+, Node 24+ and the pinned Collector Contrib 0.141.0. From
the checkout root:

```powershell
python scripts\deploy-aiops-monitoring.py
python scripts\deploy-aiops-monitoring.py --test-delivery
python -m unittest discover -s tests -p "test_aiops_monitoring.py"
python -m unittest discover -s tests -p "test_aiops_infra.py"
python -m unittest discover -s tests -p "test_collector_profile.py"
node --test "apps/telemetry/test/*.test.mjs" "apps/telemetry/client/test/*.test.mjs"
python scripts\smoke_collector.py
```

The first two commands generate stopped definitions in memory, without sign-in
or contacts. The smoke test uses Docker or an absolute path in `OTELCOL_BIN`
to the verified native binary. It replaces both remote sinks with debug sinks,
shortens the scrape interval and uses local ports. It runs the demo bases and
both rendered production profiles with a fixed test policy, sending approved,
rejected and deliberately sensitive samples. Use `--profile production` to run
only the latter. Never use real telemetry for this test. [CI](../.github/workflows/validate.yml)
also validates the demo exporter configurations before the smoke test.

For the following **live gates**, obtain separate approval per change. Use a
dedicated CLI session in the right tenant. The [deployment tool](../scripts/deploy-aiops-monitoring.py)
resolves existing names exactly, rejects ambiguity and verifies the database
parent. Defaults and overrides, reused on each invocation:

```powershell
$target = @('--workspace','AIops Workspace','--eventhouse','AIops','--database','AIops','--app','rti-aiops-app')
```

`--app` is the managed Activator item prefix, not an app deployment.
Require active supported capacity, a database schema administrator for KQL
installation and an approved Fabric user with item read/write for Reflex
authoring. The running rule owner, watchdog, app readers and agent identities
each need appropriate database read access **and** access to the shortcut
data. Test as each identity. Do not grant schema administration to readers.
The collectors only need ingestion rights, not mirror access.

## 2. Prepare the database and Mirror Azure Monitor shortcuts

**Main setup:** with `ENABLE_AZMON_CATALOG=true`, the
[existing Eventhouse stage](deployment.md#use-the-existing-eventhouse) mirrors
**all current and future tables**. Setup creates missing accelerated KQL
shortcuts for ready tables, verifies reads and rescans the whole source at
the end. For tables that appear later, rerun only the linked catalog stage.
Do not create a second catalog or repeat the creation commands below.
Verify acceleration, schema and data as described in steps 3 and 4 for the
three inputs used by monitoring. These checks do not limit mirror scope.

**Separate restricted production profile:** follow steps 1-4 below only when
the approved scope is exactly three tables.

1. Confirm the [base schema](../fabric/schema.kql) exists in the **AIops KQL
   database inside AIops Eventhouse**. Do not apply a bootstrap schema update
   over unrelated objects. Save prior definitions privately before changes.
2. Identify the Log Analytics workspace backing Application Insights and AKS
   Container Insights (`aiops-workspace` or the approved reuse). Verify
   recent streaming data and stable service labels. Follow
   [infrastructure step 6](aiops-infrastructure.md#6-onboard-workloads-and-scope-the-azure-monitor-mirror)
   for region, permissions and connection checks. Mirror **exactly `AppTraces`,
   `AppRequests` and `ContainerLogV2`**. No additional or future tables are
   approved.

   - For an existing service-principal connection, use the
     [catalog helper](../scripts/create-azmon-mirrored-catalog.py) **with `--aiops --auth-mode ServicePrincipal`**
     and the [explicit IDs and name](aiops-infrastructure.md#existing-service-principal-connection).
     Use the LAW customer GUID, not its ARM ID. Preview without `--apply`
     (live, read-only discovery). Choose the narrowest selectable parent,
     repeating `--scope` for each discovered segment in root-first order or
     omitting it for a selectable root. Check the binding, namespaces and
     exactly three `mountedTables` entries. Never use the all-tables demo mode.
     Only after separate approval, repeat the same invocation with `--apply`.
     The helper verifies reuse or creation; it never edits a mismatched item.
   - Alternatively, use the [same-tenant workspace identity mode](aiops-infrastructure.md#same-tenant-workspace-identity-alternative)
     with `--aiops --auth-mode WorkspaceIdentity` and verify only
     `AppTraces`, `AppRequests` and `ContainerLogV2`. If exact
     selection is unavailable, stop. There is no fallback to sibling tables.

   Allow about 15 minutes for initial shortcuts. Only new data is mirrored;
   there is no backfill. Check refresh status and compare the actual mirrored
   set for equality. Stop on missing, ambiguous or extra tables or a binding
   mismatch; do not widen the mirror. The automatic endpoint is not the
   existing **AIops** database.
3. For each approved table, verify `Tables/dbo/<table>` and provision an
   [accelerated KQL table shortcut](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial#add-the-mirrored-data-to-an-existing-eventhouse)
   from the mirrored Azure Monitor item with the exact table name. Check
   `.show external tables` first. Never replace a conflicting object or
   substitute a plain `;impersonate` table: Kusto rejects acceleration on it.
   Review the cache period, `.show external table ['<table>'] policy query_acceleration` and
   index refresh. Stop if [acceleration](https://learn.microsoft.com/en-us/kusto/management/alter-query-acceleration-policy-command)
   is unsupported or not enabled. Check `external_table('<table>') | getschema`
   and `external_table('<table>') | summarize Rows=count(), Latest=max(TimeGenerated)`
   for **each** name. Resolve missing tables, denied reads or schema mismatches
   first; they are not empty results.
4. Require datetime `TimeGenerated`, trace `Message`, request `DurationMs`
   and `Success`, and container `LogMessage`. Verify role names, container
   names or pod labels, severity, W3C identifiers and timestamp units against
   private samples. Missing optional properties yield empty identifiers,
   unknown severity or `unknown` service, never invented identities. Resolve
   unclassified traffic and collisions before enabling. Scope to an approved
   environment: equal service names in one source share an alert dimension.
   Do not put PII, tokens or request payloads in service names. Review and
   redact bodies **upstream** before granting app or agent access.

## 3. Render, validate and deploy the production collectors

The demo configurations admit only synthetic producers and rewrite demo
data. They are **not** production inputs: the infrastructure driver, Terraform
and the AKS chart refuse them. They remain the pinned, tested base for the
[profile renderer](../scripts/render-collector-profile.py), which keeps their
receivers, self-monitoring and exporters (managed identity on Container Apps,
workload identity on AKS) and replaces only demo admission, transformation,
sizing and batching. Never edit a rendered profile by hand.

1. **Policy.** Copy the [example policy](../collector/production-policy.example.json)
   to `collector-policy.local.json` in the private deployment folder outside
   the checkout. List each approved `service.name` and the single approved
   `deployment.environment.name`; the placeholder is rejected. Review it with
   the data owner.

   | Control | Production default |
   | --- | --- |
   | Admission | Export only listed services in the approved environment. Drop records with any `demo.synthetic` attribute, missing service or environment, and OTLP metrics named `otelcol_*`. Drops still return OTLP success, so verify arrival. Not authentication: network and identity controls remain required. |
   | Attributes | Allowlisted keys only: service name/namespace/version/instance, environment and, on AKS, the stamped `k8s.cluster.name` plus Kubernetes workload keys. Spans, logs and metrics keep a small HTTP/RPC/database/messaging/error key set. Values are cut to 256 characters; scope attributes are cleared. |
   | Payloads | Log bodies replaced with `[body removed by collector policy]`. Span events and links (including link attributes and link trace state) are removed, status messages and span trace state cleared, and span names stripped of query strings, emails, UUIDs and numeric path segments. Trace and span IDs are preserved. |
   | Opt-ins | Up to 32 extra keys per signal. Keys that commonly carry identities, secrets, payloads, URLs, headers, statements or messages are refused. `"log_body": "mask"` keeps string bodies with best-effort masking of JWTs, bearer/basic values, key=value credentials, emails, query strings, IPv4 addresses and long numbers, truncated to 2,048 characters; structured bodies are replaced. |

   Masking is not data-loss prevention. Keep sensitive data out of allowlisted
   attribute values and signal names upstream. Both body modes strip links
   using the pinned collector's typed link setter. A post-transform filter
   drops spans that still have links or trace state. Re-run the linked-span
   smoke test before any collector upgrade: the original span must arrive
   with its IDs intact and no link data.
2. **Render** both platforms and record each printed SHA-256 with the review:

   ```powershell
   $private = '<absolute private deployment folder>'
   python scripts\render-collector-profile.py --platform container-apps --policy "$private\collector-policy.local.json" --output "$private\collector-container-apps.local.yaml"
   python scripts\render-collector-profile.py --platform aks --policy "$private\collector-policy.local.json" --output "$private\collector-aks.local.yaml"
   ```

   The renderer refuses changed bases rather than guessing. Re-render after
   any policy or base change.
3. **Validate offline** with the pinned binary (or the same image in Docker),
   using placeholder endpoints. Then run the offline tests and production
   smoke from step 1. They never contact Azure.

   ```powershell
   $env:KUSTO_CLUSTER_URI = 'https://example.kusto.fabric.microsoft.com'; $env:KUSTO_DATABASE = 'AIops'
   $env:AZURE_CLIENT_ID = '00000000-0000-0000-0000-000000000000'; $env:K8S_CLUSTER_NAME = 'validate'
   & $env:OTELCOL_BIN validate --config="file:$private\collector-container-apps.local.yaml"
   & $env:OTELCOL_BIN validate --config="file:$private\collector-aks.local.yaml"
   ```
4. **Container Apps.** After validating and approving the rendered output,
   add these fields to the [private infrastructure settings](aiops-infrastructure.md#2-prepare-private-settings-and-separate-remote-state),
   using absolute paths outside the checkout:

   | Setting | Approved value |
   | --- | --- |
   | `collector_policy_path` | The reviewed `collector-policy.local.json` used for rendering |
   | `collector_config_path` | The unmodified `collector-container-apps.local.yaml` |
   | `collector_config_sha256` | The 64 lowercase hex digits after `output sha256:` from the `container-apps` render, not a header hash or the AKS digest |

   ```powershell
   python -B scripts\aiops-infra.py preview --settings "$private\production.local.json"
   ```

   This offline check and both runtime phases compare the YAML byte for byte
   with a fresh render from the policy and verify the digest. Keep UTF-8 with
   LF endings. Follow [runtime planning](aiops-infrastructure.md#5-plan-and-approve-both-runtimes)
   after verifying the ingestion grant. The driver checks the single planned
   `collector` container's actual `OTEL_CONFIG` against the approved digest
   at plan review and before apply. Review the saved plan privately; never
   log it. Only the separately approved **plan** SHA-256 goes in
   `--reviewed-sha256`. Re-render, revalidate and reapprove before replanning
   after a policy, renderer or base change. The app runs two internal replicas;
   producers send only from the same environment over internal HTTPS.
5. **AKS collector only.** After the runtime apply, from the approved runner
   with Entra kubeconfig access, install the [collector-only chart](../k8s/aiops-collector/).
   It deploys no apps, load generator, browser simulation or traffic. Read
   the non-secret identity values from the production state with the same
   private Terraform data folder, review, then install:

   ```powershell
   kubectl apply -f k8s\aiops-namespace.yaml
   $env:TF_DATA_DIR = "$private\.terraform"
   terraform -chdir=infra\terraform output -raw aiops_collector_helm_values > "$private\aiops-collector.local.yaml"
   $chart = @('k8s/aiops-collector', '--namespace', 'aiops', '--values', "$private/aiops-collector.local.yaml",
       '--set-file', "collectorConfig=$($private -replace '\\','/')/collector-aks.local.yaml", '--set', 'producerNamespaces={<approved namespace>}')
   helm lint --strict @chart
   helm template aiops-collector @chart
   helm upgrade --install aiops-collector @chart
   ```

   Helm `--set-file` needs forward slashes on Windows. The values carry
   `system:serviceaccount:aiops:otel-collector`, the subject the production
   federated credential trusts; the chart refuses any other namespace or
   service account, a demo or Container Apps profile, an unpinned image and
   fewer than two replicas. It creates an annotated service account without
   Kubernetes API permissions or token automount, two replicas spread across
   nodes and zones, a disruption budget, restricted pod security and a
   ClusterIP service on 4318 only. Network policies deny everything except
   OTLP from the listed producer namespaces, DNS, and outbound HTTPS (not
   instance metadata). Producers send to `http://otel-collector.aiops.svc.cluster.local:4318`;
   restrict their egress too. Only administrators may create pods in `aiops`:
   any pod using that service account can ingest as the collector identity.
   A private cluster may need the pinned image imported into an approved
   registry, set via `image` with a digest.
6. **Verify** rollout and readiness of both replicas, logs free of token or
   ingestion errors, approved producers in `OTEL*` tables and no rows for
   unlisted or demo-marked producers.

`prometheus/self` scrapes only `127.0.0.1:8888` every 30 seconds. The
allowlist retains uptime, exporter queue size/capacity, send/enqueue failures
and receiver refusals. The dedicated `metrics/self` pipeline drops its own
receiver/exporter series, strips unrelated labels, tags the platform and uses
its own bounded queue and exporter. The production admission filter drops
OTLP metrics named `otelcol_*`, so producers cannot impersonate collector
health. The two exporters share credentials and the destination: use the
independent fault path below even when collector dashboards look healthy.

```kusto
OTELMetrics
| where Timestamp > ago(10m) and isnotempty(ResourceAttributes['aiops.collector'])
| summarize Last=max(Timestamp), Samples=count(), Instances=dcount(tostring(MetricAttributes['service.instance.id']))
    by Platform=tostring(ResourceAttributes['aiops.collector']), MetricName, Signal=tostring(MetricAttributes['data_type'])
```

Expect both `container-apps` and `aks`, uptime and all three queues even
without producer traffic, and two instances per platform. Verify that no
self-exporter series re-enter the pipeline. Heartbeat is evaluated per
platform, so one lost replica does not stop it: alert on replica availability
separately (section 5). A stopped collector and a broken export route both
stop its heartbeat; use platform logs to distinguish them.

## 4. Install KQL, pin the inventory, then opt in the app

Run the live, read-only preflight before applying the KQL. It checks the
OpenTelemetry tables and the required columns of each registered mirror,
returning only counts of up to one row per source. Unregistered mirrors and
empty sources do not block installation. A failed inventory or read does.
This is not a freshness check.

```powershell
python scripts\deploy-aiops-monitoring.py @target --preflight monitoring
python scripts\deploy-aiops-monitoring.py @target --apply --install-kql
```

This applies [ordered KQL commands](../fabric/aiops-monitoring.kql), not
the entire database definition, then probes all four query families. Changes
are not transactional. Fix a rejected command and rerun. `AiopsExpected`
is preserved by `.create-merge`. In a private administration session review
the candidate inventory:

```kusto
AiopsFreshness(now()) | where Service !in ('*','unknown') | distinct Source, Service
```

Pin approved **continuous** pairs in `AiopsExpected(Source:string,Service:string)`
using a reviewed `.set-or-replace AiopsExpected <| datatable(Source:string,Service:string)[...]`
with the entire authoritative inventory. Include absent services and remove
retired ones deliberately. Do not pin finite jobs. Source sentinels (`*`)
and automatically observed pairs from the past day supplement this table;
without pins a disappeared service ages out after a day. All six sources
remain in the inventory. Unregistered mirrors report `no-data`, which can
notify on every poll; review source coverage before enabling delivery.
Production collectors drop demo-marked records at admission.
In a shared demo database, finite `demo.synthetic=true`, environment `demo`,
non-AKS events are excluded from operational evaluation, not the continuous
AKS demo. Map any additional scheduled jobs explicitly before adoption.

Verify `AiopsLogs(15m)` and `AiopsRequests(15m)` in the target database.
Both expose `Timestamp`, `Source`, `Service`, `TraceID`, `SpanID`; logs add
`SeverityNumber`, `Body`, requests add `DurationMs`, `Failed`. Trace levels
0-4 map to 5/9/13/17/21. Check both inputs in the **same database**:

```kusto
AiopsFreshness(now())
| where Service == '*'
| project Source, LastSeen, State
| order by Source asc
```

```kusto
AiopsRequestSources(1h)
| where not(Finite)
| summarize Requests=count(), Latest=max(Timestamp) by Source, Service
```

RTI AIOps **Telemetry** combines the Azure Monitor mirror and OpenTelemetry
in one source breakdown and filterable UTC timeline. **Overview** shares the
same full-window counts. The timeline is a sample, not the source of totals.

- **Requests:** `AiopsRequestSources` retains one observation per source and
  trace/span pair for service summaries. Both copies may appear in the timeline.
  The counted requests, failures, trace detail and monitor history use
  `AiopsRequests`, which prefers the OTEL server span over its `AppRequests`
  copy. Siblings with distinct spans and requests without usable IDs remain
  separate. Check ID overlap, service mapping, sampling and clock skew.
- **Logs:** `AiopsLogs` counts records from `OTELLogs`, `AppTraces` and
  `ContainerLogV2`. Severity 17 or higher counts as an error or fatal log.
  Unknown severities are reported separately.
- **Metrics:** count workload `OTELMetrics` records before one-minute grouping
  and records in registered `AzureMetrics`, `InsightsMetrics` and `AppMetrics`.
  The latest mirrored samples show `Total`, `Val` and `Sum`, respectively.
  These values are not added together. A failed metric read limits coverage;
  an unrelated external table failure does not invalidate metric counts.

Log and metric records are counted independently across inputs. Rates describe
observations, not extrapolated traffic. Check the synthetic request count
before interpreting traffic as production activity.

With `ENABLE_APPS=true`, setup installs the functions and configures RTI AIOps
for `combined` inputs even if Activator or catalog deployment is disabled.
The functions require OpenTelemetry and use [fuzzy union source resolution](https://learn.microsoft.com/en-us/kusto/query/union-operator?view=microsoft-fabric)
for the three optional monitoring inputs. Each joins the next query once
registered, without reinstalling KQL. Disabling catalog sync does not exclude existing tables.
After [syncing new tables](deployment.md#use-the-existing-eventhouse), repeat
the preflight and verify access as each reader.

The live inventory recognizes native KQL shortcuts with database-local
`Tables/<name>` paths and external Delta registrations using OneLake table
paths with impersonation. The app reuses normalized samples and reads up to
two recent `TimeGenerated` rows from other tables. Unmapped samples appear as
**External Delta** and do not change counts or alerts. Missing registrations,
failed reads and empty windows are distinct. A name match alone does not prove
catalog origin or acceleration. **Refresh telemetry** rereads Eventhouse; it
does not sync the catalog. Use [Settings > Troubleshooting](mock-apps.md#troubleshoot-the-azure-monitor-mirror)
to check catalog and per-table status separately.

For [standalone deployment](mock-apps.md#rti-aiops-real-user-roster), set
`VITE_AIOPS_SOURCES=combined` alongside the public Entra/Kusto settings.
For a local loopback API set the same variable on its Node process.
Rebuild/restart and reconnect. Snapshot export is not a mirror export.
The [shared queries](../apps/telemetry/query-bundle.mjs)
load multi-day 5-minute request history, correlated request and log evidence,
additional OTEL spans and workload metrics. Collector internals are not
business metrics. Detail samples are capped; use KQL for full investigations.
The bundle marks missing signals `no-data`; a failed or partial core telemetry
query rejects the refresh. A stale prior bundle or labeled snapshot is **not** a new
successful observation.

### Combine telemetry with business data

The [Microsoft tutorial](https://learn.microsoft.com/en-us/fabric/mirroring/catalog-mirroring/azure-monitor-tutorial#combine-telemetry-with-business-data)
uses an illustrative business table. Setup does not create that table or
assume a request ID is a business key. First confirm the business outcome
and an authorized dataset queryable from this database. Inspect the actual
schemas and dynamic properties, check freshness and overlapping UTC ranges,
and verify that the proposed key has nonzero matches and the expected
cardinality. Multiple requests per business record can inflate totals.
Use `AiopsRequests` for deduplicated request counts, or
`external_table('AppRequests')` when the confirmed key is in its original
properties. A shared time window alone does not establish causation.

## 5. Validate thresholds and the independent fault path

Inspect `AiopsFreshness(now())`, `AiopsPerformance(now())`,
`AiopsLogErrors(now())` and `AiopsCollector(now())`. Each scheduled source
evaluates every 5 minutes at the end of its UTC interval with a 2-minute
ingestion allowance. Adjust thresholds in KQL after measuring real delay,
volume and quiet periods. An event rule evaluates each row, not one shared
threshold transition across services.

| Signal | Initial behavior |
| --- | --- |
| Workload freshness per source and service | OTEL logs/traces/metrics stale at 5 min, stopped at 15; mirrored traces/requests/container logs stale at 15, stopped at 45. No observation in discovery range: `no-data`, null age. |
| Requests | Per source/service, raw 15-minute window, at least 40 requests: failed percentage >=5 or Kusto `percentile(DurationMs,95)` >=1000 ms. Approximate percentile of individual durations, never an average of bucket p95s. Below 40: `low-volume`, not a healthy decision. |
| Logs | At least 10 severity >=17 events per source/service in 15 min. All severities unknown: `invalid-data`. |
| Collector heartbeat | Stale at 3 min, stopped at 10; absent for the full 1-hour scan: `no-data`. Not proof of process death. |
| Export pressure/loss | Peak queue occupancy >=80% per channel over 3 min; missing size/capacity is `no-data`. Send-failure counters first appear after traffic. A counter seen within the hour on an active process but missing for 5 min yields `no-data`. Positive send-failure, enqueue-failure or refusal increments over 5 min trigger independently, split by metric and process before summing. A reset starts a new baseline; send retries are not necessarily lost records. |

`breach`, `stale`, `stopped`, `invalid-data` and `no-data` notify each poll
while present. Missing requests yield null values rather than a zero error
rate or latency. Freshness covers vanished pairs even when performance has
no current rows. Measure fan-out and apply approved downstream incident
deduplication keyed by source/service/signal; resolve after verified recovery.

**Required independent watchdog:** a failed KQL query cannot emit its own
failure row. Schedule this **read-only** command every five minutes outside
Fabric and the monitored collectors, with an isolated Azure CLI managed
identity session, `KUSTO_CLUSTER_URI` and a four-minute job timeout:

```powershell
python scripts\deploy-aiops-monitoring.py @target --watch
```

It executes the same four queries independently, rejects HTTP errors,
incomplete Kusto v2 frames, unexpected schemas and absent status rows, prints
`AIOPS_QUERY_ERROR` with the failing family and exits nonzero. A successful
empty data window produces explicit status rows and `AIOPS_QUERY_OK`.
Forward stdout and job status to a separate monitoring workspace, **not**
through these exporters. For a scheduled Container Apps job, enable console
and system logs and create an Azure Monitor scheduled log alert (5-minute
frequency, 15-minute lookback, result count >0) to an independently tested
operations action group. Example for [resource-specific console logs](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/containerappconsolelogs):

```kusto
ContainerAppConsoleLogs
| where TimeGenerated > ago(15m) and JobName startswith '<watchdog-job>'
| summarize Failures=countif(Log startswith 'AIOPS_QUERY_ERROR'),
    Completed=countif(Log startswith 'AIOPS_WATCH_OK')
| where Failures > 0 or Completed == 0
```

Map the actual job/stream fields before enabling. Also alarm on failed job
executions, Container Apps replica loss/restarts, AKS unavailable replicas,
collector exporter errors and Fabric Monitoring Hub **Activator** query or
action failures. The probe's identity can succeed while the rule owner's
connection fails. Check capacity, owner credentials, external-table access,
schema drift, throttling and ingestion errors; never substitute zero. In an
isolated target test denied reads, a stopped scheduler, a stopped collector
and a healthy empty table separately. Verify out-of-band receipt even during
Fabric unavailability. Do not enable production until this routing is proven.

## 6. Stage stopped rules, test delivery, then enable

Supply comma-separated approved Teams user addresses and email addresses via
private process settings `AIOPS_TEAMS`, `AIOPS_EMAIL`, `AIOPS_TEST_TEAMS` and
`AIOPS_TEST_EMAIL`. The test destinations must not overlap either production
list. Check group membership and forwarding manually. Never put these values
in Vite, the repository, arguments or logs. Restrict access to Fabric
definitions, which necessarily contain the recipients.

1. `python scripts\deploy-aiops-monitoring.py @target --apply` probes queries
   and creates or reconciles **stopped** rules. Review the database binding,
   schedule, ownership, per-event fields and both actions for each family.
   The [adapter](../scripts/monitoring-reflex.mjs) reuses the shared
   [Activator builder](../apps/oncall/src/activator.ts) and emits
   [ReflexEntities.json](https://learn.microsoft.com/en-us/rest/api/fabric/articles/item-management/definitions/reflex-definition)
   with the [Fabric KQL database binding](https://github.com/microsoft/skills-for-fabric/blob/main/plugins/fabric-skills/skills/activator-authoring-cli/references/kql-source.md).
   It never imports demo paging placeholders. Existing unmanaged items or
   wrong database bindings are rejected. Keep these two items script-owned.

   Fabric can return `runSettings.isStopped: false` on a KQL source even when
   the field was omitted. Setup treats these as equivalent. It checks each
   rule's `settings.shouldRun` separately. A missing or non-boolean value blocks
   setup with `Rule state unverified`. If verification fails,
   inspect the saved rules and [stop any unexpected running rules](#7-cost-and-rollback).
   Retry with the same target and approved contacts to reuse a matching stopped
   item without rewriting it.
2. **Sends test notifications only with explicit approval:**
   `python scripts\deploy-aiops-monitoring.py @target --apply --test-delivery`.
   A separate canary item prints a synthetic event due in ten minutes,
   eligible in one advancing interval only and expiring 20 minutes after due.
   No telemetry is written. Inspect run/action history, confirm actual receipt
   in both test destinations and record UTC delivery times privately. An API
   success or queued action is not a receipt.
3. `python scripts\deploy-aiops-monitoring.py @target --apply --verify-delivery`
   prompts without echo for the two independent codes from the messages and
   stops the canary. This is operator-assisted verification, not a mailbox
   API. Do not read codes from the definition. Missing, mismatched or expired
   receipts block promotion. On failure use `--apply --stop-test` and check
   tenant policy, permissions, throttling, quarantine and delivery history.
4. **Production delivery gate:** after separate approval, run
   `python scripts\deploy-aiops-monitoring.py @target --apply --enable`.
   Re-enter both codes within one hour of the due time. Only the reviewed
   stopped definition and matching production contacts can be started.
   Check persisted `shouldRun`, next evaluation and action history in Fabric.
   Test destinations validate the delivery mechanism, not production mailbox
   routing. Do not send an unapproved production test.

## 7. Cost and rollback

Budget for two always-on collector replicas per platform and their
continuous self-metrics even without producer traffic, managed
streaming overhead, hot Delta indexes, mirror/Log Analytics retention,
Activator evaluation and action quotas, external watchdog compute and log
alerts. Four queries every five minutes plus the watchdog mean 2,304
executions/day before app polling, detail/history, retries or canaries.
Measure scan volume, especially 24-hour inventory and seven-day history;
right-size before increasing service cardinality. Pausing capacity stops
evaluation, not the Azure resources.

Stop production with `--apply --disable` and the test with `--apply --stop-test`
using the same target. Verify both stopped; if APIs fail, stop them in
Activator and check for already queued actions. Revert the app to `otel`,
restore prior collector revisions (`helm rollback aiops-collector <revision> --namespace aiops`
or `helm uninstall`, and a reviewed runtime plan with the previous rendered
Container Apps profile) and prior function definitions in dependency
order. Remove only dedicated items, inventory, acceleration and shortcuts after
checking app and agent dependencies. Do not delete shared mirrors, workspaces
or raw telemetry. Retain external monitoring until rollback is verified.
