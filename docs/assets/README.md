# Diagram assets and provenance

`data-flow.png` and `buffered-architecture.png` are explanatory illustrations generated
using Codex's built-in image generation tool. `architecture-azure.png` was then revised
with the GitHub Copilot CLI image generation tool (gpt-image), first to add the optional AKS
workload and the Fabric Real-Time Dashboard, then to add the Consume side: dashboards and
apps, exploration, alerting, and AI agents with MCP servers, Agent Skills, and the Fabric
data agent. Each revision used the previous image as its layout reference, with
`official/aks-reference-sheet.png` and, for the consumption revision,
`official/consume-reference-sheet.png` as icon references. Four official icons were then
placed deterministically; see [image-prompts.md](image-prompts.md). Product icons from the sources below
were provided as visual references. Generated illustrations are not screenshots of
a deployment. The versioned code and [editable diagram sources](../diagrams/) define the
technical contract.

`rum-architecture.png` was first generated using the `gpt-image-2.5-flare` deployment
on Azure AI Foundry, then revised with the GitHub Copilot CLI image-generation tool
using the original RUM image and `architecture-azure.png` as visual references. The
revision aligns its grouped Azure and Fabric panels with the reference. It shows the
AKS workload-identity bridge, not the optional SAS-based native connection. The
[editable RUM diagram](../diagrams/rum-architecture.mmd) is the technical source of
truth.

`rum-real-world-architecture.png` is a separate real-user reference design,
generated and revised using the Azure AI Foundry `gpt-image-2.5-flare`
deployment. The latest revision keeps Azure Monitor and Microsoft Fabric in one
monitoring-solution panel, shows Mirror Azure Monitor with a OneLake shortcut
into the Eventhouse, and removes Event Hubs and the AKS RUM bridge from the
real-user reference path. AKS remains a simulated customer environment, with
the browser SDK and `web-vitals` shown at the edge. Arrow labels and the
collector icon (the official OpenTelemetry icon from
`official/aks-reference-sheet.png`) were corrected locally. It does not claim
that external browser access, real-user instrumentation or production-ready
queries are deployed.
The [interactive diagram](../diagrams/rum-real-world.html) has an
[editable specification](../diagrams/rum-real-world-mirrored.architecture.json).

`sre-agent-architecture.svg` illustrates the full Azure SRE Agent progression
described in the [SRE Agent runbook](../sre-agent.md). The repository stages the
review-only parts and deploys nothing itself; the drawing's "proposed" wording
and its remediation, alert-driven and scheduled-task parts predate the
implementation and are not implemented. It is a hand-authored vector drawing, so it renders in Markdown
previews without a binary asset. It follows the layout of an image generated
with the VS Code GitHub Copilot image generation tool (prompts below), and
adds the main pipeline from `architecture-azure.png` and both browser RUM
paths from `rum-architecture.png` and `rum-real-world-architecture.png`. It
uses neutral glyphs instead of official icons, and no Azure SRE Agent icon. The
[editable SRE Agent diagram](../diagrams/sre-agent-integration.mmd) is the
technical source of truth.

The final generation prompts are preserved in [image-prompts.md](image-prompts.md).

## Official reference assets

| Asset | Official source |
| --- | --- |
| Container Apps, Kubernetes Services (AKS), Event Hubs, Managed Grafana, managed identity, Log Analytics | [Microsoft Azure architecture icon package V24](https://arch-center.azureedge.net/icons/Azure_Public_Service_Icons_V24.zip), linked by the [Azure Architecture Center](https://learn.microsoft.com/en-us/azure/architecture/icons/). |
| Fabric, Eventstream, Eventhouse, KQL database, Real-Time Dashboard, Power BI, KQL queryset, Notebook, OneLake, Copilot, Fabric data agent, Operations agent | [Microsoft Fabric icons v6.1.0](https://github.com/microsoft/fabric-samples/blob/main/docs-samples/Icons.zip), linked by [Fabric documentation](https://learn.microsoft.com/en-us/fabric/fundamentals/icons). |
| OpenTelemetry | [CNCF OpenTelemetry color icon](https://github.com/cncf/artwork/tree/main/projects/opentelemetry/icon/color), linked by the [OpenTelemetry community](https://opentelemetry.io/community/). |
| Model Context Protocol | [`docs/favicon.svg`](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/favicon.svg) in the official Model Context Protocol repository. |
| GitHub Copilot | [`copilot-24.svg`](https://github.com/primer/octicons/blob/main/icons/copilot-24.svg) from GitHub Primer Octicons (MIT). |

The selected original SVGs are retained in `official/`. Each reference sheet
(`reference-sheet`, `buffered-reference-sheet`, `aks-reference-sheet`, `consume-reference-sheet`) is an input to generation,
created by placing the unmodified SVGs on a white canvas.
Scaling preserves their aspect ratios and colors. These product assets retain
their owners' usage terms; see [third-party notices](../../THIRD_PARTY_NOTICES.md).
