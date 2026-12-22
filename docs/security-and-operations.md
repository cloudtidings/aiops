# Security and operations

## Identity and network boundaries

The cloud collector uses its user-assigned managed identity and a database
Ingestor grant. Managed Grafana uses a different system-assigned identity that
only needs Viewer access to the dedicated Fabric workspace. If bootstrap warns
about a broader existing role, review it: bootstrap does not reduce access.
A Grafana administrator role
controls dashboard administration; it does not replace Fabric permissions.
No application secret, service-principal password, or Grafana API key is needed
for the primary cloud path.

The OTLP ingress is reachable only from the same Container Apps environment.
The synthetic job calls its HTTPS FQDN, which forwards to receiver port 4318.
This internal application ingress is not VNet isolation. Fabric and Grafana use
their service endpoints, and Grafana's public endpoint uses Entra authentication.
Restrict who can deploy code into the collector's environment: the baseline has
no per-producer authentication inside that trusted boundary.

The optional [AKS demo](aks-demo.md) adds a federated credential to the same
collector identity. It trusts one service account in one namespace on one
cluster's OIDC issuer. Anyone who can run pods as that service account can ingest
data, so restrict who can deploy into that namespace.

For a workload that needs a private network, design Container Apps VNet
integration, outbound access, name resolution, and supported Fabric/Grafana private
connectivity together. Those are additional infrastructure decisions, not settings
already delivered by this sample.

## Data handling

The producer emits only fabricated data. The collector requires `demo.synthetic`
and fixed demo span/metric names, keeps a short list of resource and record
attributes, replaces log bodies, clears span status messages, and drops span
events. The marker is a selector, not authentication. Allowed attribute values,
links, scope metadata, and other fields can still carry sensitive content if a
different producer is connected. Define and verify a workload-specific data
contract before accepting real traffic.

[AKS Container Insights](deployment.md#aks-provisioning) sends eligible container
stdout and stderr across namespaces to `ContainerLogV2` in Log Analytics. This
path bypasses the OpenTelemetry collector's synthetic filter and redaction.
Review what workloads log before enabling collection or mirroring the workspace.

Keep credentials and environment output outside the repository. Private parameter,
generated JSON, and generated Helm values files use `*.local.bicepparam`,
`*.local.json`, and `*.local.yaml`, which are ignored. Do not upload actual telemetry, portal exports, deployment output, or
tokens as an issue attachment or test fixture.

## Reliability and troubleshooting

| Symptom | Check first |
| --- | --- |
| Job cannot reach collector | Same Container Apps environment, collector readiness, internal HTTPS FQDN, and no `:4318` suffix on that FQDN. |
| Collector cannot export | Active Fabric capacity, query URI instead of ingestion URI, UAMI client ID, database ingestor grant, and identity propagation. |
| OTLP succeeds but tables are empty | Exporter diagnostics and ingestion failures; an acknowledgement is not end-to-end ingestion proof. Managed streaming can fall back to queued ingestion. |
| Raw rows exist but summary is unexpected | Root-span filter, time range, matching service/environment, materialized-view health, and whether the view was created before the data arrived. |
| Grafana query fails | Data source query URI, database name, managed identity Viewer grant, imported data source selection, and exact query error. |
| Charts stop after a minute | The producer is a finite manual job. Check execution status, then start another run if needed. |

The collector has one warm replica, memory limits, batching, retries, and a bounded
**in-memory** sending queue. Restarting the replica loses queued records. An outage
that exceeds the retry window or queue capacity can drop telemetry. The sample
does not implement durable buffering, exactly-once delivery, multi-region recovery,
or end-to-end availability guarantees.

Use Container Apps platform/console logs and AKS replica health to investigate
the pipeline itself. Do not enable debug payload logging for real data. Both
collectors scrape their own loopback-only metrics even when producers are
idle. Their separate exporter still depends on the same Eventhouse. Follow
[Fabric Activator monitoring](aiops-monitoring.md) to install freshness,
pressure and failure rules, configure an independent watchdog and verify
isolated Teams/email receipts. No public metrics ingress is needed.

The production renderer keeps the demo bases' receivers, self-monitoring and
exporters but replaces demo admission with an approved `service.name` and
environment allowlist. It drops demo-marked and unlisted producers, keeps only
allowlisted attribute keys and removes log bodies by default. Both body modes
strip span events, links, trace state and status messages. Any span with
residual links or trace state is dropped before export. Optional body masking
is best-effort, not data-loss prevention; allowlisted values are not inspected. On
AKS, the [collector-only chart](../k8s/aiops-collector/) runs two replicas
with workload identity in the restricted `aiops` namespace, no Kubernetes API
permissions and default-deny network policies.

Mirrored logs can contain real data outside the synthetic transform. Review
source minimization, reader and rule-owner access, alert dimensions and
retention before combining them. Never publish combined evidence as a static
snapshot. Keep routing addresses private; restrict definition exports and
do not treat a successful API response as proof of delivery.

## Cost and lifecycle

The foundation Bicep template defaults billable switches to false. The
[setup script](deployment.md#integration-stages) enables billable stages by
default. Costs continue outside a presentation:

| Resource | Main cost drivers | Control |
| --- | --- | --- |
| Fabric capacity | SKU, active time, and workload demand. | Reuse an appropriate active capacity or explicitly create one; pause a dedicated demo capacity after use. |
| Eventhouse | Ingestion, query/materialization workload, and retained data. | Bounded producer; 7-day raw retention; view retention follows the Eventhouse default; minimum-consumption setting starts at zero. |
| Container Apps | One warm collector replica and manual job executions. | No scheduled producer; remove idle demo runtime when finished. |
| Managed Grafana | Standard instance and applicable service charges. | Remove dedicated demo instances after use; pausing Fabric does not stop Grafana charges. |
| Log Analytics | Platform diagnostics, AKS container logs, optional RUM and retention. | New workspaces use 30-day retention. Set `ENABLE_AKS_CONTAINER_INSIGHTS=false` before provisioning to skip container log ingestion. |
| AKS (optional) | One node VM, Standard load balancer, and public IP while running; continuous Fabric ingestion. | Free control plane; scale the load generator to zero, `az aks stop`, or set `deploy_aks = false`. |

A small starting SKU is not a capacity or performance guarantee. Measure data
volume, ingestion latency, query time, materialization health, and cost before
changing throughput, retention, dimensions, or replica count. Get current regional
estimates from the [Azure pricing calculator](https://azure.microsoft.com/pricing/calculator/).

Changing a Bicep flag to false does not delete an existing resource in an
incremental deployment. Azure resource-group deletion also does not delete a
Fabric workspace. Follow the separate Fabric and Azure cleanup steps in the
[deployment guide](deployment.md), using a dedicated demo scope whose data you can
remove.

Terraform has different lifecycle semantics: disabling an enabled feature flag
plans deletion of its managed resources. Preserve private inputs between stages
and review every plan. Its optional state-storage bootstrap is separately
billable and must outlive the application state it stores. See the
[Terraform lifecycle guidance](terraform-deployment.md#lifecycle-and-cleanup).
