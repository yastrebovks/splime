# Local AI v1 — Round A, 2026-11-25

Local commits on `local-ai-v1`; no push/release or version changes. The [November proposal](CATALOG_PROPOSAL.md) contains 19 profiles through 128 GB, primary licenses, custom-license labels and model-specific llama.cpp parser evidence. Hardware/quality remains NOT_RUN; no new model/runtime/image download. XERJ stays rc.100.

| GP | Result | Command from workspace (`PY` = temporary installed-wheel test Python) |
| --- | --- | --- |
| 1–12, real R1/R1.1 regressions | PASS | `SPL_GOLDEN_PYTHON="$PY" qa/golden/run_all.sh` |
| 13, R1 → Core versions, backup/history, no replay, approval/revocation | PASS | `$PY qa/golden/gp13_registry_functions.py` |
| 14, official MCP stdio/HTTP, scopes, cancellation, session-abuse refusal | PASS | `$PY qa/golden/gp14_registry_mcp.py` |
| 15, real server/worker sync/async and two-process single submission | PASS | `$PY qa/golden/gp15_registry_worker.py` |
| Changed-screen browser, immutable version → separate approval → result 50 | PASS | `$PY qa/golden/browser_registry.py` |

Set `SPL_GOLDEN_EVIDENCE="$PWD/qa/evidence/round-a"`. [Golden log](../../../qa/evidence/round-a/golden-all.log.gz), [concurrent-process proof](../../../qa/evidence/round-a/gp15-concurrency.log.gz). [1440](../../../qa/evidence/round-a/versions-1440.png) / [375 touch](../../../qa/evidence/round-a/versions-375.png): four after/two before PNGs, no page errors.

**Changes:** native definitions live only in Core Function YAML; Personal stores version/approval bindings. Schema 23 fences old writers. Existing IDs, task results and accepted operations survive migration. New versions need approval. One MCP protocol/framer serves both transports; both old launch configurations keep their separate authority profiles. [Current API and limits](FUNCTIONS.md).

**L2:** [initial full SDK](../../../qa/evidence/round-a/sdk-full-initial.log.gz): 4105 PASS / 10 FAIL / 33 SKIP; nine obsolete schema/table expectations updated, WAL race fixed. [Final full Personal](../../../qa/evidence/round-a/personal-full-final.log.gz): **1342 PASS / 33 existing SKIP** (`$PY -m pytest tests/personal -o pythonpath= -m 'not docker'`). Unchanged SDK remainder passed initially; 34 Docker cases excluded. Frontend **1006/1006 PASS** (`node --run check`); GP14/15 also PASS under `ru_RU`. Dependency check PASS. One independent [MCP review](../../../qa/evidence/round-a/mcp-security-review.md): P2 session exhaustion fixed and closure confirmed.

**Open:** active SDK/worker cancellation is explicitly unavailable; worker Runs are not merged into native Personal Tasks. Legacy wrapper discovery uses a metadata-only fixture; real Advanced VM, remote ACL change, Linux/CUDA/MLX are NOT_RUN. Existing Core DataFrame/pandas-3 limitation remains; declared pandas 2.2.3 and native pandas-3 JSON conversion pass separately. [Other bounds](FUNCTIONS.md#current-limits).

**Retirement:** [exact conditional list for owner approval](ROUND_A_RETIREMENT.md): two frozen R1 projection tables, only after per-home backup/mapping checks; one unused MCP helper and four imports. Keep task history, Core/bindings, both launcher modules/configs and Advanced consumers. Nothing in this list has been deleted.

**Time:** implementation/documents ≈60 min; verification ≈60 min, overlapping (full SDK 32:02, final Personal 15:06). Temporary test environment removed. Round B has not started; model downloads need separate consent.
