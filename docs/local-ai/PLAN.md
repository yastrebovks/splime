# Local AI v1 — approved round order

Owner decision, 2026-11-25: R1-native architecture and [CONSOLIDATION.md](CONSOLIDATION.md) accepted. The 19-profile catalog and specific Round B downloads were subsequently approved in PROMPT_A1_B_C_1.md; selection of other profiles never authorizes their download. Work stays on `local-ai-v1`, separate local commit series per round, no push. This replaces the old stages 1–6 schedule and its developer-week estimates.

## Sequence and acceptance

| Round | Scope | Golden acceptance added before implementation | Estimate / exit |
| --- | --- | --- | --- |
| **A — registry Functions and one MCP** (old stage 3) | Import R1 Personal functions into immutable Core Object versions; stable compatibility IDs and approval provenance. One registry-backed MCP service, stdio + authenticated loopback Streamable HTTP, sync/async, local + existing worker dispatch. Keep both old launch configs and their existing scopes. | GP13 migration, version selection, backup/read-back, original task identity/idempotency, changed-version approval; GP14 official MCP clients on both transports, sync/async/status/result/cancel and denial; GP15 real SDK/server/worker and both old configs. Preserve GP1–12. | **1 round**, split into migration, service/compatibility and verification commits. At end: exactly one independent MCP security review; fix findings; send the exact redundant-MCP/projection deletion list for owner approval. Do not delete first. |
| **B — minimum hardware/model runtime for agents** (part of old stages 1–2) | Measured hardware profile and fit estimates; owner-selected 2–3 current tool models; persistent llama.cpp model process, isolated slots/prompt cache, native complete tool-call parsing. | Hardware/fit explanation; actual structured/nested/malformed tool calls, tool-result continuation, cold/warm latency and memory; cache isolation/release, competing sessions, cancellation with END. Keep GP6. | **1 round** after model/artifact download consent. No assumed fast/fit label without evidence. Present newly obsolete duplicates for owner approval at its end. |
| **C — Agents v0** (old stage 4) | Minimal finite registry-backed agent loop and 3–5 reference agents with measurements, explicit tool rights/approvals, shared budgets and trace. | Analyst/calculator/document lookup/failing-tool recovery/delegation as appropriate; success before token/time claims; injection/denial/malformed calls, budget/iteration limits, pending human answer and cancellation. | **1 round** after B has usable qualified model profiles. Send its own retirement list at completion. |

A round is an acceptance boundary, not an elapsed-time promise. A blocker that changes scope is reported with its evidence and next decision; it does not silently expand the round. Tests and reports distinguish implemented, verified and NOT_RUN paths.

## Preconditions and deferred decisions

Trusted local Python from R1/R1.1 (GP1–5/8/10–12) and working native inference with admission/accounting (GP6) are prerequisites of tool/agent work. Strict host is not required or promised. An old Advanced `host_boundary_unproven` must not disable or falsely qualify the working native path. Agent model quality is a B/C gate, not a prerequisite for A's deterministic Function/MCP tests.

**Later, separate owner decisions:** Ollama/LM Studio/endpoints, MLX, an OpenAI-compatible API, context optimization, and Console UI. They are not hidden inside B or A. Existing functioning integrations remain readable/compatible. No VM/rootfs/image preparation is authorized. The final Linux gate may use an existing disposable image and the explicitly authorized official packages; downloads outside the approved list above 200 MB still require consent.

**XERJ stays exactly rc.100, without update.** Before the later context round, evaluate an open-source-only build or replacement and document license/format compatibility. No rc.105 upgrade, binary download or index migration is part of A/B/C.

## Resources, consent and verification

Preset memory derives from machine total/available RAM, **currently selected** weights, context/KV/recurrent state, workspace, slots and OS reserve; adding a larger catalog entry cannot raise an unrelated user's preset. Unified memory is one pool. Report timestamp and terms, admission is not OS enforcement.

[CATALOG_PROPOSAL.md](CATALOG_PROPOSAL.md) has November 2026 primary-source licenses, exact artifact sizes and llama.cpp parser evidence. The follow-up prompt preauthorizes the three named chat models, one embedding ≤1 GB and official macOS arm64 runtime. Other downloads >200 MB still need owner consent. The approved existing R1 cache may serve regression tests. A downloads no weights or runtime binaries.

L1 during implementation; **L2 at the end of each round**: `qa/golden/run_all.sh`, full suites only modified components on macOS/default locale, ru_RU only when affected parsing/formatting changes. Changed-screen smoke ≤10 PNG (1440 dark + 375), evidence <50 MB and logs gzip. No Linux/Docker, manual offline caches, extra UI/text review agents, new skips/xfails, weakened assertions, or repeated unrelated full suites. Harness trouble is time-boxed at 30 minutes. Full release matrix only after explicit “release gate”.

Consolidation is incremental. Each round ends with a concrete exact file/table deletion proposal; **owner approval precedes removal**. Keep compatibility launch names/configs, provenance/identity/idempotency mappings and readable history unless separately approved for deprecation. No product deletion is authorized merely by this plan.

The follow-up order is **A.1 → B → C**, separate commit series and L2 each. A.1 implements the approved conditional retirement and listed corrections (GP13–16 and DataFrame). After C L2, integrate all affected local branches into main, then run **one L3** on macOS/Linux in both locales, using an existing Linux image. Large-model Linux checks are explicitly NOT_RUN; GP6 remains the tiny-model regression. No push, branch deletion, package-version change, XERJ update or new VM preparation. Exactly one independent security review is authorized at C's end, scoped to rights/MCP/loop/budgets.

Implementation checkpoint: A.1, B and C are implemented; see [STATUS](STATUS.md) and [STAGE_REPORT](STAGE_REPORT.md) for actual validation, remaining L2/L3 work and measured reference results. The accepted round order is retained above as the decision record. No additional product round is started by the final gate.
