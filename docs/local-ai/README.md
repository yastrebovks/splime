# Local AI v1: accepted architecture and round plan

Based on accepted R1 + R1.1. Stage 0 architecture/consolidation accepted 2026-11-25; implementation order is A → B → C. Catalog selection remains open. No model/runtime download is authorized by these documents.

1. [Inventory](INVENTORY.md): current consumers, test evidence, gaps and reuse/replace decisions for 66 relevant modules.
2. [Architecture](ARCHITECTURE.md): native-backed layers, state, registry identity, rights, resource accounting and interfaces.
3. [Agent runtime decision](AGENT_RUNTIME_DECISION.md): minimal splime loop in v1, OpenClaw adapter later.
4. [Context optimization](CONTEXT_OPTIMIZATION.md): defaults, pins/licenses, measurement and promotion rules.
5. [Catalog proposal](CATALOG_PROPOSAL.md): 19 tool-capable profiles, November 2026 quantization sizes, source revisions, licenses and estimated memory.
6. [API contracts and sketches](API.md): current Round A routes and launchers, separated from future SDK/CLI/API proposals.
7. [Delivery plan](PLAN.md): rounds A/B/C, estimates in rounds, hardware, acceptance and download consent gates.
8. [Consolidation](CONSOLIDATION.md): R1 vs Advanced pairs, data migration, compatibility and proposed removals requiring owner approval.
9. [Current Functions/MCP guide](FUNCTIONS.md): version approval, upgrade, both old configs, loopback setup, recovery and verified limits.
10. [Round A retirement decision](ROUND_A_RETIREMENT.md): exact conditional table/helper removal list; approval pending.
11. [Round A report](ROUND_A_REPORT.md): golden paths, L2 results, evidence and remaining limits.

## Recorded owner decisions

- R1 architecture and consolidation accepted; Round A comes first. Exact removals need approval at each round's end.
- Catalog not yet accepted; updated proposal includes current Qwen/Gemma/Mistral/GLM/MoE profiles and flags custom licenses separately. No model selection implies download consent.
- XERJ remains rc.100 with no update. Open build/replacement assessment precedes the later context round.
- Ollama/LM Studio/endpoints, MLX, compatible API, context and Console UI are deferred to separate decisions.

Memory presets use the machine and selected model/context/slot requirements, not the largest catalog entry. Trusted local Python and admission/accounted native inference are mandatory stage 3–4 prerequisites; strict host is not required or claimed.

The concise Russian stage 0 report is at `qa/local-ai/REPORT.md` in the workspace; the R1.1 verification report is `qa/R1.1.md`. Current public release versions and published manifests remain unchanged. Local source suffixes must be replaced only during preparation of a real release.

[Personal browser support and cross-engine release checks](BROWSER_SUPPORT.md)
apply the same Chrome/Edge, Firefox/ESR and Safari macOS/iOS policy as Console.
