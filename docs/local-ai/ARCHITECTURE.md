# Local AI v1 architecture proposal

Status: stage 0, for owner decision. Baseline: accepted R1 plus R1.1. No stage 1–6 feature is implemented by this document. Product identity remains “your models, your tools, your hardware”; this is not a workflow scheduler.

## Layers

```mermaid
flowchart BT
 H[Hardware profile and shared resource admission] --> R[Model runtimes: llama.cpp, optional MLX, external adapters]
 R --> M[Model registry: bundled profiles, imported GGUF, connected endpoints]
 M --> T[Tools: versioned Functions, scoped retrieval, approved external MCP]
 T --> A[Agents: versioned registry Objects and bounded runs]
 A --> I[SDK, CLI, MCP, local compatible API, Personal, Console, Jupyter]
 T --> I
 M --> I
```

These are service boundaries inside the existing daemon/server and Personal adapter, not six new daemons. Interfaces use the same services and authorization checks. Personal stays a convenient local owner client; Console remains a team client. Neither owns a second registry or execution engine.

| Layer | Existing base | Proposed responsibility |
| --- | --- | --- |
| Hardware | `daemon/host_telemetry.py`, `personal/resource_defaults.py`, native Metal probe | Versioned measured machine profile, timestamp and probe reasons; platform adapters report unknown explicitly. P/E core discovery falls back to physical cores. No driver installer. |
| Runtimes | R1 `native_inference.py`, `local_python/supervisor.py`; reusable HTTP/SSE parsing in `inference_adapter.py` | Extract the working native lifecycle behind `inference-provider-v1`; load/generate/cancel/end/metrics contracts. Model/runtime preparation remains separate from generation. Preserve positive END and unknown holds. |
| Model registry | `model_catalog.py`, transport, archive/file validation | Immutable model identity and artifact/profile revisions, capabilities, license provenance, estimates, local installations and external references. Imported files are owner-provided, never publisher-signed. |
| Functions/tools | Core `daemon/store.py` Object versions, libraries, permissions; R1 local Python approvals | One Function identity backed by an Object version. Execution references exact source/environment and version. Tool adapters perform authorization, schema validation and admission before dispatch. |
| Agents | Existing task lifecycle and context helpers, no general registry agent runtime yet | Agent Object contains model selection, instructions, exact/version-policy tool refs and finite budgets. One run ledger owns all child calls, approvals and trace events. |
| Interfaces | Existing SDK/server/daemon routes, Personal and Console | Thin projections. SDK/CLI are first-class public entry points, not browser-only features. |

## State and identity

Registry Object/library/version and ACL state stays in the existing Core/daemon repositories and team server. Do not copy it into `python_solutions` as the long-term source of truth. Add an explicit migration mapping `(installation, old solution ID, revision) → Object version`, retaining original source, dependency declarations, timestamps and history. Approval is valid only for the exact execution tuple; migration cannot silently approve altered source or a new remote environment.

Personal SQLite currently contains `python_solutions`, `python_tasks`, `python_operations`, plus older tasks/solutions/context tables. R1 model installation and generation state lives below `<personal-home>/python/models`; verified shared model bytes currently use `~/Library/Caches/splime/native-models`. Introduce a registry reference to these existing files instead of copying weights. Record ownership, references and actual disk usage before shared cleanup. The platform-specific cache path needs a portable location in stage 1.

New runs use one persistent run ID, exact Object/model/runtime references, caller, target, parent/root IDs, argument/result references, state, resource reservations and append-only events. Full results remain authoritative; prompt views point back to them. Old runs remain readable under their original engine and identifiers. A projection may merge history, but must not imply that an old VM task was a native Python run.

## Rights and execution

Local owner Python remains explicitly trusted: user permissions, no sandbox and no OS hard limits. Team calls require existing library/Object read and execute permissions; `latest` resolves once at dispatch and is then pinned for the run. A model, prompt or tool result cannot mint permission, choose an arbitrary target, approve code or supply another caller's identity. Recheck rights at dispatch, after a human approval wait and before each delegated tool call.

Reuse R1 supervisor for native processes and SDK/daemon worker execution for remote Functions. Reuse the security concepts and reviewed primitives in `mcp_*14.py` for connection scope, revocation, secret access and audit. Do not import the old VM qualification/grant protocol as a prerequisite for trusted local Python. Isolated (VM) remains an explicit advanced execution mode; no VM setup work is included in v1.

Admission and usage accounting share machine-wide reservations across Python, inference, retrieval and maintenance. Presets depend on physical/available machine memory and the **selected models, context and concurrent slots**, never the largest model in the catalog. Apple unified memory is counted once; discrete VRAM and host RAM are separate constraints. Process RSS is an observation, not proof of an enforced memory cap. Unknown process END or usage retains the reservation until reconciliation; cancellation ACK is not final cancellation.

## Context and compatibility

Reuse the pure transformations, provenance and evaluation ideas from existing `context_*` modules, extracting their Host/legacy-inference coupling behind native interfaces. Do not build a parallel context stack. Prefix caches are isolated by owner, model/profile, agent session and effective prompt/tool revisions; slot reuse across sessions requires verified erasure. Retrieval accepts only explicitly selected corpora and exposes scoped search/expand, not shell or unrestricted native MCP.

Keep existing `/personal/v1/python/*` and both current MCP entry points compatible during migration. New unified APIs are proposals in [API.md](API.md). Existing loopback auth, Origin/CSRF checks and secret-store boundaries remain mandatory. Connecting a nonlocal endpoint is explicit, labeled cloud, and never an automatic fallback. Proposed removals and data migration gates are in [CONSOLIDATION.md](CONSOLIDATION.md).
