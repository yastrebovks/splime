# Registry Functions and MCP — A.1

Implemented on `local-ai-v1`; no release is published. This guide describes current commands. The remaining SDK/CLI sketches in [API.md](API.md) are proposals.

## Definitions, approval and history

Personal saves each Python function as an immutable **Core Object with kind `function`**, in the existing private Core registry at `<personal-home>/core`. The YAML contains the original source, filename, entrypoint, dependencies and signature schema. It uses the existing Core Function IR and worker executor. It is not a second executable registry.

Personal retains a small binding: compatibility ID, Function family ID, exact Core version, execution digest, content hash and owner approval. New definitions do not write `python_solutions`. New operation identities use `function_operations`. Existing `python_tasks` history remains authoritative and is preserved; new native tasks carry `engine` and `function_ref`.

In Library, open a Function and choose **New version**. The editor copies its declaration; saving creates an unapproved immutable version. Approve that exact code and its dependencies before running it. Home, Functions and default MCP discovery select the **latest approved** version. A newer draft appears alongside it as “Version N · awaiting approval”, linked to its own approval screen. Version history opens pinned versions; the heading shows its version and short hash, with the full hash in a tooltip. `latest` is resolved when read/selected, then dispatch pins that selected version. A newer version never changes an already accepted task. Revocation prevents new execution of the revoked version; it does not claim to stop an accepted task.

Approval applies to execution with the local owner's permissions, not OS isolation. Exporting or publishing a Function does not transfer that approval into a team grant. Server/worker execution uses the existing SDK authentication, publication and execution rights.

## Upgrade from R1

On startup, schema 23 creates the binding and registry-MCP tables; schema 24 fences pre-retirement writers and adds the worker-history identity projection. Readers that only understand schemas 22 or 23 refuse the newer database before becoming writers. Starting the old binary against the upgraded home is not a rollback method.

Before importing R1 definitions, Personal writes a private `function-migration-<id>.json` in that home. It contains schema/source-format identifiers, original IDs, definitions, task history and operation bindings, with counts. It is flushed, fsynced and read back before import. It does not copy `.env`, SecretStore files, machine keys or Python environments. Keep it private: source, arguments and results may themselves contain secrets or other user data.

The migration preserves original source/dependencies and compatibility IDs. Approved owner code keeps approval only after checking the original source digest and the unchanged execution tuple. Native task rows are not executed during import. An accepted old operation resolves to its old task instead of submitting it again. Duplicate function names stay distinct through durable name bindings.

An invalid source digest or non-owner approval leaves the affected definition readable as **migration pending**, with execution, approval and version changes disabled. Other valid definitions can migrate. Once Personal's Core store opens, known backup/import storage or definition refusals keep untouched R1 source/history readable instead of aborting Personal; the migration report returns `function_migration_unavailable`. Resolve the import refusal and restart to retry. `GET /personal/v1/functions/migration` reports blocked IDs and the backup path/counts. A failed Core/Personal cross-store commit can leave an unapproved Core orphan; restart reuses the identical object definition and never grants orphan code execution rights.

Old `/python/solutions` IDs and task routes remain compatible. With the owner's A.1 approval, each home drops `python_solutions` and `python_operations` only after a readable private backup, no blocked records, verified source/approval bindings, existing original entities and exact operation identity read-back. Failed checks keep both available legacy tables and report `migration_verification_failed`; backups and all native task rows stay. Restore-review homes do not run this migration. No arbitrary homes are searched. See [ROUND_A_RETIREMENT.md](ROUND_A_RETIREMENT.md).

Canonical browser routes are `#library/functions` and `#function/<id>`; older Solution hashes redirect while preserving their query. API compatibility names remain unchanged.

## Stdio

The installed canonical launcher is `splime-functions`, also available as `python -m spl.personal.registry_mcp`:

```sh
# Personal's approved Functions; Personal must already be running.
splime-functions --home /absolute/path/to/personal-home

# Explicit Core selections on an existing SDK daemon, local execution.
splime-functions --daemon-home /absolute/path/to/daemon-home --function calculate

# Existing server/worker dispatch; target is owner configuration, not tool input.
splime-functions --daemon-home /absolute/path/to/daemon-home \
  --function calculate --function summarize --target worker-name
```

Select 1–16 explicit names for a Core daemon. This launch pins their current immutable versions for its lifetime. The worker path requires already published versions and existing worker/SDK setup; it does not create a VM or download a runtime.

Both earlier configurations remain valid:

| Existing configuration | Current behavior |
| --- | --- |
| `splime-approved-solutions`, launching `spl.personal.local_python.mcp --home …` | Compatibility launcher delegates to the shared protocol and Personal registry service. Approved-only discovery and synchronous function calls remain; async controls are added. |
| `splime-mcp`, launching the per-connection `mcp_wrapper14 --home … --connection …` | Existing secret pipe, connection grants, selected Advanced Solution refs, permits, lease and revocation remain. It delegates to the same protocol/framing implementation with its original scoped backend and legacy controls/cursors. It does not gain native registry-wide access. |

Generate or install the canonical client block:

```sh
splime-functions config --client claude-desktop --home /absolute/personal-home
splime-functions install --client cursor --home /absolute/personal-home
```

Both commands accept `--client claude-desktop|cursor`. Install displays a semantic diff for the splime-functions entry and requires typing `yes`. It keeps a byte-for-byte private `.backup-<uuid>` of the existing client file, then writes the new config atomically; unrelated server entries and settings are preserved and never printed. Declining or a concurrent config change leaves the original untouched. `--config-path /absolute/file.json` overrides the client path. No real client config is modified by the golden tests.

Defaults follow the [MCP local-host guide](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/docs/2026-07-28/develop/connect-local-servers.mdx) and [Cursor MCP documentation](https://prod.cursor.com/help/customization/mcp): Claude Desktop's macOS Application Support/Claude config Windows APPDATA/Claude config or Linux ~/.config/Claude config; Cursor's user `~/.cursor/mcp.json`. Client-host installation was exercised with disposable configs on macOS; real Claude Desktop/Cursor application launches are not claimed. Compatibility launch names remain supported. `spl mcp serve/install` is still a design sketch.

## Loopback Streamable HTTP

The shared server also serves **`/mcp` on Personal's existing loopback listener**. Every request, including session deletion, requires its connection's Bearer token. Browser cookies alone do not authorize it. Host, Origin and proxy-header checks remain enabled. This is JSON-response Streamable HTTP; GET/SSE is not supported. No separate public listener is opened.

Settings → Integrations shows the canonical stdio block and lets the owner select approved Function versions, create a named HTTP connection with an expiry, copy its configuration once and revoke it. Closing or leaving the page removes the token view; it is not stored in browser storage. The connection list omits secret fields.

The owner-authenticated, CSRF-protected Personal API creates an explicit connection:

```text
POST /personal/v1/registry/mcp/connections
{
  "operation_id": "<new UUID>",
  "name": "My MCP client",
  "exports": [<exact approved FunctionRef>],
  "expires_seconds": 3600
}

GET /personal/v1/registry/mcp/connections
GET /personal/v1/registry/mcp/connections/<connection-id>/config
POST /personal/v1/registry/mcp/connections/<connection-id>/revoke
{"operation_id": "<new UUID>"}
```

`FunctionRef` here is the exact returned `{object_id, version_id, content_hash}`, not a display name. The config response supplies `url`, `headers.Authorization` and the public scope. Treat the response as a credential; do not put the token in a URL, process argument or shared report. Credentials are stored through the existing SecretStore. Expiry is 1–86,400 seconds. Creation/revocation are idempotent, with at most 64 saved connections. Changing exports means creating a new reviewed connection, not mutating a live scope.

For a pre-existing worker, send `exports: []` and add:

```json
"worker": {
  "daemon_home": "/absolute/path/to/authorized-sdk-daemon-home",
  "functions": ["calculate"],
  "target": "worker-name"
}
```

The owner API pins those registry versions at creation. Model arguments cannot override the daemon home, target, owner or grants. The worker path rechecks readable server objects at discovery/start and uses SDK authorization at dispatch/result access. Connection revocation also applies to cached sessions/backends.

Successful initialization receives an opaque `Mcp-Session-Id`; send it on later requests. Failed initialization allocates no session. Limits are 8 sessions per connection, 64 total, with a 15-minute lifetime. Session IDs and run handles alone confer no authority. One native HTTP connection cannot read or cancel another's task, even when both select the same Function.

## Calling and recovery

| Tool | Contract |
| --- | --- |
| A Function's stable name | Synchronous default: validate arguments and submit once; return its saved task/result, or a handle if still running after 60 seconds. |
| `splime_start` | `{operation_id, name, arguments}`. Use a durable UUID for this intended effect; returns the accepted handle. |
| `splime_status`, `splime_result` | `{handle}`. Read the existing task; never execute it again. |
| `splime_operation` | `{operation_id}`. Recover the accepted handle after a lost response. Unknown acceptance is reported explicitly. |
| `splime_cancel` | `{handle}`. Native cancellation acknowledges `cancelling`, then publishes `cancelled` only after confirmed process exit. Worker calls use the same two-phase contract below. |

Use async start plus operation lookup for effects. A convenience synchronous call generates its own operation ID; blindly calling it again after transport loss can create another effect. Disconnecting never cancels accepted work.

On the worker path a durable unique ledger claim precedes SDK submission, including across separate stdio processes. A crash or lost SDK response after the claim leaves an unknown outcome and never automatically resubmits. The existing SDK/server run is the execution journal; the ledger is an idempotency/handle adapter, not a new executor. The owner query `GET /personal/v1/function-tasks` combines native Tasks with authorized SDK/server Runs for configured worker connections, including stdio/SDK calls. Each row has `engine: native|worker`, an immutable identity and the original SDK Run ID. Personal shows missing fields as Not recorded and reports unavailable worker histories instead of inventing successful results. Its ID projection is not another execution journal. Explicit detail/cancel routes share `/function-tasks/<id>`. Worker discovery requires an owner-configured daemon home; Personal does not search other daemon homes. Console UI changes are limited to cancellation in Run detail.

Registry `tools/list` uses a 50-tool page and a 128 KiB encoded page budget, with revision-bound cursors. An individual schema is limited to 32 KiB. Reserved control names and duplicate names get stable aliases; two explicitly selected versions of the same Function are distinct tools. Explicit HTTP pins are read directly and do not expire merely because newer definitions fill the default library page. Default library/discovery returns up to 200 Function families, choosing the latest approved version before paging. Version history and explicit HTTP pins remain independent of this bound; unlimited discovery is not claimed.

## Worker cancellation

`client.cancel(run)` or `run.cancel()` requests cancellation; MCP exposes `splime_cancel` and Console Run detail offers Cancel for claimed/running Runs. A queued Run with no previous claim becomes cancelled atomically with respect to assignment. Claimed/running work becomes **cancelling**. The daemon terminates its owned POSIX process group; the server accepts **cancelled** only from the current claim with an explicit worker END confirmation. A lost acknowledgement becomes **cancel_unknown** after the separate ten-second cancellation deadline. No execution is replayed or reassigned from that state. A late confirmation for the original claim may reconcile it to cancelled. After a connection lease expires, the existing owner reconnect flow restores the reporting channel. Cancellation does not undo external effects already performed.

The API never signals an unverified PID. If the original SDK submission returned no Run identity, cancellation stays unknown instead of guessing a target. Native Personal process supervision remains unchanged. VM/Docker cancellation has not been qualified by A.1.

## Reviewable worker dependency locks

From an approved Function choose **Prepare worker export**. uv resolves its PyPI constraints for the prepared Python interpreter, including the bridge's jsonschema==4.26.0 requirement, without running the Function. Review the complete lock (the API also records the prepared Python version); **Confirm lock and create version** creates a new unapproved immutable version. Review and approve that exact code/lock before calling `/functions/<id>/export` or publishing through the SDK. The original range-based local version keeps its own approval.

API: POST `/functions/<id>/dependency-lock` with an operation_id; POST `/functions/<id>/dependency-lock/confirm` with operation_id, plan_id and lock_digest. Plans expire after 24 hours and bind the original execution digest. The current bridge supports up to 32 exact plain PyPI pins, without extras/markers, and jsonschema==4.26.0. It refuses an incompatible lock instead of weakening it. Cross-platform resolution is not implied by a lock resolved on this Mac.

## Current verification boundaries

GP13–16 cover real Personal upgrade/read-back, both compatibility transports, canonical config installation into disposable client files, reviewed dependency locking, merged SDK/stdio/HTTP history and a real server/worker cancellation, including a child process and lost contact. The Core DataFrame file adapters normalize inferred strings to the v1 object representation on pandas 2.2.x and 3.x, without changing global pandas settings. No inference quality or VM qualification follows from these tests.

No model weights, llama.cpp binary, VM, image or system package is downloaded in A.1. The November catalog's 19 profiles are now owner-approved; new runtime/model work belongs to B. L2 results and remaining limitations are recorded in the workspace's `qa/STAGE_REPORT.md`.

## Agent callers (C)

Approved Agent Objects dispatch their pinned Functions through these same native/worker paths. Agent tool aliases accept only validated Function arguments; caller, root/parent identity, target and operation IDs are trusted controller metadata. Native tasks and the worker operation/projection preserve this correlation. `GET /function-tasks` also includes Agent root runs (`engine: agent`); child Functions remain normal task rows. Worker server ACLs still identify the actual SDK principal.

Canonical MCP discovery includes approved Agent tools with a prompt-only schema, using the same scopes, expiry, idempotency controls and cancellation handles. The old approved-solutions launcher remains Function-only. MCP summaries omit owner-only trace and proposals; approval is an owner action. See [Agents guide](../../AGENTS_GUIDE.md).
