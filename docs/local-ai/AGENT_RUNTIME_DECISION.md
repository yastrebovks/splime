# Agent runtime: minimal splime loop or OpenClaw

Stage 0 recommendation: **own minimal loop for v1; optional OpenClaw adapter later**. This selects orchestration only; splime must not implement a model inference engine. Agent definitions and versions belong to the existing registry.

| Criterion | Minimal splime loop | OpenClaw integration |
| --- | --- | --- |
| Maturity | New general agent behavior needs frozen evaluations, failure tests and human approvals. Existing R1 execution and bounded task primitives reduce the execution risk, not the agent-quality risk. | Established upstream project with much broader gateway/channel/plugin surface. Upstream maturity is not proof of splime ACL, accounting or cancellation correctness. |
| License | Existing project Apache-2.0; no new agent framework runtime required. | Upstream MIT; dependency notices still need exact-release review. Inspected upstream package identifies version 2026.11.8, **not adopted or pinned as a dependency**. |
| Weight/dependencies | Python runtime already shipped; incremental loop, schema validation and trace storage. No additional full framework installation. | Additional Node gateway, package/dependency lifecycle and integration state. Package lists were inspected, but download bytes/RSS were not measured; no numeric footprint claim. |
| Permissions/security | Use one run/caller identity, registry ACLs, approved tools and finite root budget. No shell in the v1 tool set. | Must prevent upstream tools, plugins, filesystem/session features and messaging from bypassing splime policy. Requires a restrictive adapter and full effective-instruction snapshot. |
| Agent as Object | Direct mapping: model + Function refs + instructions + limits, versioned with normal Object publication. | Requires a translation layer between registry versions and upstream agent/session configuration, with drift and migration handling. |
| Accounting/cancel | One root ledger reserves before dispatch and charges descendants once; reuse native process supervision and remote run cancellation. | Must account upstream requests, retries, delegated calls and overhead without hidden work or a second conflicting lifecycle. |
| Scope/value | Fits local analyst/tool agents and minimal delegation. | Valuable later for explicit channel/connectivity use cases, beyond this v1 scope. |

## Proposed v1 loop

Resolve and pin Agent Object, model profile and tool versions; authorize caller/target and reserve finite root budgets. Build a stable prompt with compact complete tool schemas. Decode the model's **native** tool-call format, validate the schema, and reject unknown tools or effects before execution. Invalid tool output can trigger at most a configured number of schema-repair model attempts; these consume the same step/token/time budgets. Transport uncertainty never automatically repeats a function effect.

Each Function call is a normal local/remote run with caller, root/parent, pinned version and journal entry. Human approval is a saved pending state bound to the proposed call and revision; after waiting, rights and resource admission are checked again. Return a bounded `tool_view`, keeping full result and exception trace available through authorized expansion. Finish on an answer or a specific budget/error state. Persist enough state to reconcile restart without replaying tools.

Delegation is a child Agent run with a sub-reservation carved from the same root ledger, finite depth/fan-out and an explicit parent link. Concurrent children cannot each spend the parent's full remaining budget. No long-term memory: only the run transcript and explicitly selected retrieval sources. Expected quality is established on 3–5 reference agents; tiny regression models are not advertised as generally reliable agents without those results.

## Future adapter gate

Reuse requirements in `personal-plan/2026-11-01/extensions/openclaw/SPEC.md` for provenance, one root budget, scoped MCP and unknown END. Do not adopt its full implementation sequence for v1. A later adapter needs a concrete channel use case, frozen upstream release/dependency/license inventory, measured download/RSS, disabled unapproved upstream tools, rights/revocation tests and a shared-budget/cancellation test. It is not installed in stage 0.

Primary sources checked 2026-11-25: [upstream repository and license](https://github.com/openclaw/openclaw), [package metadata](https://raw.githubusercontent.com/openclaw/openclaw/main/package.json). The fit assessment and recommendation above are engineering judgments from the local architecture and those sources, not a comparative benchmark.
