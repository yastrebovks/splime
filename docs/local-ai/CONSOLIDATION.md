# Consolidating the R1 and Advanced stacks

Status: architecture and migration accepted by the owner on 2026-11-25. **Round A implements Function/MCP migration; exact destructive removals still require approval at the end of each round.** Local AI v1 builds on the working R1 stack. Counts below were read from current sources, not inferred from deleted artifacts.

## Round A implementation status

Native source is now stored only in immutable Core Function YAML. `function_versions` contains identity/approval bindings, `function_operations` is the write authority for native operations, and the two R1 projections are frozen for upgrade/read-back. The source/task/operation backup precedes import; changed definitions need new approval; schema 23 fences old schema-22 writers. GP13 covers real R1 fixture read-back and no replay.

One `registry_mcp_protocol.py` plus `registry_mcp.py` serves stdio and authenticated loopback HTTP. Old launch modules remain compatibility adapters with separate authority profiles; no grants or secrets were merged. GP14 covers native transport/scope/revocation/cancellation, GP15 real SDK/server/worker calls. A.1 adds claim-bound SDK/worker cancellation with cancelling/confirmed END/cancel_unknown, and one engine-tagged Personal history query for native and configured worker SDK/stdio/HTTP calls. New Console UI remains deferred except Run detail cancellation. [FUNCTIONS.md](FUNCTIONS.md) describes current behavior and limits.

The [exact end-of-round removal set](ROUND_A_RETIREMENT.md) was approved in A.1: verified per-home projections are now conditionally retired after private backup/read-back; damaged homes retain their tables and report why. The unused compatibility helper/imports are removed; both launch modules remain. The baseline inventory below is the accepted Stage 0 snapshot, not a claim that both MCP protocol bodies still exist.

## Runtime pairs and consumers at Stage 0

| Pair | What actually serves users now | Keep/reuse | Proposed retirement |
| --- | --- | --- | --- |
| `native_inference.py` (460 lines) vs `inference.py` (1,829) + `inference_adapter.py` (428) | `LocalService` constructs both. `/python/model/*` and `native-models.js` select the R1 native implementation on a supported local backend. Legacy `/inference/*`, task executor, context experiments and advanced/VM qualifications still use the older stack. | Native download/consent, real threads/Metal, process ownership and generation metrics are the baseline. Reuse bounded HTTP/SSE parsing, template/tokenization/slot operations and the internal provider contract from legacy code. Keep qualification-specific ownership in Advanced. | After conformance and migration: remove duplicate native download/generate orchestration from the default path. Do not delete the entire adapter: R1 imports it and valuable protocol validation lives there. Legacy inference orchestration can only be removed after its Advanced consumers are replaced or explicitly retired. |
| `local_python/mcp.py` (175 lines) vs `mcp_stdio14.py` (296), wrapper/connections/resources/grants/bridge/client | Public `splime-approved-solutions` entry point invokes R1 Python MCP; its tools are owner-approved `python_solutions`. Legacy `splime-mcp` invokes the per-connection wrapper. Both advertise server name `splime-approved-solutions`; their configs differ. | R1 real stdio/API execution and compatibility config stay. Transfer connection scoping, revocation, secret-store use, journal and authorized artifact access from old modules behind common interfaces. | Replace two independently maintained protocols with one registry-backed service plus two compatibility launch adapters. Retire duplicate protocol handlers only after official-client compatibility tests for both old configs. Never merge grants, tokens or approvals by matching the displayed server name. |
| `/python/tasks` vs older `/tasks`, drafts, scheduling, inbox and solutions | `python.js` handles default Home/Tasks/Functions for advertised R1 support. `?mode=advanced`, old IDs, schedules/inbox and remote Fleet retain old routes. R1 Tasks filters cannot represent scheduled or awaiting-answer VM work; these records are not deleted. | Native Python lifecycle/result conversion and history, plus Core run identity. Preserve older history, schedule/calendar semantics and pending clarifications under Advanced. | Replace dual default history projections with a unified engine-tagged query. Remove obsolete navigation/empty filters from the native view only after inventory and migration; do not map Scheduled/Drafts/Inbox to fabricated native states. |
| `python_solutions` vs `solutions12` + Core Objects | R1 stores source/dependencies and digest-bound owner approval in separate tables. `solutions12` already references Core Object versions plus VM manifests/qualification. Therefore “Solutions = Objects” is the target, not yet fully true for R1. | Core Object versions/libraries/rights; native source execution backend. Default user term becomes Function during Round A. | Stop writing a parallel function registry after importing and mapping R1 records. Retain compatibility IDs and legacy manifests as provenance; retire obsolete projection tables only after successful round-trip/history checks and owner approval. |

## Migration sequence

1. Before mutation, provide an export/backup with schema versions, counts and original IDs. Use a normal product backup, not a copied environment or archive of credentials.
2. Add engine-tagged read adapters and explicit identity mapping. Existing tasks keep their original source, arguments, errors, stdout/stderr, timestamps and state. Unresolved work is reconciled by its original owner; migration never replays it.
3. Import native Functions as private Core Object versions, preserving source and dependencies byte-for-byte. Preserve approval only if the full execution tuple is demonstrably unchanged. Changed runtime/target/dependency lock requires review. Duplicate names remain distinct IDs.
4. Keep native model bytes in place. Register file references and exact model/runtime/profile identity. Existing hash verification is reusable; a prior download consent does not authorize new weights, providers or cloud endpoints.
5. Point new SDK/CLI/Personal/Console/MCP calls at the unified service. Read old IDs through compatibility adapters. MCP tool names stay stable through an explicit name map; ambiguous imports require owner selection. Legacy connections retain their scope, secret references and revocation state rather than gaining registry-wide visibility.
6. Verify restart, rollback/read-back, concurrent old/new readers, no duplicated task effects, missing END, secret isolation, per-user ACLs and official MCP clients. A failed migration leaves the old system readable, with new writes disabled for the affected identity.
7. Only then request owner approval for exact code/table removals. Destructive data cleanup is separate and never automatic.

## Deletion list for owner decision

These are **candidate boundaries**, not permission to delete whole filename patterns:

- Duplicate R1/legacy catalog presentation, download and inference controller code after extraction into the native-backed common services. Preserve imported adapter/transport/archive helpers and Advanced qualification consumers.
- Duplicate MCP framing, discovery and invocation handlers after both launchers delegate to the unified registry MCP service. Keep compatibility launch names/configs until a separately announced deprecation.
- Native default-view legacy task tab wiring and duplicate solution projections once all existing records are reachable through a tested unified query. Keep schedules, inbox, drafts and VM execution in Advanced unless the owner explicitly retires them.
- `python_solutions`/`python_operations` projection storage only after persistent ID/idempotency mapping and backup validation; historical `python_tasks` records must remain readable or be losslessly migrated.

`model_source_time.py` has no textual production caller in the inspected SDK tree; `solution_bundle85.py` is used by a preparation fixture, and watchdog/guest code is invoked through VM preparation rather than ordinary imports. Absence of a direct import is not proof of safe deletion. `spl-daemon` remains the separately documented legacy package; do not co-install it with the canonical SDK daemon or remove it in this work.

## Acceptance gates before retirement

Extend GP2/3/5/7/8/9/10/11/12 with migrated records and both old MCP configs. Add registry ACL/revocation, pinned/latest version, async result/cancel, remote target and merged-history cases before implementation. Existing R1 cases must remain green. Advanced fixtures remain useful tests but do not prove a real VM, CUDA or MLX run. Hardware without real evidence stays NOT_RUN. No deletion was performed in stage 0. Each implementation round presents its own exact removal list for owner approval.
