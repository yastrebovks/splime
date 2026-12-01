# Real Personal golden paths

Run from the project root on macOS:

```sh
SPL_GOLDEN_EVIDENCE="$PWD/qa/evidence/round-a1" qa/golden/run_all.sh
```

The wrapper uses normal uv dependency resolution with editable current SDK/server sources, context support, the official MCP client and declared pandas/openpyxl regression dependencies. It keeps source changes visible without a wheel-cache refresh. It creates no manual offline cache. To use an already installed SDK/server/MCP environment, set `SPL_GOLDEN_PYTHON=/absolute/path/to/python`. No VM, image, Docker or Linux setup is involved.

Each GP starts real CLI processes with a fresh temporary Personal data directory and calls public HTTP APIs. Processes and temporary data are cleaned up on exit. GP9 publishes and calls through a real local server and two daemons. GP7 uses the official MCP client and the exact configuration returned by Personal. No recorded responses or synthetic execution receipts are used.

- `gp1_python.py`: setup/version/path/idempotency.
- `gp2_function.py`: source intake, schema/defaults, approval, two inputs, persisted history and idempotency. The browser smoke separately exercises the actual `.py` picker.
- `gp3_error.py`: real exception, message and user frames.
- `gp4_dependencies.py`: real numpy install/progress, then a fresh per-function environment with networking disabled through the installers' official offline/no-cache flags.
- `gp5_cancel.py`: process-tree cancellation under five seconds, timeout and bounded logs.
- `gp6_model.py`: catalog consent, first-download pause/resume, verified weights/runtime, real streamed answer, performance-core threads, actual Metal layer offload and cancellation. A verified product cache makes later runs fast; a warm-cache run does not claim to retest interrupted downloading.
- `gp7_mcp.py`: approved-only schemas, actual stdio call and MCP task history.
- `gp8_crash.py`: kill Personal, restart, Interrupted and no live worker.
- `gp9_sdk.py`: SDK publish → remote call → 42.
- `gp9_dataframe.py`: real Core JSON/CSV/XLSX transports → categorical encoding 3×4; run with pandas 2.2.3 and separately 3.1.1.
- `gp10_signatures.py`: nullable/optional, nested containers, Literal, unannotated JSON, private helpers, source order and named type refusals.
- `gp11_results.py`: standard-library/numpy/pandas/pydantic result conversion, nonfinite logging and unsupported values.
- `gp12_process_errors.py`: sys.exit(0/7) fails with its exit code; missing-import dependency guidance.

GP1–8 were RED (missing APIs) before implementation. GP9 already passed and remains the existing regression baseline. Initial results are in `qa/evidence/runtime-r1/red.json`.

First GP6 downloads the approved 491 MB Qwen2.5 0.5B GGUF and 17 MB official macOS arm64 llama.cpp archive from the bundled catalog. Downloaded product files remain in the normal model cache; evidence contains only bounded summaries and compressed logs. No other models are needed. Each warm-cache GP takes less than two minutes.

For the changed-screen browser smoke, use an environment with the current SDK/server and Python Playwright:

```sh
uv run --no-project --with-editable './spl[context]' --with-editable ./spl-server --with mcp==2.3.0 --with playwright==1.65.2 python qa/golden/browser_smoke.py
```

It uses existing Google Chrome (`SPL_CHROME` can override its path), actual setup/upload/execution/model APIs, 1440 dark and 375 touch, and writes exactly eight final PNGs. It does not install a browser or create a gallery. `SPL_GOLDEN_EVIDENCE` can select another output directory.

Rounds A/A.1 (cases added before implementation, with RED evidence):

- `gp13_registry_functions.py`: frozen real R1 data → Core Object versions, backup/read-back, conditional projection retirement, corrupt-home refusal/reason, no effect replay, latest-approved default alongside a draft, pinned/latest, approval, restart and revocation.
- `gp14_registry_mcp.py`: official clients on old native stdio config and scoped loopback Streamable HTTP; real sync/async execution, idempotency, unapproved-tool denial, Origin/bearer/revocation checks; canonical config and consented client installation with a private backup and no disclosure of unrelated config values.
- `gp15_registry_worker.py`: the same exported Personal Function → SDK publication → real server/worker, called by MCP over stdio and Streamable HTTP; async status/result/idempotency, uv lock review/new unapproved version, one Personal history query including stdio/SDK/HTTP worker Runs.
- `gp16_worker_cancel.py`: real queued cancellation, running process/child END, lost contact → cancel_unknown without replay, explicit owner reconnect/late confirmation, official MCP splime_cancel.

A.1 changed-screen smoke (existing Chrome, no model/runtime downloads):

```sh
SPL_GOLDEN_EVIDENCE="$PWD/qa/evidence/round-a1" "$SPL_GOLDEN_PYTHON" qa/golden/browser_registry.py
```

It exercises latest-approved selection while a new draft awaits approval, canonical route redirects, actual version creation/approval/history, an unchanged old result and a new result, HTTP connection create/close/revoke, pinned mobile reading, and reviewed dependency locking that creates a new unapproved version. It retains one before image plus seven after PNGs (1440 dark and 375 touch), without a gallery. The configuration's bearer token is closed before any screenshot. GP14 covers malformed HTTP initialization/session allocation; GP15 starts two independent MCP processes concurrently with one operation ID and checks that the server journal contains exactly one additional remote run. Legacy Advanced's installed wrapper/secret-pipe discovery is covered by `tests/personal/test_stdio_packaging15.py` (explicit metadata-only execution fixture); it is not a real VM qualification.

`qa/golden` in the workspace is a compatibility symlink to this versioned directory inside the SDK repository. Run from the workspace as before. The SDK/server services helper is versioned here as `cluster_support.py`; `qa/repro/support.py` remains a compatibility symlink. Always set `SPL_GOLDEN_EVIDENCE="$PWD/qa/evidence/round-a1"` for this round; never overwrite historical evidence.

A.1 L2 uses a built/installed wheel with `pytest -o pythonpath=`, the full changed-component suites on macOS, and these goldens. Only date/number/process parsing changes trigger targeted ru_RU runs. The single requested L3 belongs after C and local integration; no Linux/VM qualification is implied by A.1.

Round B (GP17–21 were RED before product implementation):

- `gp17_hardware.py`: real machine readings, CLI/SDK and stored real worker profile; explanatory fit terms for 20 profiles.
- `gp18_model_cache.py`: consent refusal, actual embedding download, two Personal homes sharing a configured disposable product cache, deletion and validator-bound resume/SHA256. It never removes the user's main cached models.
- `gp19_persistent_model.py`: two actual generations on one process, memory while idle, bounded idle unload and positive process END.
- `gp20_prompt_cache.py`: measured warm TTFT improvement and cache tokens; erase/zero reuse for another session, owner and cache-off.
- `gp21_native_tools.py`: actual native `add` call plus schema/unknown-tool rejection. `SPL_LOCAL_AI_PROFILE` selects a qualified chat profile; default qwen3.5-4b. No response mocks.

B requires the explicitly approved model downloads through product consent, not only GP6's tiny model. Use `qa/evidence/round-b`; Linux large-profile tests are deferred to the single final gate and will be reported NOT_RUN. `browser_models.py` is the bounded compact-table/Advanced layout regression; captures only absent named images. The Services helper keeps only redacted bounded logs on failure, never home/config/environment copies. See STAGE_REPORT for the original full-run failures and targeted final results.

## Round C

All GP22–27 scenarios were committed RED before implementation.

| Scenario | Real path |
| --- | --- |
| GP22 `gp22_agent_tool.py` | SDK → Agent → approved native Function → 42, complete trace/correlation; embeddings inside an active Function fit CPU admission |
| GP23 `gp23_agent_approval.py` | Exact human proposal → restart → Approve → continuation; Deny without dispatch |
| GP24 `gp24_agent_budgets.py` | Steps/tokens/time/tool-call exhaustion; serial child carved from shared budget |
| GP25 `gp25_agent_rights.py` | Unapproved Function refusal, revocation during approval wait, unexported-tool injection |
| GP26 `gp26_agent_cancel.py` | Real native and real server/worker processes; Cancelling → proven END → Cancelled |
| GP27 `gp27_agent_mcp.py` | Official MCP stdio/HTTP client, pinned Agent-only connection, revoke; old config remains Function-only |

`evaluate_agents.py` runs five frozen reference Agents: 8 fixed tasks each on Qwen3.6-35B-A3B and gpt-oss-20b, plus 5 quick 4B cases. It uses actual pandas Functions, chained arithmetic, an approved three-document corpus with real Qwen embeddings/citations, a failed Function and delegation. Instructions/checkers were committed before results. It explicitly applies the product Balanced preset after selecting chat+embedding profiles. No prompt/checker tuning follows results; earlier harness/admission failures are retained.

`SPL_GOLDEN_EVIDENCE="$PWD/qa/evidence/round-c" "$SPL_GOLDEN_PYTHON" qa/golden/browser_agents.py` checks the actual create/approve/Home/decision/answer flow, keyboard and mobile overflow. Six PNGs, 1440 dark and 375 touch; no gallery. Run on the current installed SDK/compiled UI. Unit authority/restart/unknown-END/budget regression checks are `spl/tests/personal/test_agents.py`. The sole independent C security review and fix verification are recorded in STAGE_REPORT.

## Final integrated L3

Use the installed wheel with `SPL_GOLDEN_PYTHON` on both platforms and both locales. On Linux set `SPL_GOLDEN_LINUX_TINY=1`: the wrapper explicitly reports GP18–27 NOT_RUN (the authorized large-model exclusion), runs GP1–17 including both GP9 scripts, and requires a real Qwen2.5 0.5B answer and cancellation in GP6. This is a runner selection, not a new pytest skip/xfail. GP6's Linux runtime is the consent-bound official llama.cpp b12722 CPU archive for the actual architecture (arm64 19 MB / x64 23 MB); the published macOS catalog is preserved. Original project mounts stay read-only except evidence. No models are downloaded for B/C on Linux.


The L3 tablet follow-up is `node qa/golden/console_touch_regression.mjs` from the
workspace root with `SPL_UX_SESSION`, `SPL_PLAYWRIGHT_MODULE`, `SPL_AXE_MODULE`,
`SPL_CHROME` and an explicit `SPL_DENSITY_OUT`. It checks Console Overview, Runs,
Run detail, Workers and Registry at768 touch and1440 fine, light/dark, ru-RU/de-DE,
without PNG capture. The live owned UX stack supplies real SDK Runs; assertions
cover overflow, contrast/axe, density, keyboard and focus. Its RED evidence
precedes the two authorized tablet CSS fixes; do not repeat the full browser
matrix for these corrections.

Correction round (L2): GP17 separates total capacity from current available memory; GP23 Deny continues with the same budget. GP28 runs 35B/4B agents sequentially and concurrently, plus generation switching. GP29 measures the injected-note case independently on35B, gpt-oss-20b and4B, recording actual answers/dispatches. GP30 checks CLI discovery, malformed config and one canonical guide. `browser_corrections.py` covers editor confirmation, model choices/status refresh, Setup and task labels at1440 dark/375 touch. Run each using `python qa/golden/<script>.py`; model profiles already approved by the owner are reused from cache.

GP18 defaults to a throttled loopback HTTP server serving the already SHA256-verified embedding weights and runtime archive from the product cache. An explicit FixtureTransport dependency is injected only by the in-process harness; production HTTPS/host/address restrictions stay enabled. Product consent, fresh transfer, cross-home reuse, deletion, pause, Range resume and final SHA256 all run normally in a disposable cache. No cached prerequisite means FAIL, with no external fallback. `SPL_GOLDEN_NETWORK=1` selects the optional real-CDN variant only for an owner-authorized release gate; the correction round records that network variant as NOT_RUN.

One final macOS invocation: use the Python environment containing the current built SDK/server wheels, set `SPL_NODE` if needed, then `python qa/golden/run_macos_full.py --with-docker` for the owner-authorized Stage2 final gate. It runs all goldens followed by complete SDK (including Docker), server and Console sets sequentially; gzip logs and exit status are retained. Without explicit `--with-docker`, Docker actions are not authorized and the B8 goldens fail before contacting Docker.

Stage2 A: GP32 freezes26 positive and26 negative EN/RU instruction examples and renders the actual pinned llama.cpp template to prove the untrusted delimiters survive. GP33 uses real Function versions and launcher/browser codes. GP24 now separates answer timeout from active seconds; GP28 asserts human queue reasons/position. `browser_stage2_a.py` covers real sign-in recovery, live human trace continuity, exact side-effect revisions and375 wait settings (4 PNG; axe on every captured screen). `run_macos_full.py --components sdk console` is the A L2 (unchanged server excluded); omit `--components` for the final full SDK/server/Console invocation. GP31 still proves accepted v1 is merged into delivery branches and allows the owner-requested local-ai-v2 working branch.

A6 restart/resume browser: `python qa/golden/browser_setup_recovery.py` with the same browser evidence/axe environment; no additional PNG. It verifies the stable setup action and real cached resume after restarting Personal.

Stage2 B1: `python qa/golden/gp34_resident_models.py` proves actual35B/4B generation overlap, summed reservations, LRU with cached gpt-oss20B, pinned Ask and cancellation before dispatch. `browser_stage2_b1.py` checks actual resident lists and persisted manual limits/lowering confirmation (1440/375,2 PNG). Model preparation requires files already in cache by default.

Stage2 B2: `python qa/golden/gp35_cross_model_delegation.py` freezes4B→35B delegation, an opaque Function value (one call), exact shared counters and parent→child cancellation during real native generation. `browser_stage2_b2.py` checks the1440/375 editor, pair estimates and retained version pins without additional PNG. Python boundaries cover lineage, double settlement and revoked child/ancestor rights.

B2 shutdown follow-up: GP23 requires clean SIGTERM exit and a native END checkpoint before restart; GP35 also proves both resident model processes ended before temporary-home cleanup. Process tests cover lost control storage without orphaning a worker. Queued parent runs inherit the delegate reason and clear automatic-start text during cancellation.

Stage2 B5: `python qa/golden/gp36_agent_questions.py` asks for an unknown complete confirmation code, restarts Personal, answers with the owner SDK, and checks exact continuation. The official MCP HTTP client proves wrong-connection refusal and idempotent answers. `browser_stage2_b5.py` covers free-text, live draft/focus/selection retention, cancellation and1440/375 axe (one PNG). Python boundaries separate questions from Function approval, stale IDs/digests, expiry/revocation, rollback and late cancellation.

Stage2 B3 (RED before product changes): `python qa/golden/gp37_structured_output.py` covers schema-only nonces on cached35B/4B/gpt in both thinking modes, owner SDK and Agent output, scoped Function model calls with exact lineage budgets, cancellation and early worker exit requiring Python/native END. Boundary tests reject invalid output, unsupported schemas, unapproved model access and Python below3.13; missing new SDK module is recorded separately from behavioral failures.

B3 browser: `python qa/golden/browser_stage2_b3.py` checks versioned Function model permissions, mobile thinking/schema controls and the exact validated Agent JSON result. Three1440/375 PNG and axe checks; the first obsolete heading selector failure is retained separately. Task capability tests also prove exact recovery END, zero native usage before dispatch and no capability resurrection.


Stage2 B4 (RED before implementation): `python qa/golden/gp38_model_qualification.py` qualifies cached35B,4B,gpt20B with actual tools/schema off/on, timing/RSS, runtime/build/configuration/hardware identity and cold load/unload END. It also executes the public CLI and cancellation. Lease/GPU boundary tests cover pinned Agents, older accepted requests, ordinary queued requests, cancellation, exact recovery identity and canonical offload facts after the64KiB raw-log cap. `python qa/golden/browser_stage2_b4.py` checks the live qualification and Agent warning at1440 dark/375 touch, axe critical/serious0; two PNG. A fixture runtime is never reported as qualified.


Stage2 B6: `python qa/golden/gp39_openai_api.py` uses official openai3.59.0 against real loopback Personal/native models: plain, stream+usage, function calls, schema-only nonce, embeddings, wrong/model/operation scope, active revocation and midstream disconnect with proven END. No external API calls. `browser_stage2_b6.py` tests real scoped create/error/config/hide/revoke1440 dark/375 touch, axe0, two PNG captured only after hiding bearer configurations. Boundary tests cover token namespaces/expiry, closed parameters, queue caps, cancellation before stream iteration, numeric/tool parsing, queued embeddings and exact recovery END without replay.

Stage2 B7: `python qa/golden/gp40_model_import.py` imports the approved cached Qwen2.5 0.5B into a separate managed copy, checks metadata/owner lineage, real constrained generation, observed runtime, restart and another nonce, then removes only the managed files and proves catalog/source retention. The test never downloads new weights. `browser_stage2_b7.py` covers actual preview/consent/copy/provenance/removal at1440 dark/375 touch, retained focus/draft, axe0 and two PNG. Boundary tests cover source identity/symlinks/FIFO/splits/nonfinite metadata, bounded HF framing/timeouts, unknown geometry and lock-free profile reads. B6 integration follow-ups cover active connection rotation, separate exact config-copy actions and loopback clients without environment proxies.

Stage2 B8 (RED before implementation): with `SPL_GOLDEN_DOCKER=1`, `gp41_docker_sandbox.py` runs real strict Docker boundaries, a world-writable fixture mounted read-only then explicitly read-write, OOM, cancellation, hard owner restart without replay, tiny consented binary dependency installation, and actual4B Agent code proposal → Ask → Docker result/error/trace. `gp42_sandbox_network.py` checks the actual isolated bridge/TLS helper: exact allowed host, refused redirect/Host/SNI and blocked direct traffic. Boundary tests cover pinned Engine identities/lost ACK/unknown END, immutable profile consent, binary dependency locks, revocation of one-shot grants and hostile proxy requests. Test fixture upstream trust/addresses are constructor-only wiring, never a production HTTP or environment override.

`browser_stage2_b8.py` uses the installed SDK/UI, `SPL_AXE_MODULE` and normal evidence environment. It checks rejected/unconfirmed and accepted defaults, mobile Docker readiness, an actual generated Function run from Home, decimal-comma CPU normalization, separate Agent automatic consent and full-source Ask with focus preserved. Four after PNG at1440 dark/375 touch, plus two retained before PNG; no gallery or Linux run. The final Stage2 gate combines B8 L2 and all components with `--with-docker`; no subsequent subsets after a green result.

Stage2 final gate2026-11-26: `run_macos_full.py --with-docker` PASS in49.59min:43 golden checks, SDK4530 PASS/33 existing SKIP, server1188 PASS, Console1069 PASS. No follow-up subsets. B8/attempt1 and attempt2 retain failures/interruption; current full-results.json is the complete green invocation. Six SDK warnings (including an incomplete synthetic native_wire idle fixture) are documented in STAGE2_REPORT; no warnings or skips were suppressed.

Stage2.1 (`local-ai-v2.1`, L2): extend GP32 to 41 positives /26 unchanged negatives, including real string/object/list tool-result projections; GP38 proves shared qualification in a genuinely new home; GP40 adds metadata-only bad-path refusals; GP41 executes stdlib-only Docker code without a dependency helper and refuses suspicious names before PyPI. GP43 loads cached35B+4B, SIGKILLs Personal, restarts and checks exact old END, memory return, zero reservation and no replay. Every Personal context and golden asserts no owned live processes before temporary-home cleanup; failed cleanup preserves its controls.

GP44 tests readable Agent MCP/version mappings, real generated-draft provenance, exact-consent/idempotent cleanup and bounded SHA-bound upload of the already verified cached file. Cleanup is Library deletion with immutable audit retention; owner/used/referenced/active drafts are not candidates. GP45 measures300 idle seconds including Home's session heartbeat cadence, enforces the recorded +20% RSS/CPU budget and zero idle children/maintenance polls, then measures a real Agent run with model/Function leaf RSS excluded. Thresholds live in `fixtures/personal_overhead_budget.json` and root AGENTS.md. `browser_stage2_1.py` checks real owner decisions/picker, concrete profile rows, terminal trace and cleanup at1440 dark/375 under ru-RU, six PNG and axe critical/serious0.

Final command: `SPL_GOLDEN_EVIDENCE=/absolute/evidence SPL_NODE=/absolute/node PYTHONDONTWRITEBYTECODE=1 /absolute/python -B qa/golden/run_macos_full.py --with-docker` from SDK. It executes every golden and full SDK/server/Console sequentially. After a green complete invocation, update documents/integrate branches only; no test subsets. No external model downloads, Linux or OpenClaw in Stage2.1. See `docs/local-ai/STAGE2_1_REPORT.md` for actual results and measurement limits.

Stage2.1 follow-up: underscore stdlib names (`_io`, `__future__`, `_collections_abc`) are classified before PyPI requirement syntax. GP41 executes them in Docker. A real interrupted startup exposed harness ownership loss; `test_stage2_1_harness.py` reproduces it with a disposable real process. Personal startup now reclaims its process on KeyboardInterrupt/SystemExit; every scenario's census runs in finally, and temporary controls survive failed END verification. The intentionally interrupted first full gate is retained separately.

Stage2.1 attempt2 exposed monitor/answer lock inversion during rollback. `test_stage2_1_monitor_lock.py` holds an outer Store transaction and forces the monitor interleaving; acquisition must complete within an explicit timeout. Maintenance never blocks on Store while retaining Agent. Installed-wheel rollback/question/budget targets pass; the complete final invocation is repeated after this repair.

Stage2.1 final gate2026-11-26: one complete macOS `--with-docker` PASS in58.30min; 46 golden checks, SDK4568 PASS/33 existing SKIP/5 warnings, server1188 PASS, Console1075 PASS. No follow-up subsets. attempt1/3 are intentionally interrupted and incomplete; attempt2 FAILED on SDK lock inversion. Current full-results.json is the authoritative complete green invocation. No warning suppression or new skips.

Stage2.1 follow-up: GP44 requires a native repeated identical proposal after Deny, exactly one approval request and one Library draft; the repeated refusal is tool data and spends the same budget. GP38 now checks Runs well in a fresh default home against the real shared cache without copying the resource policy. GP32 adds short encoded instruction markers and block-YAML calls; payloads are never decoded and previous negatives remain unchanged. Changed-screen smoke checks human limits/byte hints, no empty code arguments and the accessible GGUF file name. L2 starts only after every modification and is never interrupted to add changes.

GP17 accepts a measured speed only with a current shared successful qualification and confirmed END, and still requires Not measured when no current observation exists. This follows Stage2.1 shared-cache semantics; its previous unconditional fresh-home assertion is retained in the follow-up RED log. The first complete follow-up invocation was not interrupted and is archived as FAILED.

GP22 retains arithmetic/embedding run and task checkpoints; its one-call arithmetic request is explicit while exact count, result42, embedding1024 and lineage assertions stay unchanged. GP45 records denied samples separately and requires positive bounded process END; live/unproven samples fail. A supervisor RSS sample and sampler-thread END are mandatory. No budget threshold changes. Both failed complete follow-up invocations are retained; neither was interrupted.

Stage2.1 follow-up final gate: one complete macOS/Docker PASS, 46 golden, SDK4591 PASS/33 existing SKIP/5 warnings, server1188 PASS, Console1079 PASS; 56.90min. No subsequent subsets. Earlier complete failed attempts retained; no full invocation interrupted.

## GPU round

GP22 permanently saves raw text/reasoning, finish reason, original tool-call
arguments and usage, the last rendered prompt and native slot state on invalid
model completion. It still requires result42, one tool call, embedding1024 and
lineage. Empty final content is Failed; an empty assistant tool-call turn remains
valid. The correction round repeats GP22 thirty times on the installed Mac wheel.

GP47 runs cached Qwen3.5-4B and Qwen3.6-35B-A3B with identical Off/Auto requests;
it requires native layers, owned Metal buffers **and** independent IOKit device
memory counters, records tokens/s,
preserves the loaded process/session across rescan, and checks a real qualification
becomes stale after GPU Off. It is a macOS scenario. Linux parsing/backend cases
use attributed real output excerpts in `tests/personal/fixtures/gpu/SOURCES.json`;
these are logic checks, not a Linux hardware acceptance.

### Linux NVIDIA owner acceptance

Install the reviewed wheel in a Python3.13+ venv (not editable), then run from the
SDK checkout with that venv's Python:

```sh
SPL_GOLDEN_EVIDENCE=/absolute/evidence python qa/golden/gp_gpu_linux.py --output /absolute/gpu-linux-report.json
```

The script measures **CPU (Off), Vulkan and official CUDA** separately on cached
Qwen3.5-0.8B. Each sample saves tokens/s, backend/variant, native layers and owned
`nvidia-smi --query-compute-apps` VRAM proof. An impossible backend records NOT_RUN
with its driver/architecture/software reason, rather than FAIL. A missing cached
file also records NOT_RUN; no transfer occurs by default. Rescan must preserve the
loaded process and session.

Downloads require separate, explicit flags:

- `--allow-download`: missing model weights (533 MB) and CPU/Vulkan archives
  (up to 38 MB each). Every file still passes product SHA256 verification.
- `--allow-cuda-download`: the compatible **llama + cudart pair**, independent of
  model consent. Before transfer it prints both exact byte counts and SHA256 and
  the total: 814,934,755 bytes (12.8 x64), 668,988,989 (13.5 x64), or
  779,706,911 (13.5 arm64). Only a compatible loaded NVIDIA driver is needed;
  no toolkit or compilation. No CUDA archives are downloaded or run on Mac.
- `--build-cuda`: separate Advanced source download (up to 128 MiB), local
  compilation and cached model GPU load check; requires your own toolkit/compiler.

No flag is implied by an unanswered question. The report is INCOMPLETE when a
measurement is NOT_RUN. Send back `gpu-linux-report.json`; Linux NVIDIA remains
**NOT_RUN** in GPU_REPORT.md until the owner supplies real hardware evidence.
No driver/system package installation, sudo, or CUDA execution on Mac occurs.

GP48 uses the installed wheel, CLI and public owner APIs to verify that reviewing
the pair, incomplete consent and Rescan cannot start a transfer. It also checks
the persistent, timestamped hardware receipt. Linux GPU logic L1 runs separately
in a read-only Docker mount; this does not replace real NVIDIA acceptance.

The official runtime identities, sizes, SHA256 and MIT provenance are pinned in
[`gpu_runtime.py`](../../src/spl/personal/gpu_runtime.py), not public release
manifests. Source archives have no upstream tar SHA256: the complete recursive Git
tree is pinned/verified before building and the fetched tar SHA256 is recorded in
the build fingerprint. b12722 also has official Linux CUDA assets over200 MB;
none are downloaded in this round. Windows, MLX, OpenVINO and third-party runtimes
are outside this implementation (OpenVINO remains a future candidate).

GPU final gate2026-11-27: one complete macOS `--with-docker` invocation PASS in
61.87min;46 golden, SDK4638 PASS/33 existing SKIP/5 warnings, server1188 PASS,
Console1083 PASS. GP22's final consecutive series is30/30 PASS. The first complete
failed invocation remains in `qa/evidence/gpu/full-attempt-1`; GP18's explicitly
injected loopback runtime now survives backend refresh, the closed MCP component
set matches its pins, and unrelated Function actions do not read CUDA controls.
No invocation was interrupted and no test subsets followed the green gate.
See [GPU_REPORT](../../docs/local-ai/GPU_REPORT.md) and its Linux owner instructions.


Personal UX/Chat (2026-11-30): GP50 model preferences and total-fit filtering,
GP51 first-run/server step, GP52 real cached multi-turn chat/restart/END/context,
GP53 loopback-only remote chat/privacy, GP54 desktop install/start/handoff/reuse.
`browser_personal_ux_chat.py` supplies the accessible Models controls, safe Markdown,
actual edit/resend and hidden-route polling assertions. Chromium/Chrome and Python
Playwright must already be installed; this runner never installs a browser.
The testing interpreter also needs the SDK test dependencies, `mcp==2.3.0`,
the OpenAI client and an existing axe-core script (`SPL_AXE_MODULE`). Standalone
Node checks use SPL_NODE/PATH and skip explicitly if Node is absent.
The runner checks these prerequisites before the long Personal suite.
For the bounded owner-approved round, run
`python qa/golden/run_personal_ux_chat.py` with the testing interpreter.
It runs only Personal, the specified goldens, changed-screen smoke and the
existing Linux image's desktop checks; it does not run server/Console suites.

Iteration 2 adds GP55 per-chat settings/native sampling and actual Metal↔CPU,
GP56 canonical Agent chat/whole-turn history/Ask-Deny restart/remote opt-in and
invalid-tool failure, and GP57 distinct loopback server failures including TLS.
GP53 also exercises length-limit Continue and provider removal.
`browser_personal_ux_iter2.py` checks settings, Run on, inline approval and provider
confirmation at1440/375 in both themes, including keyboard input and axe.
Eight PNGs are kept (1440 dark and375 light); the iteration1 browser still runs
without extra screenshots. The existing network-disabled Linux image runs the new
non-UI tests and GP54 against the candidate wheel. Node uses SPL_NODE, then PATH;
standalone Node checks explicitly skip if neither provides an executable.

UI polish / 0.6.3: GP58 preserves the Continue action through restart/export.
`browser_ui_polish.py` checks pinned composer geometry, stream-follow/reader
scroll preservation, Jump to latest, settings keyboard focus, collapsed and
expanded Agent turns, model primary action and editor save with collapsed limits.
It checks 28 cells (1440/375, both themes, seven states), axe and overflow.
`python qa/golden/run_ui_polish_release.py` is the single bounded final command:
artifact hashes/identity, complete macOS golden/SDK/server/Console with Docker,
offline Linux tests/personal + GP54, then the three Personal browser suites.
It requires the already built candidate under `Release/release-0.6.3`, the existing
Debian QA image and cached model/runtime/container images. Linux installs candidate wheels and the approved pinned QA dependencies from a
read-only local wheelhouse, without network. Nothing is published.


GP59 (`gp59_composer_focus.py`) checks the real loopback provider path: Enter/completion focus, typing before HTTP acceptance and during streaming, disabled duplicate Send/Enter, deliberate focus elsewhere, Stop/Regenerate/Continue and retained drafts. No screenshots or model downloads.

`run_ui_polish_release.py` now runs `preflight_release_env.py` on macOS and `linux_ui_polish.py --preflight-only` before the complete macOS gate. Preflight checks runtime/test/context requirements, pip consistency, native OpenAI imports, pinned uv, Node/Git and an actual browser launch. Linux installs only the approved pinned test/runtime/context dependency closure from `Release/release-0.6.3/qa-wheels-linux`, offline in a disposable existing image; no image build. Then full macOS, Linux Personal/GP54 and all three existing browser matrices run in one sequence.
