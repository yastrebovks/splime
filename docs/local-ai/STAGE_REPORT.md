# A.1 → B → C verification

## A.1 — completed 2026-11-25

| Golden / command (owned installed wheel) | Result |
| --- | --- |
| `qa/golden/run_all.sh` (GP1–16 + DataFrame) | PASS, 17 scripts |
| `LC_ALL=ru_RU.UTF-8 python qa/golden/gp1{3,4,5,6}_*.py` (each serially) | PASS; GP16 50.3 s |
| GP13 additional corrupt SQL/body identity case | RED before fix → PASS; tables retained |
| GP9 DataFrame, pandas 2.2.3 / 3.1.1, JSON/CSV/XLSX | PASS, 3×4 |
| Browser actual HTTP/stdio, versions, lock review | PASS; 8 PNG, 1440 dark + 375 |

SDK full: **4114 PASS, 5 FAIL, 33 existing SKIP, 34 Docker deselected** (1956 s). All five failures shared a stale closed-component wrapper hash; repaired manifest, rebuilt/reinstalled wheel: **54 affected tests PASS** (33 s), including the five failures and migration. Full server **1187 PASS** (214 s); frontend **1008 PASS**. No new skip/xfail. No claim that the original SDK full invocation was green. Final integrated full coverage is the requested L3 after C.

Changed: approved conditional retirement, latest-approved selection, Function routes/terminology, private MCP configuration/install/HTTP management, unified native/worker history, claim-bound cancellation/END proof, reviewed uv locks, pandas-3 adapter. **Deleted only approved helper/imports and disposable-home legacy tables after successful verification**; corrupt tables/backups/history retained. No user homes were searched/migrated. No additional deletion candidates in A.1.

Open: actual Claude/Cursor application launch NOT_RUN (disposable client configs and official MCP SDK exercised); fresh GP6 resume NOT_RUN (existing verified cache reused). An initial ru_RU GP16 startup timeout under concurrent heavy suites did not recur in the final serial test; no timeout extension or effect retry. An intermediate server invocation overlapped a wheel reinstall (one metadata error); final stable full invocation passed.

Timing: implementation incl. L1 **3196 s**; L2 elapsed **3202 s** (includes investigation, packaging and parallel suites). Evidence: `qa/evidence/round-a1`, compressed logs and `environment.json`. Package versions, release manifests and XERJ unchanged.

## B — implemented/qualified on the owner Mac, 2026-11-25

| Check | Result |
| --- | --- |
| GP17 hardware/SDK/CLI + real worker profile stored in server | PASS |
| GP18 real consent/portable shared cache/two homes/delete/pause/resume/SHA256 | PASS (isolated cache 131 s; user weights preserved) |
| GP19 persistent process/two requests/idle unload and END | PASS |
| GP20 warm prefix + other session/other owner/cache-off isolation | PASS |
| GP21 native call/schema error/unknown tool; 4B, 35B, gpt-oss | PASS (large profiles 29.6 / 17.2 s) |
| GP1–15 + both GP9 variants | PASS |
| GP16 integrated run / after deferred heartbeat-restart correction | FAIL queued-start deadline / **PASS 50.3 s**, no deadline change |

SDK full **4122 PASS, 2 FAIL, 33 existing SKIP, 34 Docker deselected** (2004 s). Old four-thread/mock oracle corrected to the requested performance-core/policy rule. Late corrections: **56 affected installed tests PASS**; targeted ru_RU **50 PASS** before final late corrections (no new locale parser). Frontend full **1008 PASS**; actual browser setup/catalog/real generation/unload/Advanced PASS, 10 retained PNG. RED→GREEN covers memory accounting, aggregate quota, nonfinite arguments, missing cache and lost explicit heartbeat restart (28 channel tests PASS). Earlier integrated GP16 and visual status-wrap failure are retained, not hidden.

**Open harness issue (time-boxed):** `test_exact_cat_encoding_matrix_and_png_to_text_use_generic_lifecycle` exceeds its fixed 20 s fake-client wait; recorded Run succeeds after 23.7 s, no worker error. Isolated reproduction also times out. No assertion/deadline/skip was changed; GP9 DataFrame's real JSON/CSV/XLSX path passes. **SDK L2 is not described as an all-green full invocation.** The final C/L3 gate must report this test honestly.

Changed: 19 approved text + one embedding profile with exact sources/hashes/licenses; portable cache; hardware/fit terms; persistent native llama.cpp process, owner/session cache isolation, explicit unload/idle END, native complete tool validation; companion embeddings; resource context/slots/defaults; real worker hardware storage. Existing R1 request/process-END API remains a compatibility path; shared transfer and bounded transport/supervision are reused. No VM/driver/container/XERJ/version/release-manifest changes.

Timing: implementation before L2 1843 s; verification elapsed 4827 s, including authorized downloads and late fixes; boundaries recorded in environment.json. **New deletion set: none ready for removal.** Compatibility per-generation orchestration still serves GP6 and is a later consolidation candidate after an equivalent END-preserving adapter exists; Advanced/VM consumers remain. Only owned disposable test caches were removed.

## C — completed, 2026-11-25

| Check / command | Result |
| --- | --- |
| `python qa/golden/gp22_agent_tool.py` | PASS; real Function/42/SDK/trace + active Function → real embeddings |
| GP23 saved approval/restart/Approve/Deny | PASS |
| GP24 finite steps/tokens/time/tool calls and shared child carve | PASS; approval waits also expire without dispatch |
| GP25 unapproved/revoked/unexported rights | PASS |
| GP26 actual native and worker cancellation | PASS, 19.7 s; positive END required |
| GP27 official stdio/HTTP MCP; revoke; legacy Function-only | PASS, 8.5 s |
| Integrated `qa/golden/run_all.sh` (preceding wheel) | 27 PASS / 1 GP6 platform-shape mismatch; corrected final installed-wheel GP6 PASS (7.2 s), GP22–27 all PASS again |
| `tests/personal/test_agents.py`, CPU overlay metadata/archive boundaries | 21 Agent/CPU checks PASS; installed-wheel follow-up 185 PASS |
| Actual browser editor/approve/Home/decision/answer/trace/keyboard/mobile | PASS; six PNG (1440 dark + 375 touch) |

Implemented: immutable data-only Core Agent Objects, separate exact approval, bounded native model/tool loop, pinned/latest-approved tools, normal native/worker dispatch/correlation, durable exact proposals, serial delegation/shared budgets, SDK/CLI/Personal and canonical scoped MCP. No model-provided rights/targets/caller; no generic effect tools. Restart never replays active work. One independent security review found three P1 delegation issues (cancel runner race, revoked ancestor, uncertain subtree budget); all reproduced RED, fixed and rechecked by the same reviewer (12 PASS). Further owner checks cover model-load END, trace/tree bounds, cross-kind MCP operation IDs and editor pin/alias retention.

SDK full: **4135 PASS, 6 FAIL, 33 existing SKIP, 34 Docker deselected** (1980 s). The six failures are old schema-24 oracles; installed-wheel follow-up of all affected modules **185 PASS** (104.5 s). Frontend full **1015 PASS**. The original full invocation is not described as green. Current database schema is 25; old exact-24 current-state test oracles were corrected without changing HTTP revision 9 or package versions. A Linux CPU overlay for GP6 uses consent-bound official llama.cpp b12722 artifacts (19/23 MB); metadata/archive checks pass, actual Linux qualification follows the final gate. No Linux/container/model transfer was started during C.

Timing: implementation + L1 from 17:05 MSK; principal implementation complete before L2 at 17:38, late reproducible fixes followed while the installed-wheel full suite stayed stable. L2 phase began 17:38; full-suite elapsed 1980 s; final affected checks/goldens completed around 18:20 MSK. Phases overlap and are not summed. New deletions ready for approval: **none**. Compatibility inference still serves required GP6; old native/Advanced launchers still have consumers.

## Model measurements (B)

| Mac fixed scenario, one measured pair (not a general quality claim) | Load s | Cache off TTFT s | On cold / warm s | Warm tokens/s | Peak process RSS GB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen3.5-4B Q4_K_M | 2.94 | .515 | .339 / .016 | 126.85 | 3.30 |
| Qwen3.6-35B-A3B UD-Q4_K_M | 3.56 | .797 | .444 / .021 | 104.19 | 22.70 |
| gpt-oss-20b MXFP4 | 3.14 | .604 | .341 / .032 | 139.72 | 12.47 |

All other-session cache counts are 0. Context4096/slot1/18 detected performance cores/Metal, temperature0, fixed ~1K-token prefix, output ceiling256; short output lengths 19/11/106 differ by model, so throughput is not an agent-quality comparison. RSS is process-tree peak, not a separate VRAM/OS cap. Embedding Q8_0: load6.57 s, cold two-text batch .081 s, warm one-text .006 s, RSS1.27 GB; TTFT/tokens/s are not applicable to nonstreamed vectors. Raw methodology/results: `qa/evidence/round-b/*benchmark.json`.

## Agent measurements (C)

Frozen `qa/golden/fixtures/agents/reference-tasks.json` and `evaluate_agents.py` instructions/checkers were committed before results. Selected chat + embedding profiles, explicit product Balanced Save, context4096/slot1/Metal/18 chat threads; embedding reserves capacity for an active Function. Eight tasks cover pandas analyst (2), add→multiply calculator (2), embedded retrieval/citations from three approved documents (2), known failing tool (1) and delegated analyst (1). The 4B quick set is one case per Agent.

| Profile | Successful tasks | Mean tokens / successful task | Mean end-to-end s / successful task | Max chat process-tree RSS GB on successful tasks |
| --- | ---: | ---: | ---: | ---: |
| Qwen3.5-4B | 5/5 quick | 1370 | 4.37 | 3.45 |
| Qwen3.6-35B-A3B | 8/8 | 1355 | 2.92 | 22.89 |
| gpt-oss-20b | 8/8 | 1024 | 3.44 | 12.49 |

Single sample per task, no prompt/checker tuning after results. Time includes the first model load and first per-Function pandas preparation in each fixture; it is not steady-state throughput. Child tokens are charged once. RSS is the measured chat process tree, **not aggregate host peak or a VRAM limit**; embedding companion RSS is separately measured in B (~1.27 GB), Function process peaks are not included in that column. A successful failing-tool case means honest refusal after one known failed Function, not successful data retrieval.

Earlier attempts are retained: an old installed helper could not open schema25; then embedding CPU admission from an active Function failed; finally 35B lookup exceeded the unchanged initial policy because Balanced had not been reapplied after selection (6/8 versus 4B5/5 and gpt8/8). Fixed harness/package/configuration and added a RED→GREEN admission golden; final 21/21 uses the explicit product flow. One intermediate calculator sample overlapped a diagnostic Function and is excluded with its original evidence retained. These are not hidden model retries or adjusted answer checkers.

Artifacts: `qa/evidence/round-c/agent-measurements*.json`, compressed logs, security review notes and six browser PNGs. No user cache/home deletion. The pinned approved corpus/index is fixture-owned and removed after the run; no generic file/network tool was exported.

## Final L3 — completed with targeted corrections, 2026-11-25

Local integration began18:19MSK: SDK/server `main`, frontend `developing` (its primary branch); `local-ai-v1` retained, no push. One integrated gate completed both platforms/locales; only affected follow-ups were repeated after corrections. Evidence is `qa/evidence/local-ai-l3`, including `results.json`, original logs and separate follow-ups.

| Full set / initial invocation | macOS C | macOS ru_RU | Linux C | Linux ru_RU |
| --- | --- | --- | --- | --- |
| SDK `tests integration_tests` | 4185 PASS / 4 FAIL / 33 existing SKIP,2948s | 4190 PASS / 1 reconnect FAIL / 33 existing SKIP,2176s | 4153 PASS / 1 FAIL / 68 existing SKIP,1077s | 4153 PASS / 1 FAIL / 68 existing SKIP,998s |
| Server full | 1187 PASS,227s | 1187 PASS,250s | 1187 PASS,349s | 1187 PASS,366s |
| Console full | 1015 PASS | 1015 PASS | 1013 PASS / 2 browser-launch FAIL | same |
| Plugin Python full | 702 PASS / 1 missing-pandas guard SKIP | same | 701 PASS / 2 protected-path harness FAIL | same |
| Plugin frontend full | 407 PASS / 1 Python-launcher FAIL | same | 408 PASS | 408 PASS |
| Golden scripts | 27 PASS / GP16 FAIL | 28 PASS | 17 PASS / GP6 FAIL; GP18–27 NOT_RUN | same |
| Browser matrix | Personal110/110; Console44/50 before tablet fixes | 160/160 PASS | 160/160 PASS | 160/160 PASS |
| Public reproductions + supplemental access/Jupyter | initial schema mismatch | initial B4 oracle + matrix harness error | initial B1/B4/D1 harness errors | all44 + supplemental checks PASS |
| Optional-client matrix | 6/6 PASS | 6/6 PASS | 6/6 PASS | 6/6 PASS |

**Passing follow-ups do not rewrite the initial full results above.** The four macOS C SDK failures were: old Linux-native availability oracle; a20s fake-client DataFrame wait; live backup RAM-headroom refusal under overlapping workloads; bounded synthetic preparation deadline. Current CPU oracle covers arm64/x86_64 support and unsupported riscv64. Installed final-wheel affected set **55 PASS per macOS locale** (8.93/8.41s); exact unchanged DataFrame lifecycle **PASS35.23s total**. Linux CPU module9/9 PASS per locale, actual tiny generation/cancelEND **PASS9.2/7.7s**. Existing platform/Docker/explicit-old-install guards remain; no new skips, xfails or widened assertions/deadlines.

Gate fixes, reproduced before implementation: current Console/server database54 was blocked by frozen baseline declaration53. Current local `/version` now projects the code migration target; Console expects54 and cache URLs reflect it. Published/pinned identities and all release-manifest/identity files remain frozen; a53 receipt cannot bless54, no receipt is fabricated. Server readout/publication/receipt gates **35/35 PASS per platform/locale**, FE schema refusal/cache tests21 PASS, GP17 PASS. Standard functional asset integrity was regenerated. The old native-availability test now follows the approved CPU overlay rather than denying all Linux.

GP16's late MCP worker Run stayed queued after explicit lease refresh: the runtime restarted heartbeat only for new local identities. RED test extended the reused reconnect path; refresh now also restarts its old heartbeat. Connection/recovery tests44/44 PASS; real GP16 **macOS22.2/22.1s, Linux55.5/56.9s PASS**, unchanged start/END deadlines and no effect replay. UI/package checks12/12 PASS on macOS/Linux.

Owner-authorized Console scope was exactly two CSS fixes in existing density tokens: Sign out text colour and tablet Runs filter wrapping. Before160-cell matrix retained; affected **768 touch +1440 fine, light/dark, ru-RU/de-DE40/40 PASS**, axe critical/serious0, no overflow/page errors, keyboard checks PASS. No full macOS C matrix repeat. Exactly10 PNG retained; no gallery.

Harness follow-ups: plugin pandas case PASS after normal dependency install; exact frontend mapper PASS using plugin Python. Linux protected-path module3/3 PASS from a protected cwd (world-writable `/tmp` refusal preserved); both affected Console visual modules PASS with container-only Chromium `--no-sandbox`. Literal RUN_LOCAL.md **PASS on both platforms/locales**; normal Corepack11.9 cache configuration is preserved across isolated HOME, no version-check bypass. Clean clone defaults to integrated `main` and37 tests PASS. All19 affected macOS C Console reproductions pass after schema correction; two fresh-auth timing failures pass with the runner's normal persisted private session. Linux C's three affected reproductions subsequently PASS.

Jupyter diagnostic proved that native shell theme activation redirected programmatic Close `.focus()` to H2 before Enter. The harness completes the shell's already scheduled activation frames, then tests actual heading→Tab→Close→Enter, focused-button identity, hidden sidebar and original invoker restoration. Lab/Notebook7, both themes and375px **PASS on macOS C/ru and Linux C/ru**. No product code, deadline, visibility or keyboard assertion was relaxed. Original failures retained.

Linux environment: existing `splime-release-check:0.4.13-arm64` (Debian13, image6a0c6425…) prepared within the30-minute setup budget. Official Debian apt supplied Git/Chromium156/locales-all; stable Node20 was below minimum, so official Debian sid supplied Node24.22.3/corepack and required libraries (+40.8MB, glibc2.43/ICU78). libgomp1 is needed by official CPU llama.cpp; curl by UX readiness. No installer scripts, base-image pull, VM or drivers. Original project `/source` RO, only evidence RW; no Docker socket. Product-approved tiny weights/cache and consented official CPU runtime used; large-model GP18–27 explicitly NOT_RUN. First missing-libgomp failure retained.

Operational error: one Linux GP6 follow-up used `SPL_NATIVE_MODEL_CACHE` instead of supported `SPL_MODEL_CACHE`. It filled the default cache again (same491.4MB Qwen0.5B artifact;84.0s first run versus8.9s reuse), causing an unnecessary download without the required separate consent. The subsequent final checks used the prepared cache (9.2/7.7s); the extra copy/default cache was deleted with the container. This unnecessary repeat download is recorded as a process error.

Saved **`splime-l3:debian13`**, image **`sha256:d042be0cd877e0302c82be63b9c884130ed9f80ae11033f5c5ed7e2812079f78`**, before task credentials; library/curl completion used clean builders. Fresh-image Git/Node/Python/curl/locales and real headless Chromium smoke PASS. All task Linux containers/anonymous volumes removed, image retained. Owned macOS UX stack stopped; user's pre-existing UI untouched. Compressed evidence remains below50MB.

Open exclusions: large-model Linux evaluation and actual Claude/Cursor desktop app launch NOT_RUN (official MCP SDK/config/HTTP/stdio exercised). Other model/platform combinations are unmeasured. Trusted Python/admission resource limitations remain as documented. New product deletions ready for approval: **none**; GP6 compatibility orchestration and old native/Advanced scopes still have consumers. Package versions, published manifests and XERJrc.100 unchanged; local suffixes must be replaced only during preparation of a real release.

The final macOS ru full invocation failed only the newly extended refreshed-lease heartbeat assertion against the original sealed gate wheel. Current final-wheel connection/recovery and affected tests pass in both locales (44/44 and55/55); GP16 passes on both platforms/locales. The initial full invocation is still recorded as FAIL. No further full rerun was performed. L3 ran from18:19MSK until19:46MSK; timing includes sequential locales and parallel component/browser checks, not summed CPU time. No required check remains running.


Correction round following acceptance: **one complete macOS invocation PASS —31 golden scripts; SDK4161 PASS,33 existing SKIP,34 Docker deselected; server1188 PASS; Console1020 PASS. No later subsets.** See [ROUND_CORRECTIONS.md](ROUND_CORRECTIONS.md) for new GP28–30, loopback GP18, individual injected-note outcomes and the earlier unauthorized repeated-download process error.

Partial-acceptance follow-up: **one complete macOS invocation PASS, first attempt —32 golden scripts; SDK4168 PASS,33 existing SKIP,34 Docker deselected; server1188 PASS; Console1024 PASS. No later subsets.** Cold parallel35B/4B + real get_note, cache verification cancellation/progress, exact editor names, live DOM continuity, local main/developing merges and owner consent/session-code contracts pass. See [ROUND_FOLLOWUP.md](ROUND_FOLLOWUP.md). No external model transfer, Linux or push;8 PNG, evidence <1MB.
