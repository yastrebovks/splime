# Stage2.1 — short follow-up

| Check / command | Result |
|---|---|
| `python qa/golden/gp44_stage2_1_data.py` | PASS: Deny → identical native repeat → automatic refusal; one approval request/draft |
| `python qa/golden/gp17_hardware.py`, `gp38_model_qualification.py` | PASS: real cache; fresh default home Runs well, no policy copying or repeated probes |
| `python qa/golden/gp32_stage2_a.py` | PASS: 47 positives /30 negatives; original 26 negatives unchanged |
| L1; `python qa/golden/browser_stage2_1.py` | PASS: 176 backend, 40 installed ru-RU, 30 UI, 3 sampler tests; six PNG, 1440 dark/375, axe0 |
| `python -B qa/golden/run_macos_full.py --with-docker` | PASS: 46 golden; SDK 4591 PASS/33 existing SKIP/5 warnings; server 1188 PASS; Console 1079 PASS; 56.90min |

Denied exact code returns **The owner already denied this exact code** as tool data, spends the same budget and reuses its draft in that run; different hashes still ask. Qualification keys hardware/runtime/files and model configuration, independently of admission ceilings. Warnings use MiB/GiB, cores and seconds with exact-value hints. Empty code arguments are hidden; file input: **GGUF file**. Short encoded instruction markers are compared without decoding; YAML calls are flagged. Root [AGENTS.md](../../../AGENTS.md) forbids premature/interrupted L2.

Verification history: two earlier full invocations completed without interruption and FAILED (59.92/59.65min). GP17's obsolete assumption was corrected. A legacy adapter exceeded its unchanged 20 s wait but succeeded at 26.13 s; unchanged L1/later full checks pass. GP22's original blank assertion retained no trace: its cause remains unknown, with no product fix claimed. Diagnostics and the explicit one-call request preserve all assertions. GP45 now requires bounded positive END for denied samples, a supervisor RSS sample and sampler-thread END; thresholds unchanged.

Implementation/L1 windows overlapped: initial evidence 19:11–19:24 UTC; GP17 follow-up after attempt1; harness repair 8.43min including five-minute L1. Full verification is timed separately above; final 2026-11-26T21:36:12.989426+00:00 → 2026-11-26T22:33:06.943970+00:00. Final idle: 91.2MiB, CPU 0.253s/300s, no children/idle polls. No tests after green. SDK/server main, Console developing; no push, downloads of models, Linux or version/release/XERJ changes. Existing Console artifacts retained.

[Gate](../../../qa/evidence/stage2_1_followup/full-results.json) · [Acceptance](../../../qa/evidence/stage2_1_followup/acceptance-summary.json) · [Browser](../../../qa/evidence/stage2_1_followup/browser.json) · [Approval](../../../qa/evidence/stage2_1_followup/code-ask-1440.png) · [Limits](../../../qa/evidence/stage2_1_followup/sandbox-values-1440.png).
