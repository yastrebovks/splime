# splime 0.6.0 — Personal, local models and approved Agents

Release candidate, 2026-11-27. Prepared locally; not uploaded or deployed.

## splime SDK and Personal

- Personal runs approved owner Python Functions locally, with typed inputs, dependency environments, JSON result conversion and retained task diagnostics.
- Functions are versioned registry Objects. The unified MCP server exposes approved Functions and Agents over stdio or owner-authorized loopback HTTP; worker exports retain exact version and dependency approval.
- Local model setup supports the reviewed catalog, cache verification, imports, hardware compatibility estimates, qualification, resident models, cancellable queues, native tool calls and prompt caches.
- Agents have versioned definitions, explicit tool permissions, shared budgets, delegation, owner questions and structured results. Denied tools return a refusal to the model; identical denied code is not proposed twice in one run. Tool output is marked as untrusted data.
- Generated and external Python uses explicitly configured Docker execution and network tiers. Trusted owner Python runs with the owner's OS permissions; admission and accounting do not impose strict host OS limits.
- Setup reports GPU/backend readiness, driver guidance and hardware rescans. Official Linux NVIDIA CUDA pairs require explicit consent and verified pinned archives. Advanced source builds remain separate. CUDA/Vulkan initialization failures record the fallback reason and require confirmed process END.
- Personal and Console share compact desktop controls, touch controls, tables, details panels, English product wording and keyboard focus behavior.

## spl-server

- SQLite migrations 50–54 add the existing Fleet records and claim-bound running-worker cancellation. The target is schema 54.
- Cancellation distinguishes a request from confirmed worker process END. Lost contact retains an uncertain cancellation state.
- The wheel requires exactly `splime==0.6.0`; no development or local package suffix remains.

## Console

- Compact shared density, responsive navigation, master-detail lists and clearer task/run diagnostics.
- Running-worker cancellation uses the server's confirmed cancellation lifecycle.
- Sign-in reports invalid or expired bootstrap codes with a recovery command.

## Compatibility and update

See `release-0.6.0-report.md` for executable N-1 results. Server/Console release identity is intentionally lockstep; do not infer independent Console deployment compatibility. Server migration is forward-only. Restore the verified pre-migration database backup when rolling back to 0.4.13; retain both artifacts and the maintenance window.

## Known limitations

- Linux NVIDIA and AMD GPU execution has not been verified on real hardware; the owner's hardware report is pending. Logic tests and fixtures are not hardware qualification.
- GP22 once returned a blank answer. Its cause is unknown; it was not reproduced in the recorded 30/30 rerun. This is not a claim of general model reliability.
- OpenClaw end-to-end: NOT_RUN. Configuration and the local API were tested separately.
- Windows is unsupported for this release.
- The standalone legacy `spl-daemon` distribution must not be installed together with `splime`; use the daemon bundled in `splime`.
- Source Docker Functions currently execute locally in Personal/MCP; generic worker export is refused. Strict host enforcement is unavailable for trusted local Python and local inference.
- XERJ remains rc.100.
