# Stage 2 — implementation and verification

Order: A → B1 → B2 → B5 → B3 → B4 → B6 → B7 → B8. Branch: local-ai-v2; no push, version or public release-manifest changes. Python 3.13+; no Linux qualification.

Part sections retain the state and timing at their own gates; current delivery and outstanding verification notes are in Final acceptance below. Iteration-window estimates include RED/L1 when coding and targeted verification were not separately timed; full gate durations are measured wall time.

## A — independent findings

| Scenario / command | Result |
|---|---|
| GP32, 26 EN/RU positives + 26 negatives, actual pinned template | RED → PASS; signals do not alter/block the data |
| GP33, exact side-effect version approval and independent launcher codes | PASS; code-rotation defect RED in auth unit and original bundle |
| GP24, separate answer timeout; GP28, cold 35B/4B queue labels/position | PASS |
| Targeted Python / UI / ru_RU UI | 117 / 191 / 4 PASS; additional clock/control targets122 PASS |
| Real browser: recovery, live trace, side effects, wait editor375 | 4 screens plus setup-recovery browser PASS; axe critical/serious0; focus/selection retained;4 PNG |
| Part L2: run_macos_full.py --components sdk console | PASS:34 goldens; SDK4231 PASS,33 existing SKIP,34 legacy Docker deselected; Console1028 PASS |

Changes: instruction signals are visible in tool_view/trace; data is retained inside explicit untrusted delimiters. Human queue reasons name resources/occupants, position and automatic start. Active seconds cover generation and Function execution; model readiness, queue and human waits are separate. Queue timeout defaults30min, answer timeout24h, both versioned/configurable; expiry is checked before dispatch and on exact proposal decisions. Function details show side effects. Trace has local human time, step, arguments/result/signals/usage; raw JSON is under Raw. Runtime setup has its own state/cancel action. Interrupted setup recovers to stable Needs setup across repeated restarts, with a resume action. Each code remains valid for60s independently and single-use; rejected sign-in restores the form.

Notes: initial Function UI RED fixture lacked input_schema; corrected and re-run against the original installed bundle (4 real RED failures). A non-finite timeout input is rejected earlier by existing strict JSON validation; the integer-only wait test now uses a finite fraction. One RED dispatch probe was changed to terminate explicitly after proving dispatch was reached; its owned process was stopped. GP31 now verifies the accepted v1 remains merged in delivery branches while allowing the explicitly requested local-ai-v2 working branch. No assertions weakened or new skips.

L2 attempt1 was stopped with SIGINT after2589 PASS,11 existing SKIP,0 FAIL when inspection found missing setup-restart recovery; it is not a passing gate (Console1028 PASS). New recovery RED:2 failures; extended GP18 fails on the recorded setup checkpoint. Fixed and63 clock/control targets pass. The restart golden initially generated new installation IDs; its harness now retains the same IDs across restarts. Original logs are retained.

Open: none in A; later parts are not implemented. Evidence: qa/evidence/stage2/A (gzip logs,4 PNG, <1MB). Timing: initial RED/implementation/L1 wall window28.4min; recovery RED/fix/L1 about5min (iteration windows, not pure coding time). Separate full verification: attempt1 interrupted19.8min; attempt2 **38.06min PASS**, SDK32.32min. Final Stage2 gate remains pending.


## B1 — resident native models

| Scenario / command | Result |
|---|---|
| GP34 resident models, actual native intervals | RED → PASS;35B+4B overlap3.836s,31.212GiB reserved /65GiB; distinct processes,8 threads each |
| GP34 LRU, Ask pin, queued cancellation | PASS; third cached profile evicts older idle4B, keeps35B; Ask model survives idle timeout; cancelled queued request never dispatched |
| GP19/20/28/32 affected lifecycle/cache/cold contention/render | PASS |
| Python targets / UI / real browser |125 PASS initially;44 final boundary targets PASS;192 UI PASS;1440+375 browser axe0,2 PNG |
| Part L2: run_macos_full.py --components sdk console | PASS:35 goldens; SDK4238 PASS,33 existing SKIP,34 legacy Docker deselected; Console1029 PASS |

Changes: separate llama.cpp processes/request locks/slots, one summed reservation and common admission calculation for models and Functions. Auto residency uses selected models and approved Agent choices against the preset; Resources Advanced supports0 Auto or1–8, with confirmation below current use. Threads share that allowance and leave room for a calling Function. Viewing model details does not change selection. Idle LRU respects every live Agent pin, including human waits; unknown END never becomes an idle eviction candidate. Process checkpoints restore conservative holds, then reconcile only a positive supervisor END; no inference/effect replay. Pins and approved model choices apply only after their DB transaction commits.

Notes: existing hand-built reservation fixtures now include actual loaded state; a Resources fixture includes the new field. Exact assertions remain. The closed MCP functional inventory explicitly includes both new modules (the first targeted inventory check failed before this addition); it still rejects missing/extra files. No new skip/xfail, versions/public release manifests unchanged. Cache-only golden setup refuses missing local model files unless the separate network gate is explicitly enabled. No code/data deletion is proposed.

A further RED exposed physical-memory pressure not triggering idle LRU when N/policy still had headroom. Eviction now also samples current available RAM, without subtracting the OS reserve again.7 B1 boundary tests PASS. The first RED fixture also retained a mock during cleanup; corrected and re-run against the old installed code, still RED. L2 attempt1 was intentionally interrupted after all35 goldens passed; its logs are retained separately.

Open: none in B1. Timing: RED/implementation/L1 about25min of wall windows (excluding full gates); first L2 attempt11.48min interrupted, not PASS; repeat **39.24min PASS**, SDK33.38min. B2–B8 and the final gate remain pending. Evidence: qa/evidence/stage2/B1. The later B8 network contract is now decided: isolated exact-host HTTP(S) proxy; other protocols require Full network.


## B2 — cross-model delegates

| Scenario / command | Result |
|---|---|
| GP35,4B coordinator→35B private-note reader | RED → PASS; exact random marker, one Function call |
| GP35 root counters / parent cancellation / two-model shutdown | PASS:4 steps,1940 tokens,2 calls=own+child; both Cancelled with END; both model processes reaped |
| GP23 restart and native shutdown | RED → PASS; SIGTERM reaches service.close; END precedes launcher exit |
| Boundary/clock/Function targets; UI; ru_RU; browser1440/375 |98 final Python PASS;17 UI;4 ru_RU;3 browser checks, axe0, no new PNG |
| Part L2: run_macos_full.py --components sdk console | Third invocation PASS:36 goldens; SDK4245 PASS,33 existing SKIP,34 legacy Docker deselected; Console1033 PASS |

Changes: different-model delegates retain one root budget and fresh rights. Editor/review show version/model and distinct-profile pair memory, including known undownloaded catalog facts. Delegated prompts/models are visible in trace; the parent inherits the child's queue reason, cleared on running/cancellation. SIGTERM/SIGINT now use the owned shutdown path; supervisor finally reaps its child even if control storage fails.

Verification notes: attempt1 rejected valid child prose and found a superseded Console same-model assertion (updated under B2); SDK interrupted, not PASS. Attempt2 passed GP35 but GP23 exposed abrupt SIGTERM cleanup; SDK interrupted, Console1033 PASS. Both attempts remain archived. A generic read_value probe guessed42 without a Function call; retained as a model limitation, not a pass. The final oracle checks an opaque note marker without imposing prose grammar.58 orphaned golden model trees with dead parents/missing control directories were ended by exact process identity; available RAM26.6→66.0GiB. This resolved a later capacity wait; admission was not bypassed. No repository deletion is proposed.

Open: none in B2; later parts and final gate pending. Timing: RED/implementation/L1 about43min of wall windows; full attempts10.49min and9.73min FAIL/incomplete; third invocation **38.69min PASS**, SDK32.20min. Evidence:qa/evidence/stage2/B2 (including signal/storage REDs and orphan-cleanup.json).


## B5 — durable clarifying questions

| Scenario / command | Result |
|---|---|
| GP36, question→restart→SDK answer→continuation | RED → PASS9.1s; complete random code, one question/call |
| GP36 scoped official MCP client | PASS; other connection refused; duplicate answer records/continues once |
| Python boundaries / UI |20 new /140 affected PASS after late-cancellation RED;5 new UI PASS |
| Real browser1440/375 | PASS, axe critical/serious0; typed text/focus/selection retained;1 PNG |
| Part L2: run_macos_full.py --components sdk console | Repeat PASS:37 goldens; SDK4265 PASS,33 existing SKIP,34 legacy Docker deselected; Console1039 PASS. Attempt1 FAIL retained. |

Changes: versioned opt-in ask_user, bounded choices/free text, durable pending identity and separate wait clock. Personal, owner SDK and canonical scoped MCP answer the exact saved question; answers are delimited data, not Function approval. Child questions remain within exported root lineage. DB rollback cannot start continuation. Function-only/worker adapters keep their capabilities; an older worker Function named splime_answer is not hijacked by an unavailable control. The question publication transition preserves a cancellation ACK.

Notes: initial color task returned “You chose violet.” and normalized the synthetic suffix. The final task explicitly asks for a complete confirmation code; the exact random-value oracle remains. Failed attempts are retained; no hidden retries or alternate terminal states. B8 owner chose exact HTTP(S) proxy, direct traffic blocked; TCP-to-IP is future only. No repository deletion proposed.

Follow-up: first L2 exposed question routing of inputs without dataset and an obsolete FormData stub without has(). An added RED regression now passes; the event handler accepts unrelated inputs, and the fixture uses real FormData while preserving all alias/pin assertions.70 affected UI checks and the1440/375 browser pass, axe0; no visual redesign.

Open: none in B5; B3–B8/final gate pending. Timing: initial RED/implementation/L1 about12min of wall windows; first full38.49min FAIL, follow-up about4min; repeat39.93min PASS. Frozen code: SDKc436da9/Consolecafe940. No date/number/process parsing changed, so no additional ru_RU run. Evidence:qa/evidence/stage2/B5.


## B3 — structured output and task-scoped model calls

| Scenario / command | Result |
|---|---|
| GP37,35B/4B/gpt20B schema-only nonce, thinking off/on | RED404 →6/6 PASS, no schema-free fallback |
| GP37, owner SDK / structured Agent / Function35B in Agent4B | PASS; off/on4 steps,1258/1651 tokens,1 Function call; Function59 tokens once |
| GP37, cancellation / early Python exit / refused scope | PASS; Python/native END; os._exit(0) Failed and background model Cancelled |
| Python / ru_RU / UI / browser |77 boundary PASS;176 affected PASS;58 ru_RU;18 UI;1440/375 axe0,3 PNG;43 guard follow-up targets PASS (overlap) |
| Part L2: run_macos_full.py --components sdk console | Repeat PASS:38 goldens, SDK4343 PASS,33 existing SKIP,34 legacy Docker deselected; Console1044 PASS |

Changes: owner SDK/authenticated generate endpoint; nested native json_schema.schema, explicit thinking and strict bounded object validation. Agents pin schema/thinking and use an explicit budgeted final JSON turn after tools. Function versions approve finite chat-profile/call/token scopes; the stdlib task facade has no owner credentials and charges the existing Agent lineage once. Queue waits are separate/bounded; Python and every accepted model request need END. Restart is cleanup-only, with exact process identity. Generic worker export refuses model scope; Python3.13+ is enforced.

Retained findings: initial35B thinking exhausted2048 tokens. One request now reserves up to half its cap (maximum512) for reasoning, without raising the total or retrying. An assistant prefill rejected final schema output; an explicit final user turn fixes it. Watcher/acceptance I/O failures have narrow cleanup/known-END cases. The first full gate failed on an old __new__ fixture missing the new guard map: normal initialization and explicit unscoped fixture state are fixed; queue/dispatch-once assertions remain. The prior3.10 diagnostic assertion now matches the required3.13 minimum. Browser's obsolete Answer selector was corrected to Result. No skips, assertion weakening or repository deletion added.

Open: B4/B6–B8/final pending. Timing: initial RED/implementation/L1 about41min of wall windows; first full41.40min FAIL, guard follow-up about2min, repeat40.75min PASS. Evidence:qa/evidence/stage2/B3; failed gate in attempt1. Native protocol sources: [response format/reasoning budget](https://github.com/ggml-org/llama.cpp/blob/b12722/tools/server/server-common.cpp), [server API](https://github.com/ggml-org/llama.cpp/blob/b12722/tools/server/README.md). B3 measurements do not claim B4 qualification.


## B4 — qualification on this computer

| Scenario / command | Result |
|---|---|
| GP38 native35B/4B/gpt20B tools + schema off/on | RED404 → PASS; all Runs well on these probes |
| GP38 CLI / cold load-unload / cancel / crash-restart | PASS; exact END, no probe replay; fresh SDK request succeeds |
| Python / affected / ru_RU / UI / browser |44 final boundary /96 affected /10 ru_RU /16 UI PASS (overlap);1440/375 axe0, two PNG |
| Part L2: run_macos_full.py --components sdk console | Repeat PASS:39 goldens497.68s; SDK4355 PASS,33 existing SKIP,34 legacy Docker deselected; Console1048 PASS |

Changes: target-profile qualification shares the existing model owner/admission, waits for pinned Agents/requests and supports cancellation. Results persist native build/template, runtime/files, actual resources and a static hardware fingerprint; changed configuration marks results stale. CLI/owner SDK use the same operation. The Agent editor warns about absent/stale results while allowing selection. Restart never replays probes; exact positive process/qualification END releases a recovered lease, including before the next request or qualification without a UI read.

| Model | Median TTFT | Median tokens/s | Peak owned process RSS |
|---|---:|---:|---:|
| qwen3.6-35b-a3b | 0.049s | 100.0 | 22.66GB |
| qwen3.5-4b | 0.069s | 118.5 | 3.27GB |
| gpt-oss-20b | 0.166s | 139.9 | 12.48GB |

Runs well uses explicit provisional5s/8tokens/s thresholds over tool/schema-off/schema-on probes, not a general quality score. TTFT excludes load; RSS is not total GPU allocation. Native offload was not positively observed and stays Unverified. Files/runtime readiness is separate from qualification.

Retained findings: corrected RED fixture imports/cleanup; browser harness null/default-selection mistakes retained. Initial complete L2 passed39/4353/1048, then two read-only late-END regressions failed and drove the admission reconciliation fix. Canonical RED2 failures,44 targets PASS30.41s and real GP38 restart PASS57.5s preceded the repeat. No skip, assertion weakening, downloads or product deletion.

Open: B6–B8/final pending. Timing: initial RED/implementation/L1 about16min of wall windows, recovery follow-up about3min; full verification initial42.14min PASS, repeat43.07min PASS. Evidence:qa/evidence/stage2/B4; initial full in attempt1.


## B6 — local OpenAI-compatible API

| Scenario / command | Result |
|---|---|
| GP39, official openai3.59.0 with real cached native models | RED404 → PASS; plain, SSE+usage, tools, schema nonce, embeddings |
| GP39 wrong/scope/revoked token, active revoke, disconnect | PASS; independent token namespaces, cancellation and proven END |
| Final boundary / affected / ru_RU / UI / browser |60 final /134 earlier Python PASS (overlap),68 compatibility PASS;22 ru_RU;12 UI;1440/375 axe0,2 PNG |
| Part L2: run_macos_full.py --components sdk console | Third invocation PASS:40 goldens505.14s; SDK4415 PASS,33 existing SKIP,34 legacy Docker deselected; Console1054 PASS |

Changes: scoped expiring/revocable model tokens and private Python/OpenClaw configurations in Integrations; closed text-only Chat Completions/SSE and embeddings over loopback. Existing B1 processes/admission/queue/END also own embeddings. Strict schemas, native tool/sampling choices and bounded queues are preserved. ASGI disconnect before the first chunk, expiry and revoke drain exact accepted requests; unknown END retains resources/capacity. Recovery retires only records with no-dispatch proof or exact positive process END, never replaying inference.

Passing GP39 latency on4B: cold plain2.774s including2.292s load; warm stream0.149s total, first text0.097s. Single probes, not a throughput claim. Float/base64 embeddings are1024-dimensional. OpenClaw itself is **NOT_RUN**; config shape follows [provider examples](https://docs.openclaw.ai/gateway/config-tools/provider-examples) and [MCP docs](https://docs.openclaw.ai/tools/mcp). Compatibility flags live on models[*], disable unsupported store/cache-key fields and enable proven streaming usage.

Retained findings: initial RED fixture imports corrected before implementation; missing-feature errors separated from behavioral failures. Recovery/cancel/guard and public-error REDs pass. First full retained4 failures/3422 PASS before deliberate interruption: fixed legacy-controller capability handling and an exact two-table migration allowlist, with added atomic rollback REDs. Second invocation was interrupted after40 golden PASS/0 SDK failures to fix a verified OpenClaw config error. Neither incomplete invocation is PASS. No skips/assertion weakening, model downloads or product deletion.

Open: B7 closes shared model-integration follow-ups (connection rotation/history, precise configuration copy buttons, Python proxy isolation); B7–B8/final pending. Timing: implementation about16min and targeted verification about4min (iteration-window estimates); full verification24.86min FAIL/incomplete,9.53min interrupted, **42.83min PASS**. Evidence:qa/evidence/stage2/B6, with attempt1/attempt2 retained.


## B7 — model imports and provenance

| Scenario / command | Result |
|---|---|
| GP40 cached Qwen2.5 0.5B | RED404 → PASS; independent copy, metadata/lineage, real nonce generation, restart/new nonce, managed-only removal |
| Boundary / affected / ru_RU / UI / browser |25 import/API +6 supervisor boundary PASS;130 affected PASS;23 ru_RU and48 UI PASS;1440/375 axe0,2 PNG |
| Pinned public HF metadata | PASS: exact commit,491400032 bytes, matching advertised SHA256; weights NOT_RUN (no new download consent) |
| Part L2: run_macos_full.py --components sdk console | Repeat PASS:41 golden checks (40 scripts), SDK4442 PASS/33 existing SKIP/34 Docker deselected, Console1060 PASS |

Changes: explicit local/pinned-public-HF review and consent, managed copies with whole-file hashes, owner-declared ancestry/license and unsigned label. Bounded metadata drives fit; unknown KV geometry stays Not assessed and cannot load. Embedded/explicit native Jinja is data; projectors are recorded only, text inputs only. Native build/template observations persist, qualification remains separate. Imports share transfer ownership, quota/reserve, native owner/admission and recovery with no replay. Removal rejects active/approved/cross-home references and preserves source/catalog/history. Shared B6 follow-ups:64 active connections, distinct exact configuration-copy actions and Python trust_env=False.

Retained findings: initial missing-feature RED separated from behavioral failures; metadata-body timeout RED fixed with bounded transport cleanup. Browser found an unfocusable scrolling metadata block; a new RED and tabindex/accessible label fix preceded the passing smoke. First L2 stopped after a real GP37 failure (40 other golden outcomes passed;SDK had no failures before interruption): macOS returned EPERM for a group that ended between enumeration and TERM. New RED2 failures, positive-END-only fallback to exact member checks,6 targets and real GP37 PASS59.7s precede a complete repeat. EPERM with a still-live/inaccessible process remains unproven END. No new model weights, product deletion, skips or weakened assertions.

Open: B8/final pending; new HF weight transfer and OpenClaw E2E remain NOT_RUN. Timing: implementation/targeted verification about25min (wall-window estimate); first golden gate558.88s FAIL with SDK interrupted, repeat **47.22min PASS** (goldens522.54s, SDK2301.41s, Console9.01s). Evidence:qa/evidence/stage2/B7.

## B8 — versioned Docker source execution

| Scenario / command | Result |
|---|---|
| GP41 real Docker +4B Agent | RED → PASS18.4s: strict boundaries, RO/RW control, OOM, cancel, crash/recovery, dependencies, Ask → result/error/trace |
| GP42 real isolated bridge/TLS | PASS2.9s: exact host, redirect/Host/SNI refusal, direct traffic blocked, worker/helper END and key cleanup |
| Python / locale / UI |53 boundary cases across targeted runs;211 affected PASS, idle regression RED→10 PASS,15 profile/idle PASS;37 ru_RU;1069 complete UI PASS (overlap) |
| Browser1440 dark/375 touch | Real generated Function result9/END, full-source Ask, separate defaults/Auto consent, retained focus; axe critical/serious0;6 before/after PNG |
| B8 L2 + final gate | PASS:43 goldens, SDK4530/33 existing SKIP, server1188, Console1069; `run_macos_full.py --with-docker` |

Changes: generated/external code routes exclusively through existing DockerNodeRuntime/docker_pool, common admission/task history and owned supervision. Strict defaults enforce non-root, read-only root, dropped capabilities/no-new-privileges, no network/credentials and bounded resources. Immutable profiles/locks, per-weakening confirmations, future-only defaults and manual Owner adoption require new approval. Agent proposals remain Draft; Ask grants one exact call; Auto needs separate version consent. New dependencies always need two reviews; revocation invalidates one-shot grants.

Contract: exact HTTP(S) hosts through an isolated TLS proxy, including redirects/SNI/Host; direct traffic blocked. Private addresses need acknowledgement. Other protocols use owner-risk Full network; TCP-to-IP:port is future only. Binary-only Linux/Python3.13 dependencies use pinned uv, consent before resolution/metadata, then exact wheel/hash/size consent; managed cache reuse, offline container install, no host install/source builds. Exact durable Engine/container END governs cleanup; unknown END retains holds and never replays work. Details/HTTP limits: [PERSONAL](../../PERSONAL.md#generated-and-external-python-docker).

Retained corrections:45 initial feature RED failures, narrow PyPI advisory-header handling, revoked grants, stale previews/public errors, idle write polling and checkbox density. First final attempt:43 goldens PASS, SDK interrupted after a minimal-controller constructor failed; server PASS; Console995 PASS/74 FAIL (73 missing actual module in VM harness, one unrelated action reading Sandbox DOM). Nested feature detection, actual module import and action-specific consent reads fixed these without weakening assertions. Two controller tests/93 affected UI/1069 full UI PASS. Premature attempt2 stopped during early goldens; no PASS claimed. Both attempts remain retained.

Downloads: official pinned Python3.13.18 slim arm6443,324,952 compressed bytes; normal SDK uv0.11.25 dependency~21.8MiB; one consented colorama wheel25,335 bytes, then cache reuse. No new model/VM/Linux download or automatic Docker install. No source deletion proposed. Limits: generic-worker Docker source export refused (local Personal/MCP works); custom images installed/pinned, dependency ABI Linux3.13; HTTP/1 only,4MB requests/16MB responses, no WS/mTLS/pinned certificates. New HF weights/OpenClaw E2E remain NOT_RUN.

Timing: implementation draft~60min overlapped B7; integration/RED/L1 windows09:20–10:11 and10:35–10:44UTC (coding/L1 not separately timed). Full verification: attempt1 **28.97min FAIL/incomplete**, attempt2 early interruption, final **49.59min PASS**. Evidence:qa/evidence/stage2/B8 (<50MB).

## Final acceptance and local delivery

One command on macOS, default locale, built SDK/server and packaged UI, with authorized Docker Desktop:

```sh
SPL_GOLDEN_EVIDENCE=/Users/kirill/Projects/SPL_v2/qa/evidence/stage2/B8 SPL_NODE=/Users/kirill/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node PYTHONDONTWRITEBYTECODE=1 /private/tmp/splime-stage2.Ya86XX/venv/bin/python -B qa/golden/run_macos_full.py --with-docker
```

| Complete set | Result | Wall time |
|---|---|---:|
| Golden (42 scripts, extra GP9 check) |43 PASS |539.10s |
| SDK, including Docker |4530 PASS,33 existing SKIP |2214.85s |
| Server |1188 PASS |212.34s |
| Console, syntax checks + complete tests |1069 PASS |8.90s |

2026-11-26 **10:44:11–11:33:47UTC**,49.59min; all exit codes0. Product freeze: SDKbe5175e, Console08614da. No test subsets follow this green invocation; remaining edits are documentation and local merges. Full results/logs:qa/evidence/stage2/B8/full-results.json and full-*.log.gz.

Open verification notes:33 skips require explicit historical bundles/prior-schema consumers; none were added. Six SDK warnings match B7: five deprecation/intentional archive/fork warnings and one background idle-thread warning from the synthetic `native_wire` fixture omitting `idle_seconds` (test_stage2_b4_lease). Real load records supply that field and real native qualification passed; the fixture warning remains a test-harness cleanup item. The gate passes with these warnings, not warning-free. GP18 external-CDN mode remains NOT_RUN by owner instruction; its loopback transfer/delete/pause/Range/SHA path passes. New HF weights lack consent; OpenClaw itself was not installed/tested. No Linux gate was requested.

Delivery branches: SDK/server `main`, Console `developing`; `local-ai-v2` retained, no push/publication. Package versions, public release manifests and XERJrc.100 unchanged; replace local version labels only when preparing a real release. No new source deletion list.
