# Personal UX / Chat · 2026-11-30

SDK `main`, local commit only; no push/release or server/Console changes.

- **Controls/Models:** shared checkbox/radio style; one explicit size-labelled download/import action; Vulkan CPU/llvmpipe excluded. Persistent total-size sorting and total-fit filter; visible hidden count/Show all; imported/downloaded models and temporary free-memory pressure remain visible; legacy reference entries are absent.
- **Setup/Devices:** once-per-home wizard, persisted skip/close/finish/dismiss and reopen; existing Python/graphics/Docker/model actions. Optional server test/save reuses connection validation and secret storage, with Console links. Local use remains independent.
- **Chat:** saved multi-turn local/remote conversations; native queue/accounting and proven-END Stop; remote provider settings, streaming and explicit remote label, secret-store keys, no fallback. Edit/resend, regenerate, copy, safe Markdown/code, collapsed reasoning, system prompt, search/rename/delete/export. Context drops oldest complete turns with a notice; summary is explicit. Tools are off.
- **Desktop:** stable interpreter/home, macOS app and Linux desktop entry, one detached service, owner-only single-use fragment handoff erased from history. Optional separate tray/webview, quiet browser fallback, opt-in autostart, shutdown receipt only after proven END.
- **Intuitiveness:** one Finish setup entry, plain next actions, mobile Chat detail and consistent controls. PERSONAL.md updated.

One final command: `.venv_spl/bin/python spl/qa/golden/run_personal_ux_chat.py` from the workspace (or `python qa/golden/run_personal_ux_chat.py` in SDK).

| Check | Result | Wall time |
|---|---|---:|
| RED before fixes | GP50–54 missing API/module; Vulkan CPU, preference race, desktop ownership/END, import consent, webview, TLS and quiet-reopen repros | Logs below |
| Full `tests/personal` | **1910 PASS**, 33 existing SKIP | 1283.7 s |
| GP50–54 (`qa/golden/gpNN_*.py`) | **5 PASS**: Models, first-run/server, cached Qwen3.5-4B chat/restart/END/context, remote stub/privacy, desktop | 38.8 s |
| GP2, 7, 13, 19, 21, 34, 45 | **7 PASS** | 418.6 s |
| Browser (`browser_personal_ux_chat.py`) | **16 PASS**: 1440/375 × dark/light; axe critical/serious **0**, overflow **0**; hidden Chat does not poll | 28.4 s |
| Linux desktop (`linux_personal_desktop.py`) | **PASS**, existing `splime-l3:debian13`, candidate wheel only, project read-only, network disabled, container removed | 10.2 s |
| Separate tray (`measure_personal_tray.py`) | Fallback/notice **PASS**; native steady idle **NOT_RUN**, optional extra absent | 0.6 s |

Final run **29m42s**; previous attempts 21m13s (packaging/migration/stream failures) and 22m26s (missing MCP QA dependency). Total final-verification execution **73m21s**, within 75 minutes. After fixes, affected files: 21 PASS; GP7 PASS. [Exact commands/timings and logs](../../qa/evidence/personal-ux-chat-20261130/final-results.json). Implementation/L1 occupied the interrupted 12:00–19:17 UTC wall window; active implementation time was not separately instrumented. Testing uses the normal candidate wheel. QA tooling added Playwright/OpenAI/MCP and axe; no model, browser, CUDA or image downloads, no OS packages.

**Footprint:** Personal/GP45 over 300 s: RSS **102.7 MiB**, CPU **0.252 s**, 8 threads, 0 children, 0 Models/Agents polls. Tray helper without its optional backend exited after 0.499 s: peak RSS **61.2 MiB**, CPU **0.441 s**; this is startup/exit, not native steady idle. [Measurements](../../qa/evidence/personal-ux-chat-20261130/tray.json).

**Screenshots (8):** wizard [1440](../../qa/evidence/personal-ux-chat-20261130/wizard-1440-dark.png) / [375](../../qa/evidence/personal-ux-chat-20261130/wizard-375-light.png); model setup consent [1440](../../qa/evidence/personal-ux-chat-20261130/setup-consent-1440-dark.png) / [375](../../qa/evidence/personal-ux-chat-20261130/setup-consent-375-light.png); Models [1440](../../qa/evidence/personal-ux-chat-20261130/models-1440-dark.png) / [375](../../qa/evidence/personal-ux-chat-20261130/models-375-light.png); Chat [1440](../../qa/evidence/personal-ux-chat-20261130/chat-1440-dark.png) / [375](../../qa/evidence/personal-ux-chat-20261130/chat-375-light.png).

**Limits / owner checklist:** native tray/webview interaction awaits owner acceptance on macOS and Ubuntu GNOME. Install from a stable venv; click twice, verify one service/sign-in, test tray status/unload/quit during generation, opt into login start then disable/uninstall, reopen the preserved chat. Other provider protocols are deferred; remote Stop cannot prove provider compute/billing stopped, remote context counts are estimates. Chats are bounded to 50 turns/32 KiB per message. Optional backends require OS support; no automatic drivers/Docker/system installation.


## Iteration 2 · 2026-12-01

Implemented per-chat settings/presets/model defaults, fit/reload review and real Metal↔CPU switching; approved Agent turns reuse canonical pins, budgets, untrusted tool results and inline decisions, including restart and remote opt-in. Fixed the nine review findings, portable Node discovery and the optional Jupyter SDK pin. Local SDK commit only; no push/release or server/Console work.

Defaults use profile metadata and publisher non-thinking guidance for [Qwen3.5](https://huggingface.co/Qwen/Qwen3.5-4B) / [Qwen3.6](https://huggingface.co/Qwen/Qwen3.6-35B-A3B); other profiles say application defaults. Context maximum comes from verified GGUF metadata.

One final command: `python qa/golden/run_personal_ux_chat.py` (normal candidate wheel; exact interpreter/environment and commands in [results](../../qa/evidence/personal-ux-iter2-20261130/final-results.json)).

| Check / command | Result | Time |
|---|---|---:|
| `pytest -o pythonpath= tests/personal -q` | **1938 PASS**, 33 existing SKIP, 1 warning | 1288.2 s |
| `qa/golden/gp50`–`gp57` scripts | **8 PASS**: real settings/backend/Agent turns, restart, remote consent, provider removal/length Continue, server errors | 80.4 s |
| `gp2`, `gp7`, `gp13`, `gp19`, `gp21`, `gp34`, `gp45` scripts | **7 PASS**, unchanged idle thresholds | 402.4 s |
| Both `browser_personal_ux_*.py` scripts | **32 cells PASS**, 1440/375 × dark/light; axe critical/serious **0**, overflow **0** | 62.4 s |
| `linux_personal_desktop.py` | **49 tests + GP54 PASS**, existing `splime-l3:debian13`, network off, project read-only, candidate wheel only, container removed | 11.6 s |
| `measure_personal_tray.py` | Fallback PASS; native steady idle **NOT_RUN**, optional backend absent | 0.5 s |

**Timing:** implementation/L1 evidence spans 20:20–21:17 UTC; active coding time was not separately instrumented. Final green execution **30m47s**; first attempt **21m54s** stopped at GP52 because its 1024-token trimming fixture assumed the previous 256-token output default. The fixture now explicitly selects 256 without relaxing success/END/trimming assertions. Two final executions total **52m41s**; final phase including the intervening repair **54m15s**, within 75 minutes. [First attempt](../../qa/evidence/personal-ux-iter2-20261130/attempt-1/final-results.json) retained; no subsets ran after green. L1 also fixed an AI/pin/Store lock inversion (RED→PASS and real shared-slot GP55) and keyboard access to scrollable proposals.

**GP45:** 300 s, RSS **102.6 MiB**, CPU **0.247 s**, 8 threads, 0 children, 0 Models/Agents polls. [Measurement](../../qa/evidence/personal-ux-iter2-20261130/gp45-overhead.json).

**Screenshots:** settings [1440](../../qa/evidence/personal-ux-iter2-20261130/settings-1440-dark.png) / [375](../../qa/evidence/personal-ux-iter2-20261130/settings-375-light.png); Run on [1440](../../qa/evidence/personal-ux-iter2-20261130/run-on-1440-dark.png) / [375](../../qa/evidence/personal-ux-iter2-20261130/run-on-375-light.png); inline approval [1440](../../qa/evidence/personal-ux-iter2-20261130/agent-approval-1440-dark.png) / [375](../../qa/evidence/personal-ux-iter2-20261130/agent-approval-375-light.png). Eight PNGs total, logs compressed, evidence below 50 MB; no model/dependency downloads.

**Limits:** native tray/webview acceptance remains with the owner on macOS/Ubuntu GNOME. Remote Stop proves client transport closure, not provider computation/billing; remote token counts are estimates. `spl-plugin/pyproject.toml` now pins 0.6.2 and is checked/generated by the SDK release identity rules; that sibling directory has no Git repository, so its edit remains on disk outside the SDK commit. No product regressions remain observed within this gate.


## UI polish and release candidate · 2026-12-01

**0.6.3 candidate — NOT READY; final gate FAIL.** Chat now pins the composer and scrolls the transcript with reader-controlled follow/Jump; compact header/actions, settings panel/mobile sheet, Agent summaries with prominent approval, Home entries/recents, compact model metrics/details and collapsed editor limits. Wizard shows the latest result/spinner; token guidance is consistent; confirmations are in-page; no new polling. Continue uses an action marker because current adapters do not advertise verified prefill.

Existing lockstep rules require SDK/server/Console 0.6.3. Server retains the accepted post1 fix; server/Console otherwise change identity/dependency/cache metadata and matching docs only. Schema 54 unchanged. Jupyter is not published; its disk-only pin is 0.6.3 and the owner must put `spl-plugin` under version control.

| Check / command | Result | Time |
|---|---|---:|
| RED → changed-file L1 | 3 FAIL before changes → 61 PASS | 0.30 / 5.94 s |
| GP58; three browser L1 flows | PASS; 16 + 16 + 28 cells PASS, 1440/375 × dark/light, axe serious/critical 0, overflow 0 | 4.6 / 93.5 s |
| Complete macOS `run_macos_full.py --with-docker`, attempt 1 | FAIL: GP41 missing pinned uv; server 1208 PASS/1 FAIL; Console 1084 PASS/3 FAIL (old version docs/projections). SDK 4762 PASS/33 existing SKIP | 69m16s |
| Repair L1 | GP41 PASS (uv installed offline); server 5 PASS; Console 13 PASS. No assertions relaxed | 29.0 / 1.54 / 6.36 s |
| Repeat gate: offline Linux Personal | 1940 PASS, 1 FAIL: image lacks `openai`; 34 existing SKIP, 1 nested-Docker deselected. All 4 new UI tests PASS | 9m26s |
| Rest of repeat gate | NOT_RUN: Linux GP54, macOS full and final browser stages | — |
| GP45, attempt 1 | PASS: RSS 102.6 MiB, CPU 0.260 s/300 s, 8 threads, 0 children, 0 Models/Agents polls | 312.4 s |

**Stop:** C2 says “On a repeated environmental failure, stop and report.” No third attempt or later test subsets. Linux used existing `splime-l3:debian13`, network off, source read-only; container removed. [Exact commands/results](../../qa/evidence/ui-polish-release-20261201/README.md). Implementation/L1 spans 06:51–07:36 UTC (active coding time unmeasured); final phase 07:36:44–09:02:38 UTC **85m54s**, including repair, with **78m42s** actual gate execution. Subsequent work only captured the owner-requested baseline Agent and completed evidence/docs/packaging. Wrapper stdout compression was corrected byte-for-byte; the corrected wrapper was syntax-checked, not rerun.

Screenshots: **3 before + 7 after**, as agreed. Chat [before](../../qa/evidence/ui-polish-release-20261201/before-chat-1440-dark.png) / [after](../../qa/evidence/ui-polish-release-20261201/after-chat-1440-dark.png); settings [before](../../qa/evidence/ui-polish-release-20261201/before-settings-1440-dark.png) / [after](../../qa/evidence/ui-polish-release-20261201/after-settings-1440-dark.png); Agent [expanded before](../../qa/evidence/ui-polish-release-20261201/before-agent-1440-dark.png), [summary after](../../qa/evidence/ui-polish-release-20261201/after-agent-375-light.png) / [details after](../../qa/evidence/ui-polish-release-20261201/after-agent-details-375-light.png); [Home after](../../qa/evidence/ui-polish-release-20261201/after-home-1440-dark.png); [model after](../../qa/evidence/ui-polish-release-20261201/after-models-1440-dark.png); [editor after](../../qa/evidence/ui-polish-release-20261201/after-editor-1440-dark.png). Before: Home lacked direct chat/recent-conversation entries; Models exposed technical/test content inline; the editor showed every budget/advanced field inline. The new Agent before uses the pre-polish 0.6.2 wheel in a fresh isolated session, with trace details expanded. Full automatic matrix saved no extra PNGs.

Native tray/webview awaits owner acceptance. Linux NVIDIA: owner manual RTX 4080 Laptop GPU / Gemma-4-12B / official CUDA 12.8 / 49/49 layers / ≈43 tokens/s passed; scripted CPU/Vulkan/CUDA comparison NOT_RUN. OpenClaw NOT_RUN; Windows unsupported; remote Stop cannot prove provider compute/billing stopped. No push/upload/tag/deploy. [Release report](../../../Release/release-0.6.3-report.md) · [checklist](../../../Release/release-0.6.3-publication-checklist.md) · [runbook](../../../Release/release-0.6.3/RUNBOOK.md).


## Release finish · 2026-12-01 — READY

Owner focus repro was RED → GP59 PASS. The composer remains editable during a turn, Send/Enter is blocked with a hint, submitted text clears synchronously, and drafts typed before HTTP acceptance or while streaming survive readback. Focus returns from Send/Stop/Regenerate/Continue without taking it from another control. GP59 checks two messages with real key events and no intervening click; the unit case also preserves a newer draft on HTTP failure.

**One final command, fully green:** `python -B qa/golden/run_ui_polish_release.py`. [Exact commands, receipts and logs](../../qa/evidence/release-finish-20261201/final-results.json).

| Check | Result | Time |
|---|---|---:|
| macOS / Linux environment preflight | PASS / PASS before full gate | 2.0 / 5.7 s |
| Complete goldens, Docker enabled | 59 scripts PASS (58 GP numbers; two GP9 scripts), GP59 PASS | 20m34s |
| Complete SDK | 4763 PASS, 33 existing SKIP | 49m35s |
| Complete server / Console | 1209 / 1087 PASS | 3m40s / 9.1 s |
| Offline Linux Personal + GP54 | 1942 PASS, 34 existing SKIP, 1 nested-Docker deselection; GP54 PASS. Previous OpenAI HTTP failure now PASS | 10m02s |
| Three browser flows | 16 + 16 + 28 cells PASS; 1440/375 × dark/light; axe critical/serious 0, overflow 0 | 1m39s |
| C1 identity/release-chain/API/static integrity | PASS inside complete suites; lockstep 0.6.3, schema 54 | included |
| GP45 | PASS: RSS 102.5 MiB, CPU 0.255 s/300 s, 8 threads, 0 children, 0 Models/Agents polls | included |

**Time:** implementation/environment/L1 wall window 12:39–13:15 MSK (active coding time not separately measured). Successful L1: GP59 7.4 s, 8 UI tests 8.5 s, 28 browser cells 35.5 s. Final gate **13:15:39–14:41:27 MSK, 85m47s**, one execution; no later test subsets. Evidence/docs/packaging followed.

`qa/golden/preflight_release_env.py` checks declared test/runtime/context pins and mandatory suite/golden imports, pinned uv, Node/Git, Chromium+Playwright+axe, free disk and host caches/models/runtime plus Docker's pinned sandbox image. OpenAI 3.59.0 was already declared; MCP 2.3.0 and Playwright 1.65.2 are now test-extra pins. [Linux wheelhouse](../../qa/evidence/release-finish-20261201/wheelhouse.json): **84 wheels / 159997500 bytes (160.00 MB)**, official PyPI with cache reuse, within 200 MB. Existing Debian image unchanged; source/wheelhouse read-only, network off, containers removed. No model/CUDA/image downloads.

Existing **10 before/after PNGs above remain unchanged; 0 new PNGs**. Private server and the known native desktop/NVIDIA/OpenClaw/Windows/remote Stop/prefill limits above remain explicit in release notes. **spl-plugin remains outside Git**; the owner must track its disk-only pin; Jupyter is not published. [Release report](../../../Release/release-0.6.3-report.md) · [checklist](../../../Release/release-0.6.3-publication-checklist.md) · [runbook](../../../Release/release-0.6.3/RUNBOOK.md). Local commits and artifacts only; publication/image build/tags/push/deploy await a separate owner command.
