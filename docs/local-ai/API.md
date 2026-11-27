# Current Local AI interfaces

Implemented on the current source branch; package versions remain unchanged. These owner APIs are served by Personal's existing loopback Origin/session/CSRF boundary. They do not expose a public OpenAI-compatible endpoint. Worker calls retain existing SDK/server authentication and ACLs. VM/strict host and remote model providers are separate, unimplemented options.

## Hardware and native models (B)

- `spl hardware`, `SPLClient.hardware()`: timestamped actual CPU tiers where known, RAM/disk and detected GPU backends, without driver installation.
- `GET /personal/v1/local-ai/hardware|catalog`: hardware and approved pinned model profiles, licenses, exact artifacts and explanatory fit terms.
- `POST /local-ai/selection {profile_id}`: select a planning profile, one chat and one embedding. This does not silently raise host limits.
- `POST /local-ai/models/download {profile_id,catalog_digest,consent:true,capacity_warning_ack?:true}`; `GET /local-ai/models/{id}`; pause/delete via the existing owner endpoints. Verified files live in the portable product cache.
- `GET /local-ai/runtime`, `POST /local-ai/runtime/load {profile_id}`, `POST /local-ai/runtime/unload {}`: one persistent chat process plus a separately admitted embedding companion, with explicit idle/unload END.
- `POST /local-ai/chat {profile_id,session_id,messages,tools,max_tokens,cache}` → generation; `GET /local-ai/generations/{id}`; `POST /.../{id}/cancel {}`. This bounded native client is an internal product surface, not a general model gateway. Slots/cache are installation/owner/session isolated.
- `POST /local-ai/embeddings {profile_id,texts}` returns vectors/revision/timing. Requests are bounded to 16 texts, 8 KB each. An embedding companion leaves CPU capacity for an active approved Function.
- Resources controls model CPU threads, GPU policy, context and slots; presets use machine/selected model demand. Explicit Save applies policy. These are admission/accounting limits, not OS enforcement.

All paths after the first two bullets share `/personal/v1`. A generation with unproven request END is Unknown; it retains capacity and is never reported cancelled solely because a socket closed.

## Functions and MCP (A/A.1)

`GET/POST /functions`, `GET /functions/{id}`, `GET/POST /functions/{id}/versions`, exact source-digest `/approve|revoke`, reviewed `/dependency-lock` and `/dependency-lock/confirm`. Definitions are immutable Core Objects; approval is a separate private owner binding. Default discovery selects latest approved, while a newer draft is shown for review. Original `/python/solutions` and `/python/tasks` aliases remain compatible.

`GET /function-tasks` combines native Function tasks, scoped SDK worker Runs and Agent root runs with their engine. Detail/cancel use `/function-tasks/{id}`. `client.cancel(run)` and MCP `splime_cancel` implement queued cancellation or `cancelling → proven worker END → cancelled`; lost worker contact becomes `cancel_unknown`, without replay. A late original-claim acknowledgement may reconcile it.

Canonical `splime-functions --home ...` and `/registry/mcp/*` use one MCP protocol for stdio and scoped loopback Streamable HTTP. Connections pin approved Function/Agent versions, expiry and target where applicable. `splime_start {operation_id,name,arguments}`, status/result/cancel `{handle}`, operation lookup `{operation_id}` share durable acceptance. Direct named tools offer bounded synchronous convenience; never repeat an effect merely because a response was lost. Owner Integrations config/install preserves unrelated client servers and requires backup/diff/confirmation before client-file writes. Old `splime-approved-solutions` remains Function-only; Advanced legacy MCP retains its existing scope.

## Agents (C)

Use `SPLClient(personal_home='/absolute/home').agents` on an already running Personal instance. Public embedded clients cannot use owner Agents.

| SDK method | Meaning |
| --- | --- |
| `publish(definition, agent_id=None, operation_id=None)` | Create an unapproved immutable `kind: agent` version. |
| `approve(id, definition_digest, operation_id=None)` | Owner approval of this exact definition; never approves Function code. |
| `run(name_or_id, prompt, operation_id=None)` | Pin current approved graph/model/tools and return an accepted run. |
| `status(run_id)` | Read answer, trace, usage, reserved child budgets and exact pending proposal. |
| `decision(run_id, 'approve'|'deny', operation_id=None)` | Decide on the current saved proposal through the authenticated owner client. |
| `cancel(run_id)` | Acknowledge cancelling; terminal cancelled requires confirmed END. |

CLI: `spl agent run NAME 'PROMPT' --home /absolute/home`. Definition and advanced worker/delegation examples are in [AGENTS_GUIDE](../../AGENTS_GUIDE.md).

Owner HTTP: `GET/POST /agents`; `GET /agents/{id}` and `/versions`; exact definition-digest `POST /agents/{id}/approve|revoke`; `GET/POST /agents/runs`; `GET /agents/runs/{id}`; cancel `{}`; decision `{operation_id,expected_revision,pending_id,pending_digest,decision}`. All share `/personal/v1`. Publish body is `{operation_id,agent_id,definition}`, run body `{operation_id,agent_id,prompt}`. No request accepts model-provided caller/rights/target fields.

The finite loop reserves steps and bounded template input/output tokens before model requests. Function dispatch uses normal native/SDK paths with controller-supplied caller/root/parent correlation. Human approval is durable; rights are rechecked after waiting and throughout delegation ancestry. Children are serial in v0, carve budget before launch, and charge actual consumption once on proven END. Unknown subtree reservations remain held and stop the parent. Full owner trace is saved; MCP returns a bounded summary and cannot approve pending calls. `tool_view` is at most 8 KB with error/truncation/full-result reference. Active interrupted work is not replayed on restart.

## Deferred

No Ollama/LM Studio/external endpoint, MLX, public OpenAI-compatible model API, automatic context compression or Console Agent UI. XERJ remains rc.100. Agent model/context capability metadata does not confer rights. New providers, context optimization and a public multi-user Agent service require separate owner decisions and qualification.

Correction contracts: generation creation returns a durable `queued` record immediately, before model loading/switching. Poll its normal status; cancellation before dispatch has no model request to replay. Agent Deny is a tool result and does not reset budgets. Functions accept optional boolean `side_effects` (defaulttrue); changing it creates a new immutable version. Fit includes independent `capacity` and `availability` assessments. `capacity_warning_ack:true` is required when downloading a profile estimated not to fit total RAM minus reserve. Cache presence alone yields `in_cache`; `verifying` is separate from network `downloading`.
