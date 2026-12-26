# Extending the sample

Start with one workload and an explicit signal contract. Replace the synthetic
producer after proving the complete ingestion and query path in your tenant.

## Introduce a workload

1. Instrument the workload with its supported OpenTelemetry SDK or agent. Set
   stable service, version, and environment resource attributes and propagate
   W3C trace context between components.
2. Decide how the workload reaches a trusted collector. The current ingress
   accepts callers from one Container Apps environment. Workloads elsewhere
   require a deliberate network and authentication design.
3. Replace the demo filter and attribute policy with reviewed workload-specific
   controls. The default filter intentionally drops non-demo signals. For the
   RTI AIOps profile, [render](../scripts/render-collector-profile.py) the
   production collector from a private service allowlist instead of editing the
   demo files; see [monitoring step 3](aiops-monitoring.md#3-render-validate-and-deploy-the-production-collectors).
4. Keep trace/request identifiers in detail records. Use bounded dimensions for
   metrics and recurring aggregate queries.
5. Add or version the KQL views and functions for your actual questions. Confirm
   counter temporality, histogram handling, error definitions, time grains, and
   query performance. The sample demonstrates scalar gauge and delta-counter
   points; it is not a full metrics semantic model.
6. Validate failure behavior as well as successful ingestion before operational
   adoption. Decide acceptable data loss, buffering, retention, and recovery.

## Existing telemetry inputs for RTI AIOps

For the optional combined source profile, follow [Eventhouse monitoring and
Fabric Activator](aiops-monitoring.md). It adds Mirror Azure Monitor
`AppTraces`, `AppRequests` and `ContainerLogV2`, normalized evidence and
request history, and a separate collector self-metrics path. Standalone builds
default to OTEL-only. [Main setup](deployment.md#integration-stages) publishes
RTI AIOps with OpenTelemetry and any registered mirrors. The operational
rules run in Fabric, not in the browser.

The standalone [`rti-aiops`](../apps/rti-aiops/) app uses the existing ingestion
path rather than introducing a second producer or query identity:

| Input | Contract and use |
| --- | --- |
| `OTELTraces` | Server spans with `StartTime`, `EndTime`, `SpanStatus`, stable `ResourceAttributes['service.name']`, and W3C trace/span IDs. Seven days of five-minute server-span history drive error-rate, p95-latency, request-rate, and missing-data monitors. |
| `OTELLogs` | `Timestamp`, severity, body, service attributes, and trace/span IDs provide bounded page evidence. Matching trace IDs correlate logs across service boundaries. |
| `OTELMetrics` | Timestamped scalar metric values, names, types, units, and bounded service dimensions provide supporting page evidence. The UI labels the latest sampled point; it does not treat arbitrary metrics as counters or histogram distributions. |
| `AzureMetrics`, `InsightsMetrics`, `AppMetrics` | Registered mirror tables contribute full-window record counts and their latest sample to the [combined Telemetry view](mock-apps.md#rti-aiops-real-user-roster), not to alert thresholds. |
| `OnCallRoster` | Signed-in Entra users, independently registered from telemetry. See [real-user roster setup](mock-apps.md#rti-aiops-real-user-roster). |
| `OnCallTeams` | Persisted team configuration and real roster membership, maintained through **Teams > Set up teams**. This does not deploy flows or assign shifts. |
| `OnCallEscalationPolicies` | Persisted policies and ordered escalation steps, maintained through **Escalations > Create / edit policies**. External escalation execution remains simulated. |
| `OnCallSchedules` | Saved schedule definitions, ordered rotation layers and explicitly assigned real roster members/overrides, maintained through **Schedules > Create / edit schedules**. Shift previews are computed locally; this does not materialize `OnCallShifts` or deploy notification flows. |
| `OnCallPages`, `OnCallPageEvents` | Shared page history and recorded actions drive on-call Analytics independently of measured server spans. |

The overview exposes input counts and the query refresh time. Each page exposes
bounded trace, log, and metric samples from the loaded 60-minute detail window,
including five minutes before the alert. Older alerts may have no detail in
that window; an empty sample is not a healthy signal. Telemetry queries remain
read-only, and query failures remain visible rather than becoming successful
zero-valued results. Snapshot-only operation cannot enable a real-user roster.

The built-in services, thresholds and simulated routing remain sample
configuration; standalone teams, policies and schedule definitions come from
`OnCallTeams`, `OnCallEscalationPolicies` and `OnCallSchedules`.
Before adding another workload, update the service/routing
contract and validate its data semantics as described above. Registering a
person does not enroll them in a team or shift, deploy a paging flow, or
verify notification delivery.

## Add capabilities when the scenario needs them

| Need | Potential next step |
| --- | --- |
| Existing Azure resource diagnostics | Evaluate Event Hubs/Eventstream or other supported connectors separately from the OTLP path. |
| Buffered telemetry handoff | Use the [buffered architecture guide](buffered-architecture.md) and optional Event Hubs Bicep/Terraform foundation; complete the additional Kafka/Eventstream/projection profile separately. |
| Higher-volume recurring queries | Measure materialized-view cardinality and cost; choose appropriate partitioning, cache, and retention. |
| Alerting | Stage [Fabric Activator monitoring](aiops-monitoring.md), verify the independent watchdog and test both delivery channels before enabling. |
| Detailed trace visualization | Add a trace waterfall or service-dependency view while preserving trace correlation. |
| Multi-team use | Define dedicated workspaces/databases and deployment identities, data access boundaries, and query governance. |
| Repeated deployments | Add environment-specific CI with workload federation and explicit deployment gates. Current CI validates without Azure credentials. |
| Production resilience | Review durable buffering, resource redundancy, network isolation, collector self-monitoring, and tested recovery. |

Microsoft Fabric also supports other data and reporting experiences. They can be
introduced after the initial telemetry path is understood; they are not implicit
parts of this deployment.
