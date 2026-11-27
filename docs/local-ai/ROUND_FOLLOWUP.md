# Partial-acceptance follow-up — L2, 2026-11-25

Final one-command macOS gate: **PASS, first invocation, no later subsets**. Command: `python qa/golden/run_macos_full.py` with installed SDK/server wheels and `SPL_GOLDEN_NETWORK=0`.

| GP / check | Final result |
|---|---|
| Full golden / SDK / server / Console | 32 / 4168 / 1188 / 1024 PASS, all exit 0; SDK 33 existing SKIP, 34 Docker deselected |
| GP28 cold concurrent 35B + 4B, 65 GiB, one real get_note per Agent | RED → PASS; peak reservation 26.65 GiB |
| Queue / known pre-dispatch refusal / 22+3 GiB reservation | RED → PASS; cancellation proves END, one tool budget charge |
| GP18 loopback transfer + cancellable cache verification | PASS; external network NOT_RUN per owner |
| Browser golden: editor, live trace, verification list/detail, 375 touch | RED → PASS; exact names, retained open/focus/selection, axe critical/serious 0 on Function editor / Models touch; 8 PNG |
| Side-effect version approval / runtime | 16 PASS; original approved version retained |
| UI targets including string-only app harness | 187 PASS |
| GP31 local merges, owner consent rule, actual session serializer | RED → PASS (GP31) |

Changes: transient resource refusals wait in visible cancellable Queued states, with no accepted-effect replay; known native pre-dispatch refusals fail with a reason instead of Unknown. Model reservations sum bytes once (22+3=25 GiB <65). Chat profiles share one runtime and serialize when CPU/model slots are occupied; chat + embedding reservations remain separate. Cache SHA256 reports bytes and supports cancellation between 1 MiB blocks. Polling continues after commands; unchanged view data does not trigger renders and changed DOM retains reader state. Exact checkbox/confirmation names; side-effect consent only for selected Allow automatically; Has side effects defaults on and changes require approval of a new Function version. Root AGENTS.md requires an answered permission request. ux-stack.sh stores a console-code.sh command, never a preissued Console token; the existing session JSON was updated too.

Delivery: SDK/server → main; Console → developing, local only, verified by GP31. No deletion candidates, push, Linux, external model transfer, version/public-release-manifest changes. Shared caches and the owner's existing UI stack preserved.

Timing: setup/implementation/L1 ~15 min; final gate 22:23:45–23:07:19 MSK, 43.57 min. Evidence: `qa/evidence/round-followup/` (~0.99 MB: RED logs, GP28 observations, 8 PNG, browser checks, full logs/receipt and final-summary.json). Temporary runtime removed; no checks remain running.
