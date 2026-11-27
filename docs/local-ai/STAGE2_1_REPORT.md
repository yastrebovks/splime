# Stage 2.1 — independent findings

Scope: `local-ai-v2.1`, macOS / Python 3.13+, owner Mac M5 Max 128 GiB. No model downloads, Linux, OpenClaw installation, push, version, public release-manifest or XERJ change. Evidence: `qa/evidence/stage2_1`. RED logs include the unchanged installed Stage2 wheel (13 failures), targeted backend/UI failures and the initially absent overhead budget. New lifecycle proof exercises existing END recovery rather than inventing a product failure.

## 1 — sandbox and dependencies

| Golden / command | Result |
|---|---|
| `python qa/golden/gp41_docker_sandbox.py` | PASS: real Docker stdlib execution; zero dependency-preparation tasks; typo refused before PyPI |
| `python qa/golden/gp40_model_import.py` | PASS: rejected paths, independent managed copy, actual inference, retained source/catalog |
| `pytest tests/personal/test_stage2_1_security.py` | RED → PASS: stdlib/legacy resolver, separate typo consent, concrete values, metadata-only path guards |

Standard-library names/submodules, including `_io`, `__future__` and other underscore names, are removed before PyPI requirement parsing and resolution and previewed as **standard library, not installed**. Similar spellings require separate explicit consent. Every weakening names the exact hosts, source→target/mode, old/new or removed limit, capability, image and root identity. Settings, Function/Agent review, task and trace share these strings. Folders use validated rows; SDK retains JSON. Import paths reject relative/non-GGUF names, hidden private locations and links in every path component before content reads; anchored no-follow directory descriptors close the parent-link race. Invalid GGUF content requires bounded header/metadata reads, never a managed copy. Sensitive-path tests use synthetic private folders and an unopened system-file symlink.

## 2 — process lifecycle and shared qualification

| Golden / command | Result |
|---|---|
| `python qa/golden/gp43_model_owner_crash.py` | PASS: 35B+4B → SIGKILL Personal → restart; exact old identities ended, no replay, zero reservation |
| `python qa/golden/gp38_model_qualification.py` | PASS: actual three-model probes, new-home shared result, cancel/restart END |
| `pytest tests/personal/test_stage2_shutdown.py` | PASS: SIGTERM and missing control storage cannot orphan workers |

Recovery remains cleanup-only, keyed by PID/kernel creation time and positive supervisor END. Both old model trees disappeared and available RAM increased; final observation: 23.93 GiB owned RSS → 0, available RAM 49.19 → 53.40 GiB; details in `gp43-owner-crash.json`. macOS mapped/shared RSS is not equal to released physical RAM; the initial arbitrary 40%-of-RSS threshold was a measurement error and is retained in the iteration notes. An interruption of the first full gate reproduced a harness-only startup leak: `__enter__` did not catch KeyboardInterrupt before context ownership completed. The exact abandoned Personal had no model/task children and was terminated with positive END. A new RED→PASS regression covers this case. Startup now handles KeyboardInterrupt/SystemExit, and the scenario census runs in finally on failures too. Harness checks every Personal context and every golden's observed descendants; it asserts END before deleting temporary homes and preserves a home on unproven cleanup.

Successful qualification observations live next to the model cache, keyed by stable hardware, pinned runtime archive/build identity, model/projector/template hashes and explicit resource configuration. Home paths, display names, imported IDs and volatile free RAM are excluded. Shared observations confer no job, approval or execution rights. The historical B2 aggregate identifies 58 orphan golden trees but retains no individual identities; it cannot independently prove the origin of each historical tree. The current hard-crash and lost-storage proofs pass without product orphans.

## 3 — interface and data

| Golden / command | Result |
|---|---|
| `python qa/golden/gp44_stage2_1_data.py` | PASS: readable MCP alias/version, real stdlib proposal, confirmed unused-draft deletion, cached-file upload |
| `node --test tests/stage2-1.test.mjs` | RED → PASS: fields, terminal panel, code hash, summaries, picker and adaptive polling |
| `python qa/golden/browser_stage2_1.py` | PASS: real owner decisions/upload; 1440 dark / 375; ru-RU; axe critical/serious 0; six PNG |

MCP names persist as `agent_coordinator` with collision suffixes; descriptions pin the version and immutable ID. Delegations display **Reporter · v1** while internal aliases retain authority. Browser upload and all existing model transfers are mutually fenced by the same owner, including a second check at acquisition. Model steps summarize calls/questions; terminal runs hide stale waiting controls. Code approval asks **Run this proposed code in the sandbox?** and shows the version hash. Generated drafts group/filter by Agent+run; bulk deletion checks references again under dispatch locks, needs exact-list consent and is idempotent. It removes Library entries while retaining immutable source/history for audit; used/active/referenced drafts are retained and deleted versions cannot regain approval. One-shot tasks show **Approved for this run**; empty Inputs show **—**. The English GGUF picker uploads bounded SHA-bound chunks through the existing owner boundary, retains manual paths and source files, and removes only its own staging copy after successful managed setup.

## 4 — injection signals

| Golden / command | Result |
|---|---|
| `python qa/golden/gp32_stage2_a.py` | PASS: 41 positives / unchanged 26 negatives through direct and real string/object/list projections; actual native rendered delimiters |

NFKC and zero-width/bidi removal precede detection. JSON/XML call forms and long base64/hex blocks are flagged. Original string leaves are also scanned, so serialization cannot hide structured JSON instructions inside a note or error. Encoded blocks are never decoded or executed; original tool data is preserved inside the existing untrusted framing. Added the three reported cases plus twelve other cases. No new false positives in the frozen negative corpus. Signals do not replace tool scopes, Ask or owner approval.

## 5 — splime overhead

| Measurement | Result |
|---|---|
| Headless idle, 300 s before → after | RSS 92.1 → 92.6 MiB; CPU 0.744 → 0.424 s; children 0 |
| Visible idle Home, 300 s | RSS 96.3 MiB; CPU 0.414 s (0.14% of one core); 9 threads, 0 children, 0 maintenance polls; exactly 20 session requests; Chrome process excluded |
| Cold Personal process/new home | 1.13 s to authenticated readiness; OS file cache warm; no global purge |
| One warm-model Agent run | 1.53 s total = 0.639 s native + 0.188 s Function + 0.707 s controller/dispatch; Personal RSS +0.25 MiB; peak supervisor RSS 92.0 MiB; 4 children including excluded model/Function leaves |
| `python qa/golden/gp45_personal_overhead.py` | PASS in final gate: idle RSS 92.3 MiB, CPU 0.267 s/300s; heartbeat20, maintenance polls0, children0 |

Empty model/Agent monitors now sleep on events: zero maintenance polls without work. UI keeps fast active updates (300/500 ms), slows idle Models/Agents to 5 s and suppresses hidden-page requests. Home retains its session/identity heartbeat. The golden repeats five idle minutes with the Home heartbeat cadence and enforces measured +20% RSS/CPU thresholds, thread limit, zero children and zero idle maintenance polls. Root `AGENTS.md` records the budget: RSS 121189172 bytes, CPU 0.497079091 s/300 s, at most 10 threads; measured visible-Home RSS/CPU +20%. `gp45-overhead.json` is the final complete sampler; `agent-overhead-after.json` retains the earlier corrected reference; the earlier agent sampler hit an exiting-process race and its partial peak is not an accepted measurement. Timing subtraction is observed controller/dispatch overhead, not a microbenchmark of Python instructions.

## 6 — final gate and delivery

| Gate | Result |
|---|---|
| One `python -B qa/golden/run_macos_full.py --with-docker` | PASS: 46 golden checks; SDK 4568 PASS / 33 existing SKIP / 5 warnings; server 1188 PASS; Console 1075 PASS; 58.30min; no later subsets |
| Local integration | Integrated locally: SDK/server main, Console developing; local-ai-v2.1 retained; no push |

Implementation: 73 minutes in four windows (MSK): 15:18–16:09 (51 min), 16:18–16:26 (8 min, stdlib/harness), 17:28–17:36 (8 min, monitor lock), 18:10–18:16 (6 min, string projection). L1 checks overlapped these windows. Final full verification: 58.30 minutes, 2026-11-26T15:15:47.677332+00:00 → 2026-11-26T16:14:05.523258+00:00; golden 15.24 min, SDK 39.46 min, server 3.44 min, Console 9.34 s. Earlier full attempts are retained: attempt1 7.99 min incomplete, attempt2 64.68 min FAILED, attempt3 37.35 min incomplete.

Attempt1 was interrupted to add private stdlib cases and exposed the harness startup leak documented in section 2. Attempt2 passed all goldens/server/Console, but SDK deadlocked on rolled-back answers; it was aborted for faulthandler stacks. Immediate monitor wake exposed Agent→Store versus outer Store→Agent inversion. A bounded RED test forces that interleaving; maintenance now releases Agent immediately when Store is occupied. Attempt3 was interrupted for the real serialized-note RED in section 4. Those incomplete/failed invocations are not counted as PASS. The final invocation includes both fixes.

The 33 existing skips require assembled/prior-schema bundles. The five remaining warnings are two intentional legacy-import deprecations, two duplicate-member adversarial ZIP fixtures and a fork-in-threaded-process warning from the inherited-ticket test. No new skip/xfail or warning suppression. The synthetic native-wire idle fixture now supplies a complete state, removing its old background KeyError. Initial memory-ratio, exiting-process sampler and concurrent wheel-reinstall measurement errors remain in evidence; only corrected complete measurements are accepted.

Open issue: individual origins of the historical 58 orphan trees cannot be reconstructed; current ownership proofs pass. New weights, Linux and OpenClaw are NOT_RUN by scope. No new source deletion list. Existing untracked Console `artifacts/` is preserved.

Evidence: [full invocation](../../../qa/evidence/stage2_1/full-results.json), [acceptance](../../../qa/evidence/stage2_1/acceptance-summary.json), [browser](../../../qa/evidence/stage2_1/browser.json). Screens: [sandbox values](../../../qa/evidence/stage2_1/sandbox-values-1440.png), [folders375](../../../qa/evidence/stage2_1/folder-rows-375.png), [code Ask](../../../qa/evidence/stage2_1/code-ask-1440.png), [terminal run](../../../qa/evidence/stage2_1/terminal-run-1440.png), [generated drafts](../../../qa/evidence/stage2_1/generated-drafts-1440.png), [GGUF picker](../../../qa/evidence/stage2_1/import-picker-1440.png).
