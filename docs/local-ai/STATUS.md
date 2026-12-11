# Local task-model round (candidate)

The Task Models completion candidate now includes ten real executors and additional ASR profiles; completion acceptance is tracked in the requirements matrix. The current matrix and real image/TTS/background/rerank, opt-in semantic search and task OpenAI/MCP checks are in `qa/evidence/personal-0.7-complete-20261204/`. Earlier Must-slice acceptance follows. Acceptance is recorded in `qa/evidence/task-models-0.7/full-results.json` and the round report; the first complete invocation is retained under `attempt-1/`. No versions, release manifest or publications changed. See [TASK_MODELS](TASK_MODELS.md). Linux CUDA acceptance remains an owner hardware check.

# Release 0.6.1

Patch release for concurrent Console Worker reads and worker connections. Schema 54 is unchanged. SDK/server/Console release identity is coordinated; previous 0.6.0 evidence remains historical. See `docs/releases/release-notes-0.6.1.md`.

# Release candidate 0.6.0

The coordinated SDK/server/Console candidate is 0.6.0 (schema 54). Release-gate results, compatibility and remaining NOT_RUN checks are recorded in `Release/release-0.6.0-report.md` at the workspace root. Publication and production deployment are separate owner actions.

# Current local AI status

GPU round is complete and integrated locally: SDK/server `main`, Console `developing`; `gpu-support` retained. One complete macOS/Docker invocation PASS in61.87min:46 golden, SDK4638 PASS/33 existing SKIP/5 warnings, server1188 PASS, Console1083 PASS. Earlier complete failure retained; neither invocation interrupted, no subsequent subsets or push. Metal4B/35B is verified by native layers, owned buffers and independent IOKit counters; live rescan and driver/backend/runtime-bound qualification work. Linux GPU/CUDA build acceptance remains NOT_RUN pending the owner report; logic uses attributed real fixtures. GP22 ×30 PASS, permanent invalid-answer diagnostics and event-based DataFrame completion added. See [GPU_REPORT](GPU_REPORT.md).

Stage2.1 follow-up is complete on SDK/server main and Console developing. One complete macOS/Docker invocation PASS: 46 golden, SDK4591 PASS/33 existing SKIP/5 warnings, server1188 PASS, Console1079 PASS; 56.90min. Two earlier complete failed invocations retained; none interrupted. No follow-up subsets or push. See [STAGE2_1_FOLLOWUP](STAGE2_1_FOLLOWUP.md).

Stage2.1 is complete and integrated locally: SDK/server `main`, Console `developing`; `local-ai-v2.1` retained. One complete macOS/Docker invocation PASS: 46 golden checks, SDK 4568 PASS/33 existing SKIP/5 warnings, server 1188 PASS, Console 1075 PASS; 58.30min. No subsequent subsets or push. The harness startup-interruption defect is reproduced/fixed; all original58 orphan identities cannot be retrospectively recovered. See [STAGE2_1_REPORT](STAGE2_1_REPORT.md).

Stage2 is complete and integrated locally: SDK/server `main`, Console `developing`; `local-ai-v2` retained. **One complete macOS invocation PASS, including Docker:**43 golden checks, SDK4530 PASS/33 existing SKIP, server1188 PASS, Console1069 PASS;49.59min. No subsequent test subsets, push, version/public release-manifest change or XERJ update. Six SDK warnings, including the synthetic-fixture idle-thread warning, are recorded explicitly. New HF weights, OpenClaw E2E and GP18 external-CDN mode remain NOT_RUN. See [STAGE2_REPORT](STAGE2_REPORT.md).

Previous v1 delivery: A.1, B and C are implemented and integrated locally: SDK/server `main`, Console `developing`; `local-ai-v1` is retained. The single authorized L3 is complete; original failures and passing targeted corrections are listed separately. No push/publication, package-version/release-manifest change, XERJ update or VM preparation. See [STAGE_REPORT](STAGE_REPORT.md) for actual results.

| Ready now | Entry point |
| --- | --- |
| Trusted owner Python, typed inputs/JSON results, immutable approved Function versions | `splime-personal --home /absolute/home serve`; Setup → Library → Functions → Home |
| Worker/native unified history, reviewed dependency locks and END-aware cancellation | Tasks; `client.cancel(run)`; Console Cancel |
| One canonical Function/Agent MCP, stdio and scoped loopback HTTP | `splime-functions config --client cursor --home /absolute/home`; Integrations |
| Hardware, fit terms, 19 approved text profiles + one embedding, portable consented cache | `spl hardware`; Setup; Models |
| Concurrent resident llama.cpp processes, LRU with Agent pins, visible queues, native tools, slots/cache and exact END | Models; Resources CPU/GPU/context/slots |
| Strict object generation and approved Function model access | `client.models.generate(..., schema=..., thinking="on")`; Function → Model access; [Personal guide](../../PERSONAL.md#structured-output-and-function-model-access) |
| Versioned Agents, durable questions/Approvals, trace, shared budgets, native/worker tools and cross-model delegation | Library → Agents → Home; `spl agent run NAME 'PROMPT' --home /absolute/home`; [guide](../../AGENTS_GUIDE.md) |
| Computer qualification, provenance imports and scoped loopback OpenAI API | Models → Qualify / Import; Integrations → Model API |
| Generated/external code in versioned Docker profiles; one-shot Agent proposals | Setup → Docker; Settings → Advanced; Function/Agent editor; [Docker guide](../../PERSONAL.md#generated-and-external-python-docker) |

After selecting chat/embedding profiles explicitly reapply and save **Balanced**: model selection never silently changes the host policy. Current measured Mac: Qwen3.5-4B, Qwen3.6-35B-A3B, gpt-oss-20b and Qwen3 embedding. Five frozen Agents: 4B 5/5 quick tasks; 35B 8/8; gpt-oss 8/8 on this corpus. These numbers are not general quality guarantees. Earlier admission/harness failures remain in evidence.

Correction round: tool output is delimited untrusted data with instruction flags; Deny returns a tool result without resetting the run budget. The editor requires side-effect confirmation for automatic Function access; Functions default to `side_effects:true`. Model compatibility separates total capacity from currently available memory; caches show In cache / Verifying. One canonical user guide lives at `spl/AGENTS_GUIDE.md`.

Limits: trusted owner Python runs with your account's permissions, not a sandbox; its Resources are admission/accounting, not strict OS limits. Generated/external Python uses versioned Docker limits with explicit owner consent for each weakening; no trusted-host fallback. Exact HTTP(S) proxy supports bounded HTTP/1, not arbitrary protocols; Full network is the explicit owner-risk option. Source Docker Functions currently run locally in Personal/MCP, with generic-worker export refused. No generic shell/file/network tools are supplied; review approved Functions' own source. Unknown END retains holds/carved budgets and stops further effects. Restart preserves approvals but does not replay active work. Delegates may use different resident models with one root budget; advanced worker/old pinned definitions use the SDK. Old native stdio stays Function-only, Advanced/VM scopes remain separate. Other model/platform combinations remain unmeasured. XERJ remains rc.100. The 0.6.0 release candidate replaces the former development version labels.

Historical pre-Stage2 follow-up gate: **one complete macOS invocation PASS**, first attempt (`python qa/golden/run_macos_full.py`): 32 goldens, SDK4168 PASS (+33 existing SKIP,34 Docker deselected by AGENTS), server1188 PASS, Console1024 PASS; no later subsets. Cold 35B/4B Agents each called get_note once under65GiB; transient admission waits in cancellable Queued, proven pre-dispatch refusals never become Unknown. Cache verification reports progress and can be cancelled; list/detail polling and live trace disclosure/focus/selection pass in Chrome. Eight before/after PNG, axe critical/serious0. SDK/server are locally on main, Console on developing; no push. GP18 external mode remains NOT_RUN by owner instruction. See [ROUND_FOLLOWUP](ROUND_FOLLOWUP.md), the prior [ROUND_CORRECTIONS](ROUND_CORRECTIONS.md), and historical [STAGE_REPORT](STAGE_REPORT.md); earlier failures were not relabelled.
