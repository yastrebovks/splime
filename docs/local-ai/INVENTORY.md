# Current implementation inventory

Stage 0 read-only inspection of accepted R1 + R1.1, 2026-11-25. Paths below are relative to `spl/src/spl/personal/` unless stated. Existing plan STATUS files and deleted artifacts are **not** proof of a working feature. Golden paths are real public execution evidence; most old Personal unit tests use controlled Host/VM fixtures.

## Corrections to the starting inventory

| Starting assertion | Current finding |
| --- | --- |
| Six weight variants, 0.5B/1.5B/3B | There are six **profiles**, not six distinct executable weights: 0.5B Q4_K_M and Q8_0 plus a second Q4 context-512 profile; 1.5B Q4/Q8 and 3B Q4 are information-only. Only two weight artifacts have executable metadata. Catalog language metadata remains `en`; it is not the upstream family's full language claim. |
| Closed signed catalog | Bundled `model-catalog.json` revision 5 is package-trusted, digest-validated and rollback/technical-revision checked. `activate_remote(raw, verifier)` requires a trusted external `RemoteTrust`; no general installed remote-signature verifier or model-import API is supplied here. Preserve this distinction rather than calling every local JSON file cryptographically signed. |
| Hardware is only a stub | `hardware_v2()` explicitly does not qualify accelerators, but R1 separately detects Metal, chooses performance cores and observes actual offload from llama.cpp logs. General portable GPU inventory/VRAM and per-worker model compatibility are still missing. |
| `--threads 1` everywhere; GPU all or none | R1 native launch uses resource-policy threads/performance cores and configured layer count. Legacy launch also calls `launch_options.command_arguments`, already changed in D2. R1 has real Mac Metal evidence; NVIDIA/AMD/MLX remain NOT_RUN. |
| No prompt cache support | Legacy adapter has `cache_prompt`, namespace checks, slot erase/readback and context qualification. Legacy launch disables idle/RAM cache and defaults methods off. R1 starts one native server per generation, so no durable cross-request prefix reuse exists in its working path. General isolated multi-session caching is future work. |
| Solutions only run in VM; no setup | R1 `local_python` publicly prepares a normal Python environment, approves owner source and executes real functions. Advanced solutions still require prepared VM authority and have no public end-user setup wizard. The native data is not yet unified with Core Object versions. |
| MCP is only an asynchronous VM wrapper | The public `splime-approved-solutions` entry point now selects R1 stdio MCP with approved-only synchronous calls and persisted MCP-origin tasks. The older async MCP/connection stack remains separately installed as `splime-mcp`. |
| Agent support | `task_executor.py` has a bounded model/built-in-tool loop and deterministic/answer/file/solution routes. It is not a general versioned Agent Object, registry tool selection or delegated agent network. No OpenClaw runtime is integrated. |

## Runtime and test map

The table lists each relevant module, textual consumers and intended disposition. “Indirect” means coverage through the named service/API suite, **not** a claim that every helper has a dedicated test or has run on real hardware. Direct test references come from the source scan; dynamic subprocess consumers are called out separately. The inspectable scan is `qa/evidence/runtime-compat/module-index.json` and is not a dependency-closure proof.

Coverage groups: native Python `test_local_python.py`, GP1–5/7/8/10–12; native model `test_native_runtime.py`, GP6; model lifecycle `test_models06.py`; legacy inference `test_inference07.py`; tasks/context `test_task08.py`, `test_context_io_guard95.py`, `test_component_state18.py`; VM solutions `test_solutions12.py`, `test_solution_qualification12.py`, `test_preparation73.py`; old MCP `test_mcp14*.py`, `test_stdio_packaging15.py`. The R1.1 L2 report records which suites actually ran this round.

| Module | Current consumers/use | Tests | Reuse / replace |
| --- | --- | --- | --- |
| `context_accounting.py` | `inference.py`, `context_service.py` | `test_restore_fences15.py` | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_arm.py` | `context_missing96.py`, `inference_backend.py`, `inference.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_blocks.py` | `context_service.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_components18.py` | `control.py`, `context_execution.py`, `context_service.py`, `context_retrieval.py` | `test_component_state18.py` | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_diagnostics.py` | `context_paths.py`, `context_retrieval.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_eval.py` | `context_evidence.py`, `context_router.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_evidence.py` | `context_service.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_execution.py` | `task_executor.py`, `context_service.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_folders.py` | `context_sources.py` | `test_packaging15.py` | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_guard.py` | `dispatch.py`, `dispatch_worker.py`, `mcp_wrapper14.py`, `inference.py` (+1; see scan) | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_missing96.py` | `terminal_admission96.py`, `context_service.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_paths.py` | `context_execution.py`, `task_executor.py`, `context_tool_diagnostic.py`, `context_retrieval.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_policy.py` | `context_missing96.py`, `context_folders.py`, `context_components18.py`, `inference_adapter.py` (+10; see scan) | `test_qualification_envelope95.py`, `test_context_io_guard95.py`, `test_component_state18.py` | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_reconciliation.py` | `context_service.py` | `test_context_io_guard95.py` | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_registration96.py` | `context_missing96.py`, `context_arm.py`, `context_accounting.py`, `context_execution.py` (+2; see scan) | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_retention15.py` | `context_components18.py`, `control.py`, `context_guard.py`, `mcp_wrapper14.py` (+2; see scan) | `test_packaging15.py`, `test_restore_fences15.py` | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_retrieval.py` | `context_service.py` | `test_restore_fences15.py` | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_router.py` | `task_executor.py`, `context_service.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_service.py` | `local_service.py`, `fleet_context110.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_sources.py` | `control.py`, `context_guard.py`, `context_service.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `context_tool_diagnostic.py` | `context_service.py` | Indirect: tasks/context; no dedicated module reference found | Reuse scoped data/metrics; extract legacy Host/inference coupling |
| `inference.py` | `solutions12.py`, `terminal_admission96.py`, `solution_execution85.py`, `source_signature.py` (+21; see scan) | `test_schedules10.py`, `test_admission11_runtime.py`, `test_packaging15.py` | Advanced compatibility; reuse protocol/contract, native path is default |
| `inference_adapter.py` | `solutions12.py`, `source_signature.py`, `context_arm.py`, `model_assessment.py` (+2; see scan) | `test_inference07.py` | Advanced compatibility; reuse protocol/contract, native path is default |
| `inference_backend.py` | `model_assessment.py`, `inference.py` | Indirect: legacy inference; no dedicated module reference found | Advanced compatibility; reuse protocol/contract, native path is default |
| `inference_ownership11.py` | `inference_backend.py`, `inference.py` | Indirect: legacy inference; no dedicated module reference found | Advanced compatibility; reuse protocol/contract, native path is default |
| `local_python/__init__.py` | Package marker for LocalService and the public native Python CLI/API | `test_preparation72.py`, `test_preparation73.py`, `test_qualification_envelope95.py` | Keep R1 baseline; unify registry/transport behind it |
| `local_python/environment.py` | `local_python/service.py` (Environment); `native_inference.py` and supervisor (atomic state helper) | `test_preparation73.py`, `test_host05_review17.py`, `test_managed_core_boundary15.py` | Keep R1 baseline; unify registry/transport behind it |
| `local_python/mcp.py` | `control.py` native MCP endpoints; public `splime-approved-solutions` entry point in pyproject.toml | `test_personal_density.py`, `test_stdio_packaging15.py`, `test_packaging15.py` | Keep R1 baseline; unify registry/transport behind it |
| `local_python/runner.py` | Owned venv subprocess from supervisor (path-based launch) | `test_restore_fences15.py`, `test_host05_review15.py`, `test_local_python.py` | Keep R1 baseline; unify registry/transport behind it |
| `local_python/service.py` | `local_service.py`, authenticated `control.py`, native MCP; `native_inference.py` imports its bounded errors/notices | `test_host05_repair.py`, `test_schedules10.py`, `test_personal_density.py` | Keep R1 baseline; unify registry/transport behind it |
| `local_python/supervisor.py` | LocalPython subprocess and native model OwnedProcess | `test_host05_repair.py`, `test_managed_core_boundary15.py`, `test_host_managed.py` | Keep R1 baseline; unify registry/transport behind it |
| `mcp_bridge14.py` | `mcp_stdio14.py`, `mcp_wrapper14.py`, `mcp_connections14.py` | `test_mcp14_resources.py` | Reuse rights/secrets/audit; consolidate protocol with R1 |
| `mcp_client14.py` | `mcp_stdio14.py`, `mcp_wrapper14.py`, `mcp_connections14.py` | Indirect: old MCP; no dedicated module reference found | Reuse rights/secrets/audit; consolidate protocol with R1 |
| `mcp_connections14.py` | `local_service.py`, `mcp_wrapper14.py` | `test_mcp14.py` | Reuse rights/secrets/audit; consolidate protocol with R1 |
| `mcp_grants14.py` | `mcp_wrapper14.py` | `test_mcp14_grants.py` | Reuse rights/secrets/audit; consolidate protocol with R1 |
| `mcp_resources14.py` | `mcp_bridge14.py`, `mcp_wrapper14.py` | `test_mcp14_protocol.py`, `test_mcp14_resources.py` | Reuse rights/secrets/audit; consolidate protocol with R1 |
| `mcp_stdio14.py` | `mcp_wrapper14.py`, `mcp_resources14.py`, `mcp_connections14.py` | `test_mcp14_protocol.py` | Reuse rights/secrets/audit; consolidate protocol with R1 |
| `mcp_wrapper14.py` | `mcp_grants14.py`, `mcp_stdio14.py`, `mcp_resources14.py`, `deployment15.py` (+1; see scan) | `test_personal_density.py`, `test_packaged_mcp.py`, `test_mcp14_resources.py` | Reuse rights/secrets/audit; consolidate protocol with R1 |
| `model_archive.py` | `model_facts.py`, `model_catalog.py`, `model_downloads.py` | Indirect: model lifecycle; no dedicated module reference found | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_assessment.py` | `inference_backend.py`, `inference.py`, `model_downloads.py`, `context_router.py` | `test_task08.py` | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_catalog.py` | `context_eval.py`, `context_missing96.py`, `mcp_grants14.py`, `model_archive.py` (+33; see scan) | `test_admission11_runtime.py`, `test_packaging15.py`, `test_qualification_envelope95.py` | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_cleanup.py` | `model_downloads.py` | Indirect: model lifecycle; no dedicated module reference found | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_consent.py` | `model_downloads.py` | Indirect: model lifecycle; no dedicated module reference found | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_downloads.py` | `local_service.py`, `control.py` | `test_runtime40.py`, `test_models06.py`, `test_download_envelope.py` | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_facts.py` | `model_files.py`, `model_downloads.py` | Indirect: model lifecycle; no dedicated module reference found | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_files.py` | `local_service.py`, `control.py`, `model_cleanup.py`, `model_downloads.py` | Indirect: model lifecycle; no dedicated module reference found | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_source_time.py` | No textual Personal caller found | Indirect: model lifecycle; no dedicated module reference found | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `model_transport.py` | `native_inference.py`, `model_downloads.py` | `test_runtime40.py`, `test_models06.py`, `test_inference07.py` | Reuse validators/transport/catalog; retire duplicate orchestration after migration |
| `native_inference.py` | `local_service.py`, `mcp_wrapper14.py` | `test_native_runtime.py` | Keep baseline; extract provider lifecycle |
| `solution_authoring85.py` | `control.py` | Indirect: VM solutions; no dedicated module reference found | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_bundle85.py` | Preparation fixture factory_session95; no direct runtime importer found | Indirect: VM solutions; no dedicated module reference found | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_end85.py` | `preparation_bridge73.py` | Indirect: VM solutions; no dedicated module reference found | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_execution85.py` | `local_service.py`, `mcp_wrapper14.py` | `test_restore_fences15.py` | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_guest85.py` | `solution_runtime85.py`, `body_witness100.py` | `test_personal_density.py`, `test_body_witness100.py`, `test_personal_d2.py` | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_lifecycle85.py` | `local_service.py`, `solution_runtime85.py` | Indirect: VM solutions; no dedicated module reference found | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_qualification12.py` | `metadata.py`, `solution_execution85.py`, `local_service.py`, `qualification_attempts12.py` (+4; see scan) | Indirect: VM solutions; no dedicated module reference found | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_read85.py` | `preparation_bridge73.py` | Indirect: VM solutions; no dedicated module reference found | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_registration85.py` | `solution_runtime85.py`, `solution_watchdog85.py`, `body_witness100.py` | `test_body_witness100.py` | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_runtime85.py` | `local_service.py`, `mcp_wrapper14.py` | `test_solution_end_reopen95.py`, `test_body_witness100.py`, `test_g92_lifecycle.py` | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_sources85.py` | `local_service.py` | Indirect: VM solutions; no dedicated module reference found | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solution_watchdog85.py` | VM runtime/prepared bundle and body-witness tests (dynamic process entry) | `test_body_witness100.py` | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `solutions12.py` | `solution_execution85.py`, `local_service.py`, `sandbox_adapter12.py`, `solution_sources85.py` (+9; see scan) | `test_solution_qualification12.py` | Advanced/VM compatibility; migrate identity/provenance, no default native launch |
| `task_executor.py` | `local_service.py`, `control.py` | `test_preparation73.py`, `test_solution_end_reopen95.py`, `test_qualification_repair72.py` | Keep Advanced routes; reuse bounded lifecycle, replace general-agent orchestration |
| `task_tools.py` | `solution_execution85.py`, `local_service.py`, `dispatch_store.py`, `dispatch_worker.py` (+3; see scan) | `test_task08.py`, `test_mcp14.py` | Keep Advanced routes; reuse bounded lifecycle, replace general-agent orchestration |

Additional shared modules used by this work:

| Module | Current consumers/use | Tests | Reuse / replace |
| --- | --- | --- | --- |
| `source_signature.py` | `control.py`, `local_python/service.py`, VM source intake | `test_personal_d2.py`, `test_local_python.py`, GP10 and browser smoke | Reuse static parsing; keep native support distinct from VM qualification. |
| `resource_defaults.py` | Host limits, launch defaults, native inference | `test_personal_density.py`, D2 resource tests, GP6 | Reuse machine/performance-core discovery; presets must use selected-model requirements. |

## Other foundations and interfaces

- `local_service.py` constructs both stacks; `control.py` authenticates public HTTP routes. `store.py`/`database.py` persist Personal state; `local_registry.py` wraps the existing `daemon/store.py` registry without interpreter probing.
- Compatibility finding during R1.1 L2: legacy Core DataFrame port adapters reconstruct pandas 3 strings with its new inferred dtype; the existing categorical-encoding lifecycle test fails (shape 3×2 instead of 3×4). SDK dev dependencies pin pandas 2.2.3. This separate adapter contract issue remains open; the R1.1 native DataFrame/Series-to-JSON golden passes with pandas 3.1.1. Do not equate native conversion support with qualification of every Core adapter on pandas 3.
- Core `RegistryStore`, source preparation, Object versions and libraries, SDK publishing, daemon execution/remote client and server permissions remain canonical for team Functions. GP9 proves real local-server publication and a remote SDK call. Runtime-environment venv builders are reused by R1 rather than copied.
- Frontend `local/python.js`, `native-models.js`, `approved-tools.js` select advertised native capabilities; `?mode=advanced`, old identifiers and Fleet preserve legacy screens. `local/app.js` still contains old scheduling/inbox/drafts/navigation. Console remains a team view. Packaged Personal assets are built from frontend source, not edited independently.
- MCP R1 is local-owner stdio, no general registry ACL/remote target/Streamable HTTP server yet. OpenAI-compatible public splime API is also future work; llama.cpp's private authenticated endpoint is not that product API.
- `model_source_time.py` has no textual SDK caller found. Do not infer permission to remove it. Context source folder indexing and runtime qualification have tested fixture paths but no newly claimed real XERJ run in stage 0.

## Plans, not shipped capabilities

Read requirements in `personal-plan/2026-11-01/extensions/`: `context-optimization`, `inference-backends` (IB-A/IB-MAC/IB-VLLM), `openclaw` (19–27), `model-hub`, `device-fleet`, `hard-resource-control`. Context and software fleet have code; MLX/vLLM, user model hub/import, managed OpenClaw and general strict host control are not established by those plans. STATUS/review manifests referencing removed artifacts are historical intent, not live evidence. Reuse their cancellation, authorization, budget and privacy constraints, not their old implementation order or authority machinery for native Python.

## Decisions

Retain the working R1 execution path; consolidate identity and shared services before adding Agents. Keep Advanced/VM records readable, with original engine and permissions. New registry Agents, external runtimes, worker model management and compatible APIs are stages 1–6. Read [CONSOLIDATION.md](CONSOLIDATION.md) for exact migration/removal gates. Stage 0 executes none of them.
