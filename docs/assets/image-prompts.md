# Image generation prompts

The optional buffered figure uses `official/buffered-reference-sheet.png`.

## Synthetic browser RUM architecture

Generated using Azure AI Foundry's `gpt-image-2.5-flare` deployment; the footer
was subsequently corrected locally. No reference images were sent.

```text
Create a polished, very readable enterprise architecture diagram on a clean white background. Use a wide landscape composition with navy text, light Azure-blue grouped panels, a teal Microsoft Fabric panel, restrained color, ample spacing, and clear directional arrows. Use accurate simple neutral vector icons, not invented product logos. This is a technical diagram, not a screenshot. Spell all labels exactly as given below. Avoid decorative charts, invented components, or overlapping text and arrows.

Title: Synthetic browser RUM to Microsoft Fabric

Show this single main data path prominently from left to right, each as a separate labeled box with arrows between boxes:
1. AKS synthetic browser: Chromium simulator and demo storefront with Application Insights JavaScript SDK.
2. Application Insights: browser telemetry over HTTPS.
3. Azure Event Hubs: Azure Monitor diagnostic export.
4. RUM bridge: OpenTelemetry Collector in AKS, reading Event Hubs with Entra workload identity.
5. Fabric Eventhouse: RUMBridgeLogs, then RUMEvents and RUMBrowserEvents KQL functions.
6. Fabric RUM dashboard: sessions, browser performance, errors, funnel and trace correlation.

Underneath, show a distinct, thin secondary path: Demo storefront sends HTTP with W3C trace context to synthetic backend services; backend OpenTelemetry Collector sends backend logs and traces to the same Fabric Eventhouse; the dashboard correlates browser dependencies with backend telemetry by trace ID. Do not depict browser telemetry as passing through the backend collector. A small footnote says: Synthetic data only. No session replay. Activator notifications are not configured. Render the diagram with legible typography and consistent left-to-right data flow.
```

### Style revision

The current image was revised with the GitHub Copilot CLI image-generation tool.
Image 1 was the preceding RUM diagram; Image 2 was `architecture-azure.png` and
served only as a visual reference. The editable Mermaid source remains the
technical source of truth.

```text
Revise the existing Synthetic browser RUM diagram to match the Azure + Fabric
reference's white canvas, bold navy title, pale-blue rounded Azure panels, teal
Fabric panel, compact subcards, consistent arrows and clean technical infographic
style. Keep the existing architecture and labels accurate. Group Application
Insights, Azure Event Hubs and the AKS RUM bridge in Azure panels. Group Fabric
Eventhouse and the Fabric RUM dashboard together inside a Microsoft Fabric panel.
Place the demo storefront, synthetic backend services and backend OpenTelemetry
Collector in an Azure Kubernetes Service (AKS) panel. Keep the main browser path
left-to-right: AKS synthetic browser, Application Insights, Azure Event Hubs,
AKS RUM bridge, Fabric Eventhouse, Fabric RUM dashboard. Keep a distinct lower
backend path from the demo storefront through synthetic backend services and the
backend collector into the same Fabric Eventhouse. Show trace-ID correlation
between backend telemetry and the dashboard without implying that browser
telemetry passes through the backend collector. Preserve the title, exact
component descriptions and footer from the existing diagram. Do not invent
components or claims, and keep all labels readable and inside the image.
```

## Real-user RUM reference architecture

Generated using Azure AI Foundry's `gpt-image-2.5-flare` deployment with
`rum-architecture.png` as the image reference. The customer panel boundary was
extended locally and the backend collector icon was replaced with the official
OpenTelemetry icon from `official/aks-reference-sheet.png`.

```text
Redesign the supplied architecture illustration as a REAL-USER reference
architecture. Use the supplied image as the visual style reference: white canvas,
large dark navy title, light Azure-blue grouped panels with thin vivid-blue
borders, a teal Microsoft Fabric panel, clean nested white component cards,
restrained product-style icons, compact readable typography, and clear blue
directional arrows. Make it polished and easy to understand like a Microsoft
Azure architecture diagram. Wide landscape, generous spacing. This is not a
screenshot.

Title: "Real-user monitoring with Azure + Fabric"
Subtitle: "Browser experience and backend telemetry, correlated in Fabric"

Show actual customers, not simulated activity. On the left place a clearly
separate light-blue group titled "Customer application (any hosting)" with:
- "Real-user browser" with caption "Customer web app + Application Insights JS SDK".
- "Backend services" with caption "Instrumented application".
- "Backend OTel collector" with caption "Logs + traces".
The browser runs the customer web app and its JS SDK. A distinct arrow from the
browser to backend services is labeled "HTTPS + W3C trace context". A backend
services -> Backend OTel collector arrow is labeled "OTLP".

The main browser telemetry path is left to right. Draw a prominent arrow from
the Real-user browser to "Application Insights" labeled "Browser telemetry /
HTTPS". Put Application Insights, "Azure Event Hubs", and "RUM bridge (AKS)"
in a blue group titled "Azure monitoring & ingestion". Application Insights
forwards to Event Hubs via an arrow labeled "Azure Monitor diagnostic export".
Event Hubs goes to the RUM bridge via an arrow labeled "Entra workload identity".
The RUM bridge is an OpenTelemetry Collector in AKS, with caption "Event Hubs
receiver + ADX exporter". AKS is used here for the bridge; do not imply that
the customer application must run in Azure or AKS.

Draw an arrow from RUM bridge to a single "Fabric Eventhouse" card in a teal
group titled "Microsoft Fabric". Label that arrow "ADX exporter". Beneath
Eventhouse write "RUMBridgeLogs + backend logs / traces". Draw an arrow from
Eventhouse to "Fabric RUM dashboard", caption "KQL + trace ID correlation".
The Eventhouse and dashboard are both Fabric items, never Azure items.

Draw a separate arrow from the Backend OTel collector to the SAME Fabric
Eventhouse, routed below the main browser telemetry path and labeled "ADX
exporter". The browser does not send its telemetry through the backend collector.
The dashboard correlates browser dependencies with backend telemetry by trace
ID. Use no other components and no duplicated Eventhouse.

At the bottom in small but readable dark text:
"Reference architecture: adapt the demo queries, dashboard, privacy and recovery for real users."

Do not include the words synthetic, simulator, simulation, demo storefront, test
traffic, or demo backend in the visual. Do not copy the existing demo's labels.
Do not claim session replay or notifications. Do not show Event Hubs before
Application Insights, or place the RUM bridge inside Fabric. Every arrow must
connect the right boxes with exactly one arrowhead. Text must be correct,
legible, unclipped and non-overlapping. Avoid invented logos, invented services,
unrelated dashboards, or decorative filler.
```

### AKS backend revision

This earlier revision was produced using Azure AI Foundry's `gpt-image-2.5-flare`
deployment. The browser-to-Application Insights connector and both
OpenTelemetry icons were corrected locally; the backend collector caption was
updated locally to include metrics.

```text
Simplify and revise the supplied diagram, preserving its clean Azure architecture
visual style: white background, large navy title, light Azure-blue grouped panels
with thin blue outlines, a teal Microsoft Fabric panel, compact white cards,
clear blue arrows and readable labels. Use a wide landscape layout. The diagram
is a reference design, not a screenshot.

Title: "Browser RUM + AKS backend to Fabric"
Subtitle: "Browser experience and backend telemetry, correlated in Fabric"

Show ONE real-user browser on the left, with the short caption "Web app +
Application Insights JS SDK". It has two different flows: (1) browser telemetry
goes by HTTPS to Application Insights, and (2) application requests go to
backend services in AKS using HTTPS and W3C trace context.

Show one group titled "Azure monitoring" containing precisely two cards:
"Application Insights" and "Azure Event Hubs". The arrow Application Insights
to Event Hubs is "Diagnostic export".

Show ONE large group titled "Azure Kubernetes Service (AKS)" containing:
- "Demo backend services" with caption "Represent customer backend".
- "Backend OTel collector" with caption "Logs + traces".
- "RUM bridge" with caption "Event Hubs receiver".
The browser's application-request arrow MUST terminate at the demo backend
services INSIDE the AKS boundary. The arrow from demo backend services to
Backend OTel collector is labeled "OTLP". The arrow from Event Hubs to the
RUM bridge is labeled "Entra workload identity". Both collectors are INSIDE
the same AKS boundary, and App Insights and Event Hubs are OUTSIDE it.

Show one teal group titled "Microsoft Fabric" containing exactly one "Fabric
Eventhouse" card and one "RUM dashboard" card. Draw separate arrows from the
backend collector and the RUM bridge to this SAME Eventhouse; label them
"ADX exporter". Draw Eventhouse -> RUM dashboard with the caption "KQL + trace
ID correlation". The browser's RUM telemetry path is always browser ->
Application Insights -> Event Hubs -> RUM bridge -> Eventhouse -> dashboard;
it never passes through the backend collector. Backend logs and traces follow
backend services -> backend collector -> same Eventhouse. Do not invent a
second Eventhouse or a second AKS cluster.

Use the AKS diagram to represent the demo customer backend, not a simulated
browser. Keep the application hosted on AKS distinct from Azure monitoring
services and from Fabric. No session replay, alerts, charts or extra services.
Use short text and balanced spacing; arrows should not cross labels or unrelated
cards. Use recognizable icons only where appropriate; do not invent logos.

Add a small footer: "Reference design: external browser access to the private
AKS demo needs approved ingress and network policies." All text must be sharp,
correctly spelled, fully inside the image and not overlap.
```

### Browser SDK revision

This revision was produced from the AKS backend revision using Azure AI
Foundry's `gpt-image-2.5-flare` deployment. It shows the Application Insights
JavaScript SDK with the `web-vitals` library. The Application Insights product
name, the official OpenTelemetry icons and the removal of a spurious
collector-to-bridge arrow were corrected locally.

```text
Revise the supplied architecture diagram, keeping its exact visual style, layout,
group panels, icons, arrows and spacing: white background, large navy title, light
Azure-blue grouped panels with thin blue outlines, a teal Microsoft Fabric panel,
compact white cards, clear blue arrows and readable labels. Wide landscape. This is
a reference design, not a screenshot.

Title: "Browser RUM + AKS backend to Fabric"
Subtitle: "Browser SDK and backend OpenTelemetry, correlated in Fabric"

Change ONLY the following; keep every other card, arrow, label and position:

1. The browser card on the far left. Title "Real-user browser". Inside it, show two
   small stacked SDK chips, each a rounded pill with readable text:
   - "Application Insights JS SDK"
   - "web-vitals (LCP · INP · CLS)"
   Keep its two arrows exactly: one to Application Insights labeled
   "Browser telemetry (HTTPS)", and one down to the AKS demo backend labeled
   "Application requests (HTTPS + W3C trace context)".

2. Application Insights card caption: "Managed browser intake".

3. The demo backend card in AKS: title "Demo backend services", caption
   "OpenTelemetry SDK".

4. Backend OTel collector caption: "Metrics · logs · traces".

5. Keep "Azure Event Hubs", "RUM bridge" with caption "Event Hubs receiver", the
   arrow labels "Diagnostic export", "Entra workload identity", "OTLP",
   "ADX exporter" (twice), "Fabric Eventhouse", "RUM dashboard" and
   "KQL + trace ID correlation" unchanged.

The browser RUM path is always: browser -> Application Insights -> Event Hubs ->
RUM bridge -> Eventhouse -> dashboard. Backend telemetry is: demo backend services
-> backend OTel collector -> the same Eventhouse. Never draw browser telemetry
passing through the backend collector. Exactly one Eventhouse, one AKS panel.

Footer, small, bottom right: "Reference design: external browser access to the
private AKS demo needs approved ingress and network policies."

All text must be sharp, correctly spelled, fully inside its card and must not
overlap arrows or other text. Do not invent logos, services, charts or session
replay.
```

### Previous: monitoring solution grouping revision

This previous image was revised from the browser SDK revision using Azure AI
Foundry's `gpt-image-2.5-flare` deployment (images edit API). It groups Azure
Monitor (Application Insights and Event Hubs) and Microsoft Fabric in one
monitoring-solution panel and marks AKS as a simulated customer environment.
Local corrections: the browser-telemetry arrow now ends on Application Insights,
the outer ADX exporter path starts at the backend collector instead of the RUM
bridge, and the collector icons use the official OpenTelemetry icon.

```text
Revise the supplied architecture diagram, keeping its visual style, icons, card designs,
arrow style and readable labels: white background, large navy title, light Azure-blue
grouped panels with thin blue outlines, compact white cards, clear blue arrows. Wide
landscape. This is a reference design, not a screenshot.

Title: "Browser RUM + AKS backend to Fabric"
Subtitle: "Monitoring solution: Azure Monitor + Microsoft Fabric"

Regroup the panels as follows:

1. ONE large outer panel on the right/top titled "Monitoring solution" with a small
   caption "Azure Monitor + Microsoft Fabric". Inside it, two side-by-side sub-panels:
   - "Azure Monitor" sub-panel (Azure logo) containing the "Application Insights" card
     (caption "Managed browser intake") and the "Azure Event Hubs" card, joined by the
     arrow "Diagnostic export".
   - "Microsoft Fabric" sub-panel (teal, Fabric logo) containing "Fabric Eventhouse" and
     "RUM dashboard", joined by the arrow "KQL + trace ID correlation".

2. A separate panel at the bottom-left, drawn with a DASHED gray-blue outline, titled
   "Simulated customer environment" with a second line "Azure Kubernetes Service (AKS)"
   and the AKS logo. Inside it: "Demo backend services" (caption "OpenTelemetry SDK"),
   "Backend OTel collector" (caption "Metrics · logs · traces") and "RUM bridge"
   (caption "Event Hubs receiver").

3. "Real-user browser" card on the far left with two pill chips:
   "Application Insights JS SDK" and "web-vitals (LCP · INP · CLS)".

Arrows (exactly these, no others):
- browser -> Application Insights: "Browser telemetry (HTTPS)"
- browser -> Demo backend services: "Application requests (HTTPS + W3C trace context)"
- Application Insights -> Azure Event Hubs: "Diagnostic export"
- Azure Event Hubs -> RUM bridge: "Entra workload identity"
- RUM bridge -> Fabric Eventhouse: "ADX exporter"
- Demo backend services -> Backend OTel collector: "OTLP"
- Backend OTel collector -> Fabric Eventhouse: "ADX exporter"
- Fabric Eventhouse -> RUM dashboard: "KQL + trace ID correlation"
Never draw an arrow between the backend collector and the RUM bridge. Exactly one
Eventhouse.

Footer, small, bottom right: "Reference design: AKS simulates the customer backend.
External browser access needs approved ingress and network policies."

All text must be sharp, correctly spelled, fully inside its card and not overlap arrows
or other text. Do not invent logos, services, charts or session replay.
```

### Mirror Azure Monitor shortcut revision

The current image was edited from the previous grouping revision using Azure AI
Foundry's `gpt-image-2.5-flare` deployment (images edit API). It removes Event
Hubs and the AKS RUM bridge from the real-user reference path. The Fabric Mirror
Azure Monitor item exposes workspace data through a OneLake shortcut in the same
Eventhouse used for backend telemetry. Text labels and the collector icon (the
official OpenTelemetry icon from `official/aks-reference-sheet.png`) were
corrected locally.

```text
Revise the supplied RUM architecture diagram, preserving the established
Microsoft Azure/Fabric illustration style: white canvas, bold navy title, light
Azure-blue solution panels with thin vivid-blue borders, teal Microsoft Fabric
area, compact white cards, clear readable labels and arrows. Wide landscape.

Title: "Browser RUM with Azure Monitor and Fabric"
Subtitle: "Managed browser intake, direct Azure Monitor mirroring, and AKS backend telemetry"

The whole diagram describes one monitoring solution. Put Azure Monitor and
Microsoft Fabric together inside one large outer panel titled:
"Monitoring solution · Azure Monitor + Microsoft Fabric"
Inside it use two sub-panels:
- Azure Monitor: Application Insights
- Microsoft Fabric: Mirror Azure Monitor, Fabric Eventhouse, RUM dashboard

Put a separate dashed-border panel titled
"Simulated customer environment · Azure Kubernetes Service (AKS)" below the
solution panel. It contains only:
- "Demo backend services" (caption "OpenTelemetry SDK")
- "Backend OTel collector" (caption "Metrics · logs · traces")

Outside both panels on the left put "Real-user browser", with captions
"Application Insights JS SDK" and "web-vitals (LCP · INP · CLS)".

Draw only these flows:
1. Browser -> Application Insights: "Browser telemetry · HTTPS"
2. Application Insights -> Mirror Azure Monitor: "Direct read · no export"
   This is the Azure Monitor Log Analytics-backed data being made available
   through the Fabric mirror, not an export pipeline or copy operation.
3. Mirror Azure Monitor -> Fabric Eventhouse:
   "OneLake shortcut · no copy"
4. Browser -> Demo backend services:
   "Application requests · HTTPS + W3C trace context"
5. Demo backend services -> Backend OTel collector: "OTLP"
6. Backend OTel collector -> Fabric Eventhouse: "ADX exporter"
7. Fabric Eventhouse -> RUM dashboard: "KQL + trace ID correlation"

Mirror Azure Monitor is a Fabric item that reads Azure Monitor Log Analytics
data without copying it; data is read-only and arrives with Azure Monitor's
usual latency of minutes. Show it as a Fabric component, not an Azure service.
Use a OneLake shortcut to expose the mirrored tables in the Eventhouse that
also contains backend telemetry. Keep the two incoming paths separate. Exactly
one Eventhouse. The customer simulation panel must not contain the RUM bridge.

Small footer: "Mirror Azure Monitor is in public preview. AKS simulates the
customer backend; external browser access requires approved ingress and network
policies."

Do not show Event Hubs, RUM bridge, Eventstream, diagnostic export, SAS, a
duplicate eventhouse, or any invented component. Do not imply that anything
about the deployed synthetic demo has changed. Text must be sharp, spelled
correctly, inside cards and clear of arrows.
```

## Buffered architecture: initial composition

```text
Use case: infographic-diagram
Asset type: third architecture figure in a public Azure and Fabric technical sample, wide 16:9 high resolution.
Create a precise clean white-background architecture diagram titled "Buffered ingestion: Event Hubs + Eventstream". Subtitle "Architecture extension / Event Hubs Bicep foundation included".
Use a polished navy, azure and teal technical style. Use the supplied sheet of OFFICIAL product assets as exact visual references, preserving shape, orientation, aspect ratio and color. Keep the complete gray-frame Fabric item icons. Do not invent replacement product logos.
Main left-to-right flow in FIVE columns:
1. "Azure Container Apps", official Container Apps icon. Two stacked cards: "Finite synthetic job" with small chips "gateway", "checkout", "payment", "postgres"; then "OpenTelemetry Collector" with official OpenTelemetry icon. Arrow from job to collector labeled "OTLP".
2. "Azure Event Hubs", official Event Hubs icon. Caption "Buffer + retention window". A small badge "Bicep foundation". Arrow from Collector to Event Hubs labeled "Kafka / TLS" then small label "OTLP JSON".
3. "Fabric Eventstream", official Eventstream item icon. Caption "Ingest + enrich". Arrow from Event Hubs to Eventstream labeled "Consumer group".
4. "Eventhouse / KQL", official Fabric Eventhouse item icon and small Fabric logo. Inside vertical stack: cylinder "Raw OTLP JSON", down arrow "Update policies", row "Typed signals + exemplars", down arrow, box "Dedup + materialized views".
5. "Investigation", two stacked small cards with matching official assets: "Azure Managed Grafana" and "Fabric RTI dashboard". Arrow from column4 to5 labeled "KQL".
Below Event Hubs and Eventstream show a compact identity rail: official Managed identity icon then "Collector: Data Sender" pointing toward Event Hubs; another official identity icon then "Workspace: Data Receiver" pointing from Eventstream toward Event Hubs. Distinguish these dotted identity lines from solid telemetry arrows.
Across the bottom a full-width subtle panel titled "Integration contract" with three short items:
"Run ID + Trace ID + Span ID"
"Transactional projections"
"Replay requires deduplication".
Very bottom footnote EXACT: "The broker foundation is implemented. The full buffered integration is an extension."
Constraints: This is a reference design, not a deployed-system screenshot. Only product and generic resource names. No private names, resource IDs, region names, measured throughput, fixed pricing or production claims. All main data arrows unambiguous left to right. Keep labels legible and avoid crowding. Do not imply exemplars are already supported by the direct-export baseline.
```

## Buffered architecture: connector precision

```text
Use case: infographic-diagram
Asset type: technical correction of existing optional buffered architecture diagram.
Edit the supplied diagram with ONLY the following connector corrections. Preserve every word, every official icon, all colors and all boxes.
1. Move the Kafka/TLS connector so it starts at the RIGHT EDGE of the OpenTelemetry Collector card (lower half of the left column), ends at the LEFT EDGE of the Azure Event Hubs column, and has a single arrowhead at Event Hubs. It must not start at the job or OTLP line. Keep Kafka/TLS and OTLP JSON labels beside this connector.
2. The arrow leaving Fabric Eventstream must terminate at the LEFT EDGE of the Raw OTLP JSON card in Eventhouse, not at the Typed signals card. Use an elbow line going up in the gap before the Eventhouse column, then right into Raw OTLP JSON. Do not cross any label. A single arrowhead ends at Raw OTLP JSON.
3. The KQL connector to Investigation must visibly start at the RIGHT EDGE of "Dedup + materialized views", take an elbow route outside the Eventhouse column, and terminate at the LEFT EDGE of the Investigation column. The route can rise to the midpoint of that column. It must not appear to originate from the incoming Eventstream line.
4. Keep the separate arrow from Event Hubs to Fabric Eventstream.
5. Fix identity lines: remove the dashed line directly connecting the two managed identity icons. Draw one dotted arrow from "Collector: Data Sender" to the BOTTOM LEFT portion of Event Hubs. Draw a separate dotted arrow from "Workspace: Data Receiver" that travels left beneath the columns then up to the BOTTOM RIGHT portion of Event Hubs. There must be NO identity arrow targeting the Eventstream box and no shared-identity link between the icons.
All labels and official product logo assets remain exact, without distortion, crop, rotation or color changes. Preserve the subtitle and the bottom footnote explaining that only the broker foundation is implemented.
```

## Architecture with consumption options (current `architecture-azure.png`)

Generated with the GitHub Copilot CLI image generation tool (gpt-image) in one
composition pass. Image1 is the previous `architecture-azure.png` (the AKS revision
below), Image2 is `official/aks-reference-sheet.png`, and Image3 is
`official/consume-reference-sheet.png`. All text was correct in that render. One
deterministic post-processing step followed: the render drew placeholder glyphs instead
of four official icons (an fx glyph for KQL queryset, a page for Notebooks, a robot for
Operations agent, and the Fabric logo for Data agent). Each glyph region was filled
with the surrounding tile background, interpolated per row, and the unmodified official
SVG (`kql_queryset_64_item`, `notebook_64_item`, `operations_agent_64_item`,
`data_agent_64_item`) was rasterized and pasted at the same center with its aspect ratio
preserved. No other pixels were changed. Activator, Fabric apps, and Agent Skills use
neutral glyphs because no official icon is used for them.

```text
Use case: infographic-diagram
Asset type: public GitHub README architecture diagram, wide landscape, high resolution, revision that adds the consumption side.

Image1 is the CURRENT diagram. Keep its visual style exactly: clean white background, navy title typography, pale-blue rounded panels with thin azure borders, teal Microsoft Fabric panel, same arrow style, same numbered bottom rail. Image2 and Image3 are sheets of OFFICIAL product icons with their names written under each icon. Reuse these icons exactly as references, preserving shape, orientation, aspect ratio and colors. Never recolor, crop, rotate, distort or invent product logos. Where no icon is supplied, use a simple neutral navy line glyph that is clearly not a logo.

Title EXACT: "OpenTelemetry on Azure + Fabric"
Subtitle EXACT: "Produce, analyze and consume: dashboards, automation and AI agents"

Layout: THREE columns plus the bottom rail. Main data flow is strictly left to right.

COLUMN 1, left, about 30% of the width, "produce". Keep the two panels from Image1 with the same wording, slightly more compact:
- Panel "Azure Container Apps" (official Container Apps icon): card "Synthetic telemetry job" with caption "Manual run · finite batch", down arrow labeled "OTLP / HTTPS", card "OpenTelemetry Collector" (official OpenTelemetry icon) with chips "Filter", "Transform", "Batch", then a small "Managed identity" badge (official icon).
- Panel "Azure Kubernetes Service" (official AKS icon) with badge "namespace: otel-demo": card "Load generator" arrow to card "Microservices" with tiny chips gateway, checkout, inventory, payment, shipping, notifications; down arrow labeled "OTLP / HTTP"; card "OpenTelemetry Collector" with chips "Filter", "Transform", "Batch"; small "Workload identity" badge.
- Both collectors join into one connector labeled "Azure Data Explorer exporter" that enters column 2 at "Raw telemetry".

COLUMN 2, center, about 27% of the width. Keep the teal "Microsoft Fabric" panel (official Fabric icon) with the "Fabric capacity" badge and inner "Workspace". Inside: "Eventhouse / KQL database" (official KQL database icon) and the vertical stack "Raw telemetry" (caption "Logs / Traces / Metrics") → "Materialized views" → "KQL query layer" (caption "Functions + raw detail"). Remove the Real-Time Dashboard card from this column; it moves to column 3.

COLUMN 3, right, about 43% of the width. One large pale-blue panel titled "Consume" containing four stacked group cards. Each group card has a small navy header and a row of icon tiles with short labels:
1. Header "Dashboards & apps". Tiles: official Azure Managed Grafana icon labeled "Grafana" with caption "Metrics · Logs · Traces"; official Real-Time Dashboard icon labeled "Real-Time Dashboards"; official Power BI icon labeled "Power BI"; neutral app-window glyph labeled "Fabric apps" with caption "On-Call".
2. Header "Explore & analyze". Tiles: official KQL queryset icon labeled "KQL queryset" with a small official Copilot in Fabric icon and caption "+ Copilot"; official Notebook icon labeled "Notebooks"; official OneLake icon labeled "OneLake".
3. Header "Alert & act". Tiles: neutral lightning-bolt glyph labeled "Activator" with caption "Teams · Email · Power Automate"; official Operations agent icon labeled "Operations agent".
4. Header "AI agents". This is the most prominent group card, slightly taller, with a subtle teal accent border. Left part: official Model Context Protocol icon with label "MCP servers" and three chips "Eventhouse MCP", "Fabric RTI MCP", "Grafana MCP". Middle part: neutral document glyph labeled "Agent Skills" with chip "SKILL.md". Right part: official Fabric data agent icon labeled "Data agent". Bottom line inside this card: official GitHub Copilot icon followed by the text "GitHub Copilot · VS Code · Copilot Studio · Microsoft 365 Copilot · Foundry".
Below the four group cards, inside the Consume panel, a thin strip with the text "APIs: Kusto REST + SDKs · Fabric REST".

Connector: one bold azure arrow from the RIGHT EDGE of "KQL query layer" to the LEFT EDGE of the Consume panel, single arrowhead, labeled "KQL · MCP · REST".

Bottom rail: keep the four numbered steps from Image1 with the EXACT same text: "Terraform or Bicep: Azure resources", "Fabric REST: workspace + items", "KQL: schema + serving layer", "Helm: AKS telemetry workload".

Footnote, small gray text at the very bottom, EXACT: "Deployed by this sample: Grafana, Real-Time Dashboards, Fabric apps and a repo Agent Skill. Other options connect to the same Eventhouse."

Constraints: reference design, not a screenshot. Only product and generic names. No resource names, IDs, regions, prices, metrics or production claims. Every label spelled exactly as written above. Short legible labels, generous spacing, no overlapping text, one arrowhead per arrow.
```

## Architecture with AKS (previous version)

Generated with the GitHub Copilot CLI image generation tool (gpt-image). Image1 for
the first prompt is the previous Codex architecture image, produced by the
"Architecture" prompts further below. Image2 is `official/aks-reference-sheet.png`. One
correction edit followed, using the first render as Image1. After that, one
deterministic post-processing step: the edit misspelled the AKS badge text, so the
"Workload identity" text region was copied pixel-for-pixel from the first render at the
same position. No other pixels were changed.

### Composition

```text
Use case: infographic-diagram
Asset type: public GitHub README architecture diagram, wide landscape, high resolution, technical accuracy revision.

Image1 is the CURRENT diagram. Use it as the visual style and layout reference: same clean white background, same navy title typography, same pale-blue rounded panels with thin azure borders, same teal Microsoft Fabric panel, same arrow style, same numbered bottom rail. Image2 is a sheet of OFFICIAL product icons. Reuse these icons exactly as references, preserving their shape, orientation, aspect ratio and colors: Azure Kubernetes Service, OpenTelemetry, Azure Container Apps, Microsoft Fabric, KQL database, Real-Time Dashboard, Azure Managed Grafana, Managed identity. Never recolor, crop, rotate, distort or invent product logos.

Create a NEW version of the diagram that adds a continuous Azure Kubernetes Service workload instrumented with OpenTelemetry.

Title EXACT: "OpenTelemetry on Azure + Fabric"
Subtitle EXACT: "A finite synthetic job or continuous AKS microservices"

LEFT COLUMN: two stacked producer panels of equal width.
Upper panel "Azure Container Apps" with the official Container Apps icon. Keep it compact: card "Synthetic telemetry job" with small text "Manual run • finite batch"; short down arrow labeled "OTLP / HTTPS"; card "OpenTelemetry Collector" with the official OpenTelemetry icon and three small chips "Filter", "Transform", "Batch". A small badge with the official Managed identity icon and text "Managed identity". Footer text "Ingress limited to this environment".
Lower panel "Azure Kubernetes Service" with the official AKS icon, and a small tag "namespace: otel-demo". Inside: a small card "Load generator" with an arrow into a row of six small connected service chips in this exact order with thin arrows between them: "gateway" → "checkout" → "inventory" → "payment" → "shipping" → "notifications". Under the chips a small caption "OpenTelemetry SDK in every service". A down arrow labeled "OTLP / HTTP" goes to a card "OpenTelemetry Collector" with the official OpenTelemetry icon and chips "Filter", "Transform", "Batch". A small badge with the official Managed identity icon and text "Workload identity". Footer text "Cluster-internal services only".

CENTER: the "Microsoft Fabric" panel with the official Fabric logo and the small tag "Fabric capacity". Inside "Workspace", keep the "Eventhouse / KQL database" section with the complete official KQL database icon, and its vertical stack: card "Raw telemetry" with subtitle "Logs / Traces / Metrics", down arrow, card "Materialized views" with a small neutral bar-chart symbol, down arrow, card "KQL query layer" with an italic fx symbol and subtitle "Functions + raw detail". Keep the bypass elbow line from the right edge of Raw telemetry down to KQL query layer. Below the Eventhouse section, still inside the Workspace, add a card "Real-Time Dashboard" with the official Real-Time Dashboard icon and subtitle "Metrics · Logs · Traces", fed by a short arrow from KQL query layer.

INGESTION CONNECTORS: BOTH OpenTelemetry Collector cards each have ONE uninterrupted elbow line leaving their right edge, merging into one line just outside the Fabric panel, which ends with ONE arrowhead at the LEFT EDGE of the Raw telemetry card. Label the merged line "Azure Data Explorer exporter". No other arrows enter Fabric from the left.

RIGHT: the "Azure Managed Grafana" panel with the official Grafana icon. Inside one card titled "Metrics · Logs · Traces" containing three small tab-like mini dashboard thumbnails: a line chart, a log list, and a horizontal trace waterfall with staggered bars. Below it the badge with the official Managed identity icon and text "Managed identity". One arrow from the right edge of KQL query layer to the Grafana panel labeled "KQL query results".

BOTTOM RAIL, four numbered steps with arrows between neighbours, same style as Image1:
1 "Terraform or Bicep: Azure resources"
2 "Fabric REST: workspace + items"
3 "KQL: schema + serving layer"
4 "Helm: AKS telemetry workload"

Constraints: a reference architecture illustration, not a screenshot. Use only the product names and labels given above, spelled exactly. No resource names, IDs, IP addresses, region names, prices or metrics. Sharp, legible text with no paragraphs and no misspellings. Generous whitespace, nothing crowded or overlapping. All telemetry arrows flow left to right.
```

### Correction edit

```text
Use case: infographic-diagram
Edit Image1 with minimal changes. Image2 is a sheet of OFFICIAL product icons; reuse icons from it exactly, preserving shape, aspect ratio and colors. Never recolor, crop or invent logos.

Make ONLY these three corrections inside the existing layout. Keep every other element, label, color, position, font and arrow of Image1 unchanged, including the title, subtitle, Azure Container Apps panel, Microsoft Fabric panel, Azure Managed Grafana panel and the four-step bottom rail.

1. In the "Azure Kubernetes Service" panel, separate the load generator from the services. Replace the current single white card with: a small standalone card "Load generator" on the left, then ONE short arrow from it into a separate white card titled "Microservices" that contains the six chips in this exact order with small arrows between them: "gateway" → "checkout" → "inventory" → "payment" → "shipping" → "notifications", and the caption "OpenTelemetry SDK in every service" under the chips. Keep the down arrow labeled "OTLP / HTTP" from the Microservices card to the in-cluster "OpenTelemetry Collector" card, and keep the "Workload identity" badge and the footer "Cluster-internal services only".

2. Delete the stray horizontal line that currently connects the right edge of the services card to the vertical blue connector line. The ONLY lines that join the vertical connector are the one from the right edge of the upper "OpenTelemetry Collector" card (Azure Container Apps) and the one from the right edge of the lower "OpenTelemetry Collector" card (Azure Kubernetes Service). They merge into one line labeled "Azure Data Explorer exporter" ending with ONE arrowhead at the left edge of "Raw telemetry".

3. In the "Real-Time Dashboard" card inside Microsoft Fabric, replace the plain pink circle with the COMPLETE official Real-Time Dashboard icon from Image2: the light-grey rounded square tile containing the magenta gauge circle, with the small magenta arrow in its lower-right corner, at the same size as the KQL database icon in the same panel.

Sharp, legible text, no misspellings, no new labels beyond those named above.
```

Generated with the Codex built-in image generation tool. The official reference sheet is in `official/reference-sheet.png`. The previous architecture image (the layout reference for the AKS revision above) was refined from an earlier layout; the final edits below fix the connector and preserve the product artwork. `data-flow.png` is still the Codex asset.

## Architecture: final refinement

```text
Use case: infographic-diagram
Asset type: final public GitHub architecture diagram, technical accuracy revision.
Image1 is the edit target. Image2 is the official product asset sheet. Preserve all layout, text, colors and official product icons from Image1, with only these two changes:
1. Fix the collector ingestion connector. It must be ONE uninterrupted elbow line with ONE arrowhead. Start at the right edge of the OpenTelemetry Collector card, go right horizontally to a position just outside the left edge of the Microsoft Fabric boundary, turn up vertically to align with the center of Raw telemetry, turn right to terminate at the LEFT EDGE of the Raw telemetry card. The ONLY arrowhead is at the Raw telemetry card. Delete the existing extra horizontal arrowhead aimed at the Fabric inner boundary near Materialized views. There must be no branch, no extra arrowhead, no connector from Collector to Materialized views. Keep the Azure Data Explorer exporter label readable above the horizontal segment.
2. Match the complete official KQL database asset from Image2 beside Eventhouse / KQL database, including its gray rounded-square outline, blue cylinder and bottom-right arrow. Preserve asset shape, aspect ratio and colors without cropping.
All other elements remain unchanged: the managed identities, internal Azure Container Apps, the finite synthetic job, OTLP/HTTPS, raw telemetry -> materialized views -> KQL functions -> Grafana, and the raw-detail bypass.
```

## Architecture: query layer precision

```text
Use case: infographic-diagram
Asset type: final architecture illustration text precision edit.
Edit only the KQL layer card in the supplied diagram. Keep every product logo, every connector, every other label, the whole layout and the colors unchanged.
Replace the exact card label "KQL functions" with the exact main label "KQL query layer". Beneath it inside the same card, add the smaller readable subtitle "Functions + raw detail".
Reason for this precise content: summary queries use KQL serving functions and detailed trace/log queries read raw tables directly. The existing raw-to-KQL bypass now feeds the general query layer. Do not change any arrows.
Preserve the official product artwork exactly, including the complete KQL database icon and its gray border. Do not redraw or replace any logo.
```

## Data flow

```text
Use case: infographic-diagram
Asset type: public enterprise architecture documentation data flow, 16:9 landscape high resolution.
Create a brand new clean white-background technical infographic titled "From telemetry to operational insight". Use navy typography, azure and teal separators, generous whitespace, sharp readable text, straight unambiguous left-to-right connectors.
The supplied image is a sheet of OFFICIAL product icons. Reuse the precise matching shapes, colors and aspect ratios from this sheet (Azure Container Apps, Microsoft Fabric, KQL database, Azure Managed Grafana, OpenTelemetry, managed identity). Never recolor, crop, rotate or invent these logos.
Across the upper two-thirds create FIVE equal-width numbered stages with arrows only between neighboring stages:
1 "Produce" with official Azure Container Apps icon. Text "Manual Azure job" and "60 synthetic requests".
2 "Collect" with official OpenTelemetry icon. Text "Filter / Transform / Batch" and "Managed identity".
3 "Store" with official Microsoft Fabric icon and smaller complete KQL database icon. Text "Eventhouse raw tables" and chips "Logs", "Traces", "Metrics".
4 "Summarize" with neutral small bar chart symbol (not a product logo). Text "Materialized views" and stacked exact names "Logs1m", "Requests1m", "Metrics1m".
5 "Explore" with official Azure Managed Grafana icon. Text "KQL functions" and "Overview + drill-down".
Arrow from1to2 label "OTLP / HTTPS"; from2to3 label "Exporter"; from3to4 label "Incremental"; from4to5 label "KQL".
Lower one-third contains TWO wide simple panels:
Left panel titled "Detailed investigation" with text "Log -> Trace ID -> Parent + child spans" and sublabel "Raw retention: 7 days". This panel's mini-flow uses simple document and trace symbols, not extra product logos.
Right panel titled "Operational summaries" with text "Counts / Errors / Approximate P50 and P95" and sublabel "Summary retention: 30 days". Use simple chart marks.
Very bottom footnote "OTLP acknowledgement is not proof of completed ingestion."
Constraints: all cloud-hosted. No application needed. This is a concept diagram, not a fake screenshot or measured benchmark. No price claims. Use only the named product labels. Exact spelling of the three materialized views. Avoid small illegible paragraph text.
```

## Azure SRE Agent integration (proposed, reference for `sre-agent-architecture.svg`)

Generated with the VS Code GitHub Copilot image generation tool. Image1 is a
capture of the current `architecture-azure.png`, Image2 is
`official/aks-reference-sheet.png`, and Image3 is
`official/consume-reference-sheet.png`. Three edit passes followed, each using
only the previous render as input. The render is not stored; the committed
picture is a hand-authored SVG that follows its layout, adds the browser RUM
paths, and labels the Azure panel "Azure Resources".

### Composition

```text
Use case: infographic-diagram
Asset type: public GitHub documentation architecture diagram, wide landscape 16:9, high resolution.

Image1 is the STYLE AND LAYOUT REFERENCE. Match its visual style exactly: clean white background, bold navy title typography, a lighter blue subtitle, pale-blue rounded panels with thin azure borders, a teal-bordered Microsoft Fabric panel, white rounded cards with soft shadows, small light-blue chips, azure arrows with one arrowhead and small labels, and a numbered rail of rounded pills at the bottom with circled numbers. Image2 and Image3 are sheets of OFFICIAL product icons with their names written under each icon. Reuse those icons exactly as references, preserving shape, orientation, aspect ratio and colors. Never recolor, crop, rotate, distort or invent product logos. Where no icon is supplied, use a simple neutral navy line glyph that is clearly not a logo. There is no official Azure SRE Agent logo: use a neutral navy line glyph of a shield with a small spark.

Title EXACT: "Azure SRE Agent on OpenTelemetry + Fabric"
Subtitle EXACT: "Proposed design: investigate the pipeline and its telemetry, with human approval"

Visual convention: components that already exist have SOLID borders. Proposed components have DASHED borders and a small circled level number (1, 2 or 3) in their top-right corner, using the same circle colors as the bottom rail: 1 navy-blue, 2 purple, 3 orange.

Layout: THREE columns plus the bottom rail. Main flow is left to right.

COLUMN 1, left, about 34% of the width, two stacked panels:
- Top panel "Azure · demo resource group" (official Container Apps icon in the header). A 2-row grid of compact solid cards: "OpenTelemetry Collector" (official OpenTelemetry icon) caption "Container Apps"; "AKS · otel-demo" (official AKS icon) caption "Services + collector"; "Log Analytics" (official Log Analytics icon) caption "Platform diagnostics"; "Managed Grafana" (official Azure Managed Grafana icon) caption "MCP endpoint". Plus one DASHED card with circled 2: "Azure Monitor alerts" (neutral bell glyph) caption "Collector · AKS health".
- Short vertical azure arrow from the top panel down into the bottom panel, labeled "OTLP · Azure Data Explorer exporter".
- Bottom panel, teal border, "Microsoft Fabric" (official Fabric icon) with inner label "Workspace". Solid cards: "Eventhouse / KQL database" (official KQL database icon) caption "OTEL tables · views · functions"; "Activator" (neutral lightning glyph) caption "On-call alerts". DASHED cards with circled 3: "RTI AIOps app" (neutral app-window glyph) caption "SRE Agent page"; "SreAgentInvestigations" (neutral table glyph) caption "Page ↔ thread status".

COLUMN 2, center, about 46% of the width. One large pale-blue panel with a DASHED azure border titled "Azure SRE Agent" (neutral shield-with-spark glyph) with a small badge "Proposed". Inside, four stacked group cards, each with a small navy header:
1. Header "Start investigations". Three dashed tiles: "Azure Monitor" caption "Incident platform" (circled 2); "Scheduled task" caption "Freshness · 15 min" (circled 2); "HTTP trigger" caption "On-call page hand-off" (circled 3).
2. Header "Agent". Dashed tiles: "meta_agent" caption "Read-only · Review mode" (circled 1); "otel-investigator" caption "Skill + 7 Kusto tools" (circled 2); a small badge with the official managed identity icon labeled "Agent identity" caption "Reader · DB Viewer" (circled 1).
3. Header "Connectors". This group is the most prominent, slightly taller, with a subtle teal accent border. Dashed tiles: "eventhouse-otel" (official KQL database icon) caption "Azure Data Explorer" (circled 1); "FabricSRE" (official Model Context Protocol icon) caption "Fabric Core MCP" (circled 1); "grafana" (official Azure Managed Grafana icon) caption "MCP fallback" (circled 2); "Code access" (neutral code-brackets glyph) caption "This repository" (circled 1); "Teams · Outlook" (neutral chat-bubble glyph) caption "Notifications" (circled 2). Bottom line inside this card: "Built-in: Azure Monitor · Log Analytics · Resource Graph · AKS".
4. Header "Govern". Dashed tiles: "Human approval" (neutral check-shield glyph) caption "One exact plan"; "Action identity" (official managed identity icon) caption "Narrow scope · approval only" (circled 3).

COLUMN 3, right, about 14% of the width. Narrow pale-blue panel titled "People" with two cards stacked: "On-call operator" (neutral person glyph) caption "sre.azure.com · Teams"; "Approver" (neutral person-with-check glyph) caption "Approves one plan".

Arrows (each a single azure arrow with one arrowhead and a short label, no crossings):
- From the right edge of the top Azure panel to the left edge of the "Start investigations" group, labeled "Alerts · Reader".
- From the right edge of "Eventhouse / KQL database" to the left edge of the "Connectors" group, labeled "Read-only KQL".
- From the right edge of "RTI AIOps app" to the "HTTP trigger" tile, labeled "Page hand-off".
- From the right edge of the SRE Agent panel to "On-call operator", labeled "Summaries".
- From the right edge of the SRE Agent panel to "Approver", labeled "Approval request".

Bottom rail: three numbered pills connected by gray arrows, EXACT text:
1 (navy-blue circle) "Discovery: agent + read connectors"
2 (purple circle) "Basic: Kusto tools, alerts, schedules, Teams"
3 (orange circle) "Advanced: page hand-off + SRE Agent page"

Small legend right under the rail, EXACT: "Solid border: existing in this sample · Dashed border: proposed"
Footnote, small gray text at the very bottom, EXACT: "Proposed design, not deployed. Read-only by default; every change needs human approval of one exact plan."

Constraints: reference design, not a screenshot. Only product and generic names. No resource names, IDs, regions, prices, metrics, people names or production claims. Every label spelled exactly as written above. Short legible labels, generous spacing, no overlapping text, one arrowhead per arrow.
```

### Edit 1: level badge and hand-off route

```text
Edit this architecture diagram. Make ONLY the two changes below and keep every other pixel, label, icon, color, border, spacing and layout exactly as it is. Do not re-letter, re-spell or move any other text.

Change 1: Remove the orange circled number "3" at the top-right corner of the large "Azure SRE Agent" panel header (next to the "Proposed" badge area, far right of the panel title row). Fill that spot with the panel's pale-blue background. Keep the "Proposed" badge. Do not remove the orange "3" on the "HTTP trigger" tile or any other tile.

Change 2: Reroute the arrow labeled "Page hand-off". Today it starts under the "RTI AIOps app" card and ends at the SRE Agent panel next to the "Govern" group, which is wrong. Redraw it so that it starts at the right edge of the "Microsoft Fabric" panel, at the height of the "RTI AIOps app" card, goes right into the white gutter between the left column and the "Azure SRE Agent" panel, then runs straight UP inside that gutter, and ends with a single arrowhead pointing right into the left edge of the "Start investigations" group, just below the existing "Alerts · Reader" arrowhead. Where this vertical line passes the existing "Read-only KQL" arrow, draw a small semicircular line hop (bridge) so the lines do not visually merge. Keep the label "Page hand-off" next to the vertical segment, spelled exactly "Page hand-off". Remove the old segment that ran under the "RTI AIOps app" card and along the bottom toward "Govern". Keep the "Alerts · Reader" and "Read-only KQL" arrows and labels unchanged.
```

### Edit 2: crossing

```text
Edit this architecture diagram. Make ONLY the arrow fixes below in the white gutter between the left column and the "Azure SRE Agent" panel. Keep every other pixel, label, icon, color, border, badge, spacing and layout exactly as it is. Do not re-letter, re-spell or move any text anywhere.

Fix 1: The horizontal arrow labeled "Read-only KQL" must be one continuous azure line from the right edge of the "Microsoft Fabric" panel to the left edge of the "Connectors" group, ending with a single clear arrowhead pointing right into the "Connectors" group. It must pass OVER the vertical "Page hand-off" line: at the exact point where the two lines cross, draw a small semicircular line hop (a little arch) in the "Read-only KQL" line so it is obvious the two arrows do not connect.

Fix 2: Remove the small semicircular hop that currently sits on the vertical "Page hand-off" line at the height of the "Agent" group; make that part a plain straight vertical line.

Keep the "Page hand-off" route otherwise as is: from the right edge of the Microsoft Fabric panel, right into the gutter, straight up, ending with one arrowhead into the "Start investigations" group just below the "Alerts · Reader" arrow. Keep the labels "Page hand-off", "Read-only KQL" and "Alerts · Reader" spelled exactly as now.
```

### Edit 3: hand-off connector

```text
Edit this architecture diagram. Make ONLY this one change and keep every other pixel, label, icon, color, border, badge, arrow, spacing and layout exactly as it is. Do not re-letter, re-spell or move any text anywhere.

The vertical azure line labeled "Page hand-off" in the white gutter between the "Microsoft Fabric" panel and the "Azure SRE Agent" panel currently starts in empty space at its bottom end. Connect it: draw one short horizontal azure line, same thickness and color, from the right edge of the "Microsoft Fabric" panel, at the height of the middle of the "SreAgentInvestigations" and "RTI AIOps app" cards, straight right to the bottom end of that vertical line, forming a clean right-angle L-shaped connector. No arrowhead on this new segment; the existing single arrowhead at the top end (into "Start investigations") stays. Keep the "Read-only KQL" arrow with its small hop unchanged.
```
