# Personal on this computer

Install with `uv tool install splime==0.7.0` (Python 3.13 or newer), then run **`splime-personal`**. It starts Personal in the background and opens your browser directly, with initial setup for a new home. Data defaults to `~/splime-personal`, independent of your terminal's current directory. For a separate instance, use `splime-personal --home "/absolute/path/My Personal"`. Existing homes and desktop shortcuts keep their explicit paths; nothing is moved. Repeating the command opens the running instance for that home. If the preferred loopback port is busy, a free port is selected without stopping another instance.

No sign-in code is needed. The owner-only Unix control socket issues a short-lived, single-use bootstrap grant: the browser submits it from a private file, and SDK/MCP clients exchange it directly. Credentials never enter the URL, command output or logs. Local HttpOnly sessions survive reload and Personal restart; their token hashes are stored in the home's private `local-sessions.json`. Origin, Host, CSRF, generation and installation checks remain active. Permissions for Functions, models, Docker, MCP and Model API remain separate.

Technical commands: `splime-personal --no-browser` starts/reuses a background instance without opening a browser; `splime-personal serve --home PATH` runs a foreground server; `splime-personal open --home PATH` opens the background instance; `splime-personal stop --home PATH` requests owned shutdown. `serve --browser` explicitly opens a browser. `--help` lists the options. Console's development authentication is separate.

A newly created home keeps its resource authority in `home/host-authority`, as an independent desktop installation does. `launcher-host.json` pins that location. An existing home retains the legacy authority location, or the explicitly supplied `SPL_PERSONAL_HOST_ROOT`; existing resource policies and data are not moved or reset. A later launch reuses the saved binding.

## Privacy and Public Hub candidate

Technical usage sharing is on by default for a new home and sends only content-free events to the official `https://splime.io` collector when committed work exists. Settings → Usage provides opt-out, local preview/export and collector status; delivery is confirmed only by collector acknowledgements. Existing homes retain their saved sharing choice and collector configuration, including an unconfigured collector. See [Personal usage and Hub recipes](docs/telemetry-sph-v1/PERSONAL.md) for the UI, CLI/SDK routes, privacy and coverage boundaries, and custom collector instructions.

## Agents

New Agents start with **32768 total language-model tokens**,8 model steps,120 active seconds and6 tool calls. The editor defaults to **2048 output tokens per response**. Total tokens accumulates every input and output across Agent calls, Functions and delegates; instructions, tool descriptions and repeated history count on each call. It may exceed one model context. Context holds one input plus its response; image/audio tasks retain their own media and runtime limits. Existing approved versions keep their limits.

Reached limits have distinct explanations for Agent/Function total budget, model context and one-response length. Usage separates confirmed input/output from active-call and delegate reservations; missing usage is conservatively charged and missing END retains the full reserve. Review the reached setting or reduce input. Higher approved ceilings require a new version and approval. Saved inputs, results, partial text and trace remain available; stopped Agent turns cannot be safely resumed or replayed with Continue/Regenerate/Edit-last. Send a deliberate new request after reviewing the limit.

Open **Library → Agents** to create a version using approved Functions, a downloaded chat model and finite budgets. Review and approve it, then select it on Home. Tasks shows the answer, trace, exact Approve/Deny proposals and shared budget usage. Waiting proposals survive restart. Native and worker cancellation require proven END; uncertain effects are never replayed. See [AGENTS_GUIDE](AGENTS_GUIDE.md) for setup, SDK/CLI, delegation and MCP.

## Your Python functions

1. Open **Setup → Set up Python**. Personal finds Python 3.13 or newer and creates a venv inside its data directory, using the SDK's existing uv/venv strategy. Ready shows its version and path.
2. Open **Library → Functions → New function**, paste your own function or upload a `.py` file. Inspection reads the signature without executing the source. If the file contains multiple functions, choose one. Add PyPI requirements, one per line, if needed.
3. Create the Function, review the exact source and dependencies, then choose **Approve code**. Generated or externally sourced code cannot acquire owner approval automatically.
4. Choose **Run on Home**, enter typed arguments and run. Results, user-code exceptions, bounded logs and cancellation status are in Tasks. Dependency installation progress appears there too; packages are installed in a per-function environment.

Runs on this computer with your user permissions. Not a sandbox. Resource checks and usage tracking. Not OS-enforced limits. Approval permits the entire source file and its dependencies to execute with your account's access. Cancellation and timeout drain the owned process tree before publishing a confirmed final status. An unconfirmed process end remains Unknown. If Personal crashes, the owner watchdog stops the child and the next startup records Interrupted only after confirmed exit.

The previous VM path remains under **Advanced**. Trusted local execution does not prepare a VM or issue VM qualification receipts.

Parameters support JSON scalar types, `Optional[X]` / `X | None`, `dict[str, X]`, `list[dict]` and `Literal[...]`; unannotated parameters accept arbitrary JSON. Nullable parameters may be omitted and then receive `None` unless they have a default. The form keeps source order with required fields first. Private functions whose names start with `_` are not offered as entry points. Unsupported annotations name the parameter and type.

Results automatically convert sets, frozen sets and tuples to lists; date/time values to ISO 8601; Decimal to text; Enum to its value; dataclasses and pydantic models to dictionaries; numpy scalars/arrays to Python values/lists; and pandas DataFrame/Series to records/lists. Nonfinite values become `null` with a log entry. Other unsupported values fail with “Return a JSON-compatible value (got <type>)”. `sys.exit`, including code 0, is a failed function call with its exit code. Missing imports suggest the package to add to **Dependencies**.

## Compatibility model (R1)

Open **Models**, select Qwen2.5 0.5B Instruct and review the real file sizes, licenses and source links. Explicit consent starts the catalog-pinned download. Pause/resume uses an HTTP validator and Range; hashes are checked before Ready. Product files are cached under `~/Library/Caches/splime/native-models` on macOS. Native setup is available only for catalog entries with a compatible runtime and resource estimate.

Send a prompt after Ready. The response streams with tokens/s and peak process RSS. The default thread count is the number of performance cores; Auto uses Metal when available. **Resources** can override these settings. Cancel stops the owned runtime process; successful completion requires both the final response and confirmed process exit. The compatibility path uses the pinned macOS arm64 runtime or a consent-bound official Linux CPU runtime overlay (arm64/x86_64); Linux qualification is recorded separately in STAGE_REPORT. Published catalog/release manifests remain unchanged. Model and llama.cpp license/source links are shown separately before downloading.

## Claude Desktop and Cursor (stdio MCP)

Keep Personal running. In **Integrations**, copy the complete generated `mcpServers` configuration. It contains the current interpreter and exact Personal home, so no shell activation or tokens in configuration are required. A portable example, for an installed command on PATH, is:

```json
{
  "mcpServers": {
    "splime-functions": {
      "command": "splime-functions",
      "args": ["--home", "/absolute/path/to/personal-data"]
    }
  }
}
```

Use the absolute installed executable if your client does not inherit PATH. Prefer the generated configuration from Integrations for the current installation.

- **Claude Desktop on macOS:** merge the `mcpServers` object into `~/Library/Application Support/Claude/claude_desktop_config.json` (Settings → Developer → Edit Config), then restart the client. See the [official MCP Python SDK host guide](https://py.sdk.modelcontextprotocol.io/get-started/real-host/).
- **Cursor:** merge it into `~/.cursor/mcp.json` for your account, or `.cursor/mcp.json` for a project, then reconnect the MCP server. See [Cursor's MCP configuration](https://cursor.com/docs/mcp).

The server exposes only explicitly approved owner Python functions with their signature schemas. Tool calls use the same Personal execution path, with source **MCP** in Tasks. Unapproved functions are absent; failures are returned as tool errors. Calls are not automatically replayed after transport failure. Only connect local clients you trust with the approved functions and your account's permissions.

Functions are immutable registry versions. Home and default MCP discovery select the latest approved version; a newer unapproved draft stays visible as a separate approval link. The detail heading shows a version and short hash. Old Solution URLs redirect; old API IDs and both MCP launch configurations remain compatible.

To configure a client with review and backup, run `splime-functions install --client claude-desktop --home /absolute/path/to/personal-data` (or `--client cursor`). It previews only the server entry and waits for `yes`; other configuration values stay private. `config` prints a ready block without writing it. Settings → Integrations also creates scoped loopback HTTP connections with exact Function versions, a lifetime, one-time configuration display and revocation.

For a worker, choose **Prepare worker export**, review the uv-resolved lock, and confirm creation of a new unapproved version. Approve that exact lock before exporting/publishing. Personal's unified Tasks query shows authorized worker Runs from configured daemon homes with an engine label and SDK Run ID. Missing worker fields stay Not recorded. `client.cancel(run)` and MCP `splime_cancel` acknowledge cancelling; cancelled requires the worker's confirmed process END. Lost acknowledgement is cancel_unknown; the call is never automatically repeated. See [Functions and MCP](docs/local-ai/FUNCTIONS.md) for commands, migration safeguards and limits.

## Models for local agents (Round B)

**Library → Models** contains the approved 19 text profiles and Qwen3-Embedding-0.6B. R1 profiles remain under **Compatibility profiles**, including GP6's Qwen2.5 0.5B. Review size, publisher license and both sources before selecting **Download and set up**. Pause preserves a validator-bound partial transfer; Resume verifies SHA256 before Ready. Ready means verified files, not that a model is loaded or runs fast.

The shared product cache uses `~/Library/Caches/splime/native-models` on macOS, `$XDG_CACHE_HOME/splime/native-models` (or `~/.cache/...`) on Linux and `%LOCALAPPDATA%/splime/native-models` on Windows. `SPL_MODEL_CACHE` selects an absolute, canonical owner-writable directory. A cache location is not download consent. Runtime availability is separate from portable cache placement; the qualified B runtime is macOS arm64.

A current model stays loaded between requests, with memory charged while idle. Slots retain a prompt prefix only for the same owner/session; a different session must positively erase the slot before use. **Unload model** and the idle timer end the owned process. A completed request confirms a final model response and an idle slot; it does not claim the persistent process exited. The R1 compatibility API still reaps its process after every generation, preserving GP6's original END contract.

**Setup** shows CPU tiers, available/installed RAM, disk and detected GPU support. `spl hardware` and `client.hardware()` read the same local inventory without installing drivers. **Fits / Tight / Won't fit** is a memory/disk estimate; expand **Compatibility details** for all terms and the sampling time. Speed remains unmeasured in the UI unless matching evidence has been recorded.

**Settings → Resources → Advanced** sets CPU threads, GPU Off/Auto/On, layers, context per slot and model slots. Defaults use detected performance cores, 4096 context tokens, one slot and Balanced. Selecting a model updates the proposed presets; review and Save Balanced/High if the existing limit cannot admit it. Presets use this machine and selected models, including KV/recurrent state, workspace, uncertainty and room for OS activity. A larger unrelated catalog entry cannot change your limit. GPU/CPU share one memory pool on Mac. These are admission and monitoring settings, not OS hard limits.

Function details disclose **Has side effects**. Changing it creates a version requiring its own approval. Agent **seconds** counts active generation/Function work; queue and human waits have separate configurable limits (30min /24h by default). Queue details name the occupied resource, its current work and position, and start automatically when admitted; Cancel remains available. Model verification, transfer and runtime setup have distinct actions and cancellation labels.

Resident models have separate native processes and isolated slots/cache. Resources → Advanced → Resident models:0 selects Auto from selected models, approved Agent choices and the memory preset;1–8 sets a manual allowance. Model threads share the allowance and leave one core for an approved Function caller. Idle models use LRU; active generations and Agents between steps (including human waits) keep their models. Queued requests remain cancellable. Lowering the allowance applies to new loads; accepted work keeps its resources. Unknown process END keeps its reservation until positively reconciled.

Agents can delegate across model profiles. The editor and approval review show the delegate version/model and pair memory estimate; the same profile counts once. Child usage settles into the parent exactly once, unused carved budget returns only after END, and parent cancellation drains the child. Review Resources if a manual resident allowance cannot hold both models.

While a delegate waits, its parent shows the same occupied resource and delegate name; Cancel remains available. Leaving the queue clears automatic-start text. Stopping Personal through the CLI or SIGTERM/SIGINT drains owned model processes before launcher exit.

Clarifying questions are a versioned Agent opt-in (`ask_user:true`). Pending questions survive restart and appear in Needs attention. Answer in Personal, with `client.agents.answer(run, text)`, or through scoped MCP `splime_answer`; answers never approve Function calls. Human waits use the configured answer timeout and do not spend active seconds. Exact question IDs/digests and idempotent operations prevent a retry from answering a different question.


## Structured output and Function model access

Owner SDK (Personal must be running for this exact home):

```python
from spl import SPLClient

client = SPLClient(personal_home="/absolute/path/to/personal")
schema = {
    "type": "object",
    "additionalProperties": False,
    "required": ["category"],
    "properties": {"category": {"type": "string", "enum": ["work", "personal"]}},
}
result = client.models.generate(
    "Classify this note: book the team meeting room.",
    profile="qwen3.5-4b", schema=schema, thinking="off",
)
assert isinstance(result, dict)
```

No model is downloaded by generate. Choose a verified/ready chat profile; when omitted, the first selected ready chat profile is used (otherwise choose one explicitly). `schema` omitted returns text; `schema` present returns a validated object. Native transport uses `response_format.json_schema.schema`, explicit `enable_thinking`, and `reasoning_effort` (`none` for off). Primary pinned protocol reference: https://github.com/ggml-org/llama.cpp/blob/b12722/tools/server/README.md . GP37 validates schema-only nonces on35B,4B and gpt-oss20B with thinking on/off.

Supported JSON Schema is bounded data: root object, `additionalProperties: false` for every object, at most32 properties/object, depth8, schema8KB; arrays need `maxItems`<=64. Primitive types, properties/required/items/enum, numerical/string/array bounds and descriptions are supported. External refs and arbitrary validators are refused. Invalid content, duplicate keys, arrays/scalars/null, extra fields, truncation or trailing prose fail; reasoning is never used as replacement JSON. No schema-free retry.

Agent definitions can pin `thinking` (defaultoff) and `output_schema`. A tool-using Agent has an explicit final structured step with no tools, charged to the same steps/tokens budget. This step is visible in trace; it is not a repair/fallback. A no-tool Agent can constrain its first response. Missing native usage after dispatch retains the full reservation; confirmed usage refunds only the proven difference. Known excess usage is reported and stops the run.

For a trusted owner Function, enable **Model access**, select allowed chat profiles and finite calls/tokens, then approve that new version. These permissions are included in the source/execution approval digests. Example code uses the injected lightweight task SDK:

```python
from splime_task import client

def classify_note(note: str) -> dict:
    schema = {
        "type": "object", "additionalProperties": False,
        "required": ["category"],
        "properties": {"category": {"type": "string", "enum": ["work", "personal"]}},
    }
    return client.models.generate(note, schema=schema, thinking="off")
```

This stdlib-only task facade needs no `splime` dependency inside a minimal Function venv. An installed full `SPLClient().models` inside the same owned runner resolves to the same task-scoped facade. The facade receives no owner sign-in codes, cookies or arbitrary owner endpoints. It exposes only this Function's accepted model requests, status and cancellation, with the approved profile/call/token scope. A Function called by an Agent spends that Agent lineage's existing budget once. Queue waits are visible and bounded; caller CPU/process holds remain. Task completion/cancellation requires both Python process END and every accepted model request END. Restart never replays the call or restores a capability.

Use this SDK for inference. Loading models directly inside a Function bypasses splime's resource owner and is unsupported. Trusted owner Python still runs with the owner's account permissions: the injected SDK scope is not an OS sandbox. Scoped model Functions currently execute through Personal; exporting that capability to a generic worker is refused before source execution. Generated/external code uses the B8 Docker profile and receives no automatic host task-model control channel.

Python3.13+ remains required for both Personal and Function environments. Older ready records need compatible environment setup; no3.12 path is added. 
Thinking reserves at most half the output allowance, capped at512 tokens, for reasoning within the same request. The remaining allowance is for the answer. No additional generation is hidden. Embedding profiles cannot generate chat. Nonreasoning templates are not advertised as supporting thinking.

The authenticated owner HTTP endpoint is `POST /personal/v1/local-ai/generate` with `prompt`, optional `profile_id`, `schema`, `thinking` and `max_tokens`. Poll `GET /personal/v1/local-ai/generations/<id>` and use its `/cancel` command. Normal Personal session/Origin/CSRF/generation checks apply; this is not an unauthenticated public inference endpoint.


## Qualification on this computer

In Models, select a ready chat model and choose **Qualify on this computer**, or run `spl models qualify qwen3.5-4b --home /absolute/personal-home`. The owner SDK also provides `ModelClient(home).qualify(profile)`. No models are downloaded. Qualification waits for existing requests and pinned Agents, can be cancelled, and temporarily holds the target runtime exclusively. Other requests remain in the normal cancellable queue.

The cold-load check, native tool call, schema-only nonce in both thinking modes and confirmed unload END produce a saved result: **Runs well**, **Runs slowly** or **Failed qualification**, with a reason. Runs well means a median TTFT at most5 seconds and speed at least8 tokens/s across these three probes; this is a transparent provisional speed threshold, not a general quality score. TTFT excludes load and starts at the first content or reasoning token. Peak memory is observed owned process-tree RSS, not total GPU allocation. Unobserved GPU offload remains Unverified.

Results record model/revision/file hashes, actual native template/build, runtime archive, requested and actual resources, and a static hardware fingerprint without user names/serials. Changed model, runtime, resources or computer marks measurements stale. Interrupted work is never replayed; an unresolved owned process retains the qualification lease until its exact END. The Agent editor warns about absent/stale qualification but still permits selecting that model.


## Local OpenAI-compatible API

Settings → Integrations → **Model API** creates a separate bearer connection for explicitly selected ready chat/embedding profiles and operations. Expiry is1–86400 seconds; the UI offers1 hour or24 hours. Revoke in the same screen. No downloads, browser sessions, Function rights or sandbox settings are granted. The loopback-only API retains Host/Origin/forwarding checks and has no CORS. Keep Personal running.

Copy the private configuration, then close it. With the official Python SDK:

```python
from openai import OpenAI
import httpx
client = OpenAI(http_client=httpx.Client(trust_env=False), base_url="http://127.0.0.1:PORT/v1", api_key="CONNECTION_TOKEN",
                max_retries=0, timeout=2400)
reply = client.chat.completions.create(
    model="qwen3.5-4b", messages=[{"role": "user", "content": "Hello"}],
    max_tokens=128, stream=True, stream_options={"include_usage": True},
)
for chunk in reply:
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="")
```

Supported surface: `GET /v1/models`, text-only `POST /v1/chat/completions` (plain/SSE, standard function tools, auto/none/required/exact tool choice, temperature/top_p/stop, strict bounded object json_schema), and `POST /v1/embeddings` (1–16 texts, float or base64 float32,1024 dimensions). Model IDs are the selected Personal profile IDs. Chat accepts max_tokens or max_completion_tokens1–8192 and reasoning_effort none(default)/medium. Reasoning remains separate from content. Unsupported parameters/modalities and json_object mode return explicit errors; this is a bounded Chat Completions subset, not the full OpenAI API. Schema limits are the same as the owner SDK. Tools are returned as data and never executed by this API.

All calls share B1 admission, process ownership, cancellable queue and END accounting. Up to8 accepted requests per connection,64 across API connections and128 pending across the native owner. A disconnect, revoke or expiry requests cancellation; memory/slots remain held until native END. SSE success/usage/DONE require proven successful END. Queued SSE has keepalives; its normal wait timeout is30 minutes. A client may choose a shorter network timeout. Known native context overflow is an explicit400; no silent context resize or fallback.

The private view also emits an OpenClaw `models.providers.splime` configuration using openai-completions and llama.cpp tool-schema compatibility. Optionally select an **existing** MCP connection: its separately scoped `mcp.servers.splime` entry exposes approved Functions and Agents, while the API token exposes models. Combining configurations adds no rights. Revoke/expire each independently. The configuration follows [custom providers](https://docs.openclaw.ai/gateway/config-tools/custom-providers) and [MCP](https://docs.openclaw.ai/tools/mcp); OpenClaw itself was not installed or end-to-end tested. Official Python SDK3.59.0 passed local GP39 without any external OpenAI request.


## Import your own GGUF model

Models → Import a model previews a regular local GGUF file or a public Hugging Face file at an exact40-character commit. Preview reads bounded metadata; copying/downloading weights requires explicit review of files, size, license and ancestry. A local import creates an independent managed copy, even if the catalog already contains the same hash. The built-in catalog and original files stay unchanged.

Imports show **Imported — not catalog-signed**. Owner-supplied original/modification/quantization records describe ancestry; SHA256 proves file identity, not those ancestry claims. The record preserves the exact source/revision, hash, metadata, embedded or explicit bounded Jinja chat template, optional projector identity and observed native build/template. Projectors are provenance records only; inputs remain text-only. Split GGUF files are refused. Unknown KV geometry shows Not assessed and cannot load using an invented estimate.

Import readiness is separate from qualification. Use **Qualify on this computer** before relying on tool/schema behavior; the Agent editor warns about absent/stale qualification. Interrupted transfers are not replayed after restart. Cancel preserves partial managed files for explicit removal. **Remove managed files** refuses loaded/active/approved references and removes only that import's known managed files, preserving its historical metadata. Source files and the catalog remain intact. Pinned public HF metadata was checked; new remote weights were not downloaded in this round.

Model API Integrations offers separate **Copy Python example** and **Copy OpenClaw configuration** actions. Up to64 active unexpired/unrevoked connections are allowed; revoked history does not consume that creation limit. Accepted requests with unknown END still retain their independent runtime holds.

Native generation records now freeze `resolved_model_identity` when accepted and `model_identity` from the exact loaded runtime before native dispatch: profile ID/revision, artifact SHA-256 values, explicit template/projector identities and engine release/archive identity, backend and observed build information. Queued work refuses `model_profile_changed` before dispatch if its resolved identity changes. Profile labels are not execution identity. Later catalog/import edits never rewrite these snapshots. Old records explicitly report `model_identity.status="unknown"`; no current-catalog reconstruction is attempted.

For Chat Completions, remove `chatcmpl-` from the returned response/chunk `id`, then use **`GET /v1/generations/<generation-id>/metadata`** with the same Model API bearer connection. This additive splime extension leaves compatible completion bodies unchanged. It returns provenance, requested/effective configuration, usage confirmation and request END, without prompt/answer text or diagnostics. Another connection cannot read it; expiry/revocation still applies. Legacy dispatched API records may use their saved caller namespace to authorize this metadata read, but their missing model identity remains unknown. The authenticated owner can also read `GET /personal/v1/local-ai/generations/<id>` under the normal Personal session boundary, including historical records after the API credential is revoked.


## Generated and external Python: Docker and explicit host consent

Functions marked **Generated by a model** or **External code** default to the existing DockerNodeRuntime and Docker pool. **Where this code runs** permits a separately reviewed host dependency lock and explicit consent for one immutable Function version. Its generated/external provenance is preserved and **Outside sandbox** is visible. A new version defaults to Docker again. An Agent proposal may receive host permission for exactly its pending call; automatic sandbox approval never authorizes host execution. Revoking host consent stops current work and waits for END. There is no automatic Docker-to-host fallback. Owner Functions remain trusted local code. Docker is not installed automatically: Setup links to the official Docker Desktop instructions, reports readiness, and asks before preparing the pinned Python3.13 image. Tasks never pull an image. The official default is pinned by digest; custom images must already be installed and pinned, support Python3.13+, and have no implicit VOLUME mounts.

The default is **Container limits enforced by Docker**: no network, all capabilities dropped, no-new-privileges, non-root, read-only root filesystem, bounded temporary storage, and memory/CPU/process/time limits derived from Personal resources. No owner home, credentials, Docker socket or private job controls are mounted. Explicit input/output folders are captured by directory identity and rechecked; Personal control homes, Docker credentials/socket and the product cache are protected. Selected folders can still contain sensitive data or sockets: review their contents.

Settings → Advanced sets defaults for **future** versions. Function/Agent versions pin the complete profile and approval digest. Changing any profile setting creates a new version requiring approval. Each weakening has its own explanation and confirmation, including read/write folders, higher/removed limits, writable root, custom image and capabilities. Container root has a separate strong warning. **Custom sandbox** shows the accepted weakenings on the Function, Agent, task and trace. Removing a container limit does not bypass the shared admission/accounting owner; actual observed use is still charged.

Network options are **None**, **Allowed HTTP(S) hosts** and **Full network**. The allowlist accepts exact lowercase DNS names, not wildcards/IPs/ports. A job-only isolated TLS proxy checks CONNECT, SNI, inner HTTP host and every redirect destination; direct connections remain blocked. Private/loopback/link-local resolution needs a separate acknowledgement. Its CA is job-scoped, never installed in host trust, with private keys removed only after helper END. This HTTP/1 proxy supports ordinary bounded requests/responses (4MB/16MB); WebSockets, HTTP upgrades, mTLS and applications pinning their own certificates are unsupported. Databases and other protocols require Full network at your responsibility. TCP-to-IP:port is a future candidate, not a current tier.

Dependencies use binary-only public PyPI resolution through the SDK's pinned `uv`, targeting Linux/Python3.13 and the Docker architecture. First review package names before resolution, which can read wheel metadata; then approve the exact wheel names, hashes and transfer size. Only those binary wheels are placed in the managed hash cache and installed offline inside the container. No source builds, host installation, VCS URLs or arbitrary indexes. Cached verified wheels are reused. Source, dependency lock and profile changes need a new version and approval.

Enable **Allow this Agent to propose Python code** in a new Agent version. `propose_function(source, dependencies, arguments?)` creates a Generated draft. **Ask each time** shows full source, arguments and profile for one exact call, not global approval or export. **Allow automatically in this sandbox** requires its own explicit version confirmation; new external dependencies still need both owner reviews. Model arguments, MCP and Model API connections cannot alter sandbox policy. A draft's one-call permission expires with its exact pending proposal and is invalid after revocation. After manual review, **Adopt as trusted owner code** creates a new Owner draft with review history and fresh trusted-code approval.

Docker tasks, preparation helpers, native models and Functions share Personal admission, task history and cancellation. EOF, missing containers and lost start replies are not END. The existing supervisor retains holds until exact Docker identities prove all worker/proxy containers stopped; restart only reconciles cleanup and never repeats execution. OOM is a distinct failure and ordinary Python errors retain exception text/trace. Generic worker export of these Docker source Functions is currently unavailable and explicitly refused; local Personal/MCP execution is supported. No trusted-host fallback is performed.

## Stage2.1 safety and lifecycle

Dependencies preview Python3.13 standard-library modules as **standard library, not installed**; these names never reach PyPI, including older declarations. Similar package spellings require a separate confirmation before index access. Custom sandbox review names exact hosts, folder mappings/modes, raised/removed numerical limits, capabilities, image and root. UI folders use rows; SDK profiles retain JSON.

Successful qualification is shared on this computer alongside the model cache, bound to hardware/runtime/model-file identity and explicit resource settings. Another Personal home can read the observations without adopting jobs or approvals. Hard owner death reclaims old exact model trees; inference is not replayed.

MCP Agent names are readable persistent aliases with exact version descriptions. Trace shows human delegate names and tool-call summaries. Terminal runs show no approval/question controls. A code proposal names its source hash and grants only one execution. Generated drafts group by Agent/run and have an explicit filter and confirmed unused-draft cleanup. Cleanup removes Library entries, retains immutable audit source, refuses active/used/referenced drafts and cannot restore deleted approval. Tasks granted once show **Approved for this run**.

Models offers an English **Choose GGUF file** control alongside manual paths. Uploads use bounded SHA256 chunks to this loopback Personal; choosing a file prepares a private preview copy, and import still requires source/license/size review. The original browser file is never modified. The temporary upload copy is removed only after verified managed setup. Invalid paths/links are rejected before content reads; invalid GGUF headers cannot become an imported model. Hidden pages stop model/Agent status requests; idle visible lists refresh every5seconds and active work remains fast.

Shared qualification follows actual model configuration (context, slots, model threads and GPU settings), hardware, runtime and file identities. Changing pool/admission ceilings alone does not erase a successful observation; capacity and admission checks still apply independently. Sandbox warnings use MiB/GiB, cores and seconds, with exact numeric values in title hints.

## GPU hardware, runtimes and driver setup

**Setup → Graphics** separates detected hardware, driver installation/loading,
Vulkan loader/device ICD, CUDA driver support versus toolkit, and ROCm device
recognition. Each GPU reports **Ready**, **Needs software** or **Unsupported**
with a reason. **Show install steps** contains distribution/vendor links and
commands for copying into an administrator terminal. splime never executes those
commands, installs drivers/system packages, or invokes sudo. An installed but
unloaded NVIDIA driver has separate reboot, Secure Boot and nouveau guidance.

**Rescan hardware**, `spl hardware --rescan`, and `client.hardware(rescan=True)`
refresh software facts. To address a running Personal explicitly, use
`spl hardware --rescan --home /absolute/home` or
`SPLClient(personal_home="/absolute/home").hardware(rescan=True)`. A shared cache
invalidation marker makes a standalone CLI rescan visible on Personal's next
profile read. Sessions survive; loaded models retain their recorded backend until
unloaded. Changed driver/backend/runtime identities make old qualifications stale.

The default is Metal on Apple Silicon. On Linux NVIDIA, Auto prefers a compatible,
explicitly installed official CUDA pair, then Vulkan, then a user-built CUDA runtime,
then CPU. Without separate CUDA consent it continues to use Vulkan. Intel uses Vulkan; official ROCm on supported Linux AMD when its installed software is
recognized, otherwise Vulkan. Unsupported/missing GPU software has an explicit
CPU plan. Hybrid graphics prefer the discrete device; Vulkan pins its device
index and NVIDIA PRIME offload, rather than quietly selecting integrated graphics.
Ambiguous identical devices without a unique PCI identity are refused.

**Resources → Advanced** controls GPU **Off / Auto / On**, layers and device.
Auto plans full offload when model/context/KV fit VRAM, partial layers when GGUF
geometry permits, otherwise CPU with a reason. Discrete VRAM reservations are
separate from RAM, under the same Personal owner; current free VRAM is not reduced
by the same reservation twice. Apple unified memory is reserved once. These are
admission estimates/accounting, not hard operating-system limits. GPU startup
failure before dispatch records the reason and, after confirmed process END,
tries prepared Vulkan then CPU runtimes. A missing fallback requires explicit
Verify and set up in Models; fallback never downloads unreviewed files. Reasons
remain visible in Setup, Models and agent traces. A runtime/backend change may require **Verify and set up** with reviewed
sources before the next load.

Models show backend, observed layer count and memory evidence. **GPU verified**
requires both positive native offload lines and observed device allocations:
owned NVIDIA process VRAM, AMD sysfs device usage (which can include other apps),
or owned llama.cpp Metal buffer allocations together with independent IOKit
device counters (which include other applications). Metal uses unified memory,
without a separate VRAM pool. Missing proof stays **Unverified**. Qualification records
its actual backend/driver/runtime; speed measurements are computer/request specific.

**Setup → Graphics → Download CUDA runtime** shows both official archive sizes,
SHA256 and licenses, with a separate unchecked consent. The managed runtime is
published atomically only after both archives verify and unpack successfully.
Cancellation keeps its reservation until installation END. Only a loaded,
compatible NVIDIA driver is needed. The toolkit is not needed. Selection checks
both the driver's advertised CUDA API and the pinned build's compute targets;
Rescan recomputes eligibility and shows a visible timed confirmation. Existing
loaded models retain their actual backend/variant until unload.

CLI review: `spl models cuda-runtime --home /absolute/home`. After reviewing exact
bytes, use `--download --consent --digest REVIEWED_PAIR_DIGEST`; cancel with
`--cancel`. SDK: `ModelClient(home).cuda_runtime()` then
`cuda_runtime(consent=True, runtime_digest=reviewed_digest)`. Reviewing an offer,
loading a model or rescanning never authorizes a CUDA transfer. Explicit next-load
selection uses `spl models backend auto|CUDA|Vulkan|user-CUDA|CPU --home ...` or
`ModelClient(home).select_backend(...)`.

Linux NVIDIA users may explicitly choose **Advanced: Build CUDA runtime** in Setup after
installing CUDA toolkit, CMake and a compiler themselves. This downloads only the
pinned official source, verifies the complete Git tree before extraction, builds
in a temporary managed directory, checks `llama-server --version` and a cached
model's real GPU load/VRAM, then publishes a fingerprinted managed runtime. Progress
and cancellation retain reservations until owned process END. No build runs from
viewing Setup or rescanning. See the [owner acceptance instructions](qa/golden/README.md#linux-nvidia-owner-acceptance).

## Guided setup and Chat

The first sign-in to a Personal home offers **Set up splime on this computer** once. Skip, close, finish and “Don't show again” are saved in that home. **Finish setup** in the header and **Setup → Open setup wizard** reopen the same guided steps. Python, graphics and model preparation reuse the ordinary Setup actions; nothing downloads automatically. The optional server step also lives in **Settings → Devices**: supply the Console account and worker tokens, test the connection, then save it. Tokens use the existing secret store; local features work without a server.

**Chat → New chat** starts a conversation with a ready local model, an explicitly chosen remote provider, or an approved Agent. Set up cached/local models in **Library → Models** first. Local chats share the native model queue, slots and resource accounting with Agents; **Stop** waits for confirmed END. Conversations, system prompts and messages survive restart. Rename, title search, edit/resend the last message, Regenerate, Copy and Export Markdown are available in Chat. Reasoning is collapsed when the model returns it. Plain model conversations keep **Tools are off**. An approved Agent conversation reuses its pinned Function versions, Ask/Auto rules, bounded budget and untrusted tool-result handling. Each message starts one canonical Agent turn. Tool calls/results and Approve/Deny appear inline; pending approvals survive restart. New Agent versions require an explicit switch. Per-turn limits can only reduce the approved budget; trimming keeps each previous turn and its tool-call/result pairs together.

For a remote provider, open **Settings → Integrations → Remote models**, save an OpenAI-compatible base URL and API key, and choose **Test connection** to list models. A manual model ID also works. Remote conversations say **“Remote · messages leave this computer”**. There is no local/remote fallback. Remote Stop closes this computer's stream; a provider may continue computing or billing. Other API protocols are not supported. Keys are stored separately from conversation data and exports. Removing a provider requires an in-page confirmation and deletes its stored key; old conversations remain readable. Remote Agent tools are off until this conversation explicitly allows local Function/delegate results to leave the computer. Existing Ask/Auto rules still apply.

Chat shows context use and window. Local counts use the native tokenizer; remote counts are conservative byte-based estimates against the window you enter. Oldest whole turns are omitted from an overflowing request with a visible notice; saved history is retained and never silently summarized. A last message or system prompt that cannot fit is refused with an explanation. **Start a new chat with a summary** is an explicit model request. Each conversation currently supports 50 turns and messages up to 32 KiB (Agent messages: 8 KiB). Enter sends, Shift+Enter adds a line, and Cmd/Ctrl+Enter sends; IME composition does not send. A length-limited response retains its text and offers **Continue**.

**Model settings** keeps the system prompt and supported sampling controls per conversation, with Precise/Balanced/Creative, reset and explicit **Save as default for this model**. Local context is bounded by the model metadata and the memory fit/admission check. Remote settings expose only the supported OpenAI-compatible subset. **Run on: Auto / GPU / CPU** and GPU layers apply to the next message; the header and response show the actual backend/layers. Context/backend changes show memory and a reload notice before confirmation and refuse to displace an Agent or another conversation using the model. Models → Prompt has the same Run on controls. GPU is unavailable with a Setup link when graphics are not ready.

Models sort by all profile files' total size (smallest first by default). Sorting and **Hide models that won't run on this computer** persist per home. The filter uses the existing total RAM/VRAM fit assessment, keeps temporary free-memory shortages visible, and never hides imports or downloaded/cache entries. Reference-only legacy profiles are absent from the chooser. Download/setup actions show explicit consent and license links.

## Desktop launcher (macOS and Linux)

From a stable Python environment containing this checkout or installed splime:

```sh
splime-personal desktop install --home /absolute/path/to/personal-data
splime-personal desktop uninstall --home /absolute/path/to/personal-data
```

Install is also offered in the last setup step and **Settings → General**. It creates a per-user application for this interpreter and explicit home, with no system installation. A click starts Personal detached if needed, logs to `personal.log` in that home, and opens it through the same private POST bootstrap as the CLI. No credential enters the URL or history. A second click reuses the running service. Temporary uv/uvx cache interpreters are refused; install splime in a stable venv first. Windows desktop integration is unsupported.

The default browser is sufficient. The optional `splime[desktop]` extra provides a pywebview window and a separate pystray process when the OS supports them. If unavailable, the browser and launcher keep working; `desktop.log` explains the missing tray. Linux tray support needs an existing AppIndicator/StatusNotifier integration (such as Ubuntu GNOME's extension and GI library); no OS packages or drivers are installed by splime. The menu opens Personal, shows current model status, unloads idle models and quits after confirmed process shutdown. **Start splime at login** is opt-in in Settings and off by default. Uninstall removes this launcher's user integration and autostart entry, retaining the Personal home and unrelated owner files.

## Chat layout and progressive disclosure

Chat keeps messages in a separate scroll pane and the composer at the bottom. Streaming follows the newest message while you are at the bottom; reading older messages shows **Jump to latest**. The header has one model/backend chip, the Agent/tools chip, a settings gear and a conversation menu. Message actions have accessible icon labels; they stay visible on touch and appear on hover or keyboard focus with a mouse. Normal completion does not add a status line.

The settings gear opens a side panel, or a full-screen sheet on mobile. Presets, Run on, temperature, output/context size, memory estimate and system prompt are visible. Advanced contains the remaining supported controls and per-turn Agent budgets. Save, model-default Save and Reset are in the footer. Reload confirmation and held-model refusal remain unchanged. Current chat backends do not advertise a safe continuation/prefill operation through this API: **Continue** sends a marked system action with an instruction to avoid repeating the previous answer. It is not shown as a new message written by you.

Agent turns show a collapsed steps/Functions/approvals summary. Pending approvals stay prominent outside it, and decisions read **Approved by you / Denied by you**. Counter details are expanded only on request, with a warning near a budget limit. Agent editing keeps limits/timeouts and Advanced controls collapsed; all values are still submitted.

Home starts with chat, a Function/Agent and three built-in Studio scenarios. **Customize Home** adds existing Studio presets, renames shortcuts and changes their order. **Pin to Home / Unpin from Home** in Studio controls these shortcuts separately from Studio's own pinned cards. From a Function or Agent, create a Studio scenario, save it and pin it. Prompts, model settings and workflow steps remain in the preset; **Edit scenario** opens its editor. An Agent's model still changes through its normal version review and approval.

**Remove from Home** removes only the shortcut and offers **Undo**. Presets, Functions, Agents and their history remain available. An explicitly empty Home stays empty after restart; **Add action** and **Restore defaults** remain available. Restoring defaults changes the shortcuts, not customized preset configurations. The separate **Finish setup** hint can be hidden. Home customization does not run a task, prepare a model or grant permissions. Concurrent changes from another tab require review rather than silently overwriting each other. Home opens the latest saved preset; a differing draft offers an explicit choice and remains preserved. Archived or unavailable scenarios have a visible recovery/removal state.

Recent conversations/tasks and one safety/limits information line remain on Home. Explicit trust and sandbox warnings remain at approval/execution. A ready model has **Open in Chat**; performance metrics are compact, with Technical details and Quick test collapsed. Destructive actions use in-page confirmation. Server tests clear the previous result immediately, show testing progress and accept only the latest attempt; token fields are cleared after reading and only the trusted connection form stores tokens in the secret store.

## Studio, task models and media

Studio runs Transcribe, Find speakers, Read text and Describe image through the shared model owner. Library → Models supplies task search, license/fit filters, comparison and explicit runtime setup; ⌘K / Ctrl+K opens global search. Library → Recipes creates unapproved Task Function drafts. Inputs are scoped media references uploaded in chunks; Resources shows their storage and expiry cleanup. Host/Docker decoding follows the selected runtime placement. See [Task models](docs/local-ai/TASK_MODELS.md) for SDK examples, Model access v2, consent and qualification details.

### Custom task-model bundles

For a compatible custom image, speech, OCR or other task model, choose **Task adapter bundle** in Import. Select the supported adapter architecture, local model components or compatible verified cache components, then set up its engine and pass **Measure** for that task. The imported profile can then be selected in Studio and pinned in an Agent's Task tool. Approval and the actual trace identify its exact profile and revision; unavailable selections stop instead of silently switching models. Raw GGUF/ONNX/safetensors extensions do not guarantee runtime compatibility. See [Task Models](docs/local-ai/TASK_MODELS.md) for the current bundle and language policies.

## Process workspace

Studio → Processes uses the same versioned process service as approved Agent tools. Discover operations, add or replace steps, bind public inputs and producer outputs, review changes, validate, save a version and run it. Parameters follow the declared schema. A Function is one observed step; its internal loop is not shown as independently managed jobs. The graph shows real dependencies and expanded saved-process instances. Execution is sequential in dependency order.

Conversation, Process and Results views share the selected process/version/run. Open conversation preserves its messages and draft; **Use for the next question** explicitly selects the process or historical result without sending a message. This context does not grant an Agent permission to run, cancel or edit it. Existing saved Agent versions need their own explicit **Manage SPLIME processes** scope and approval.

Draft changes, reviewed proposals, saved versions and accepted run snapshots stay separate. Review shows changed steps and affected results. Editing while a run is active does not rewrite that run. Old results remain visible during a new run or a failed update; reuse requires an explicit compatible policy and confirmed END. Cancel targets the accepted run; unknown acceptance is checked before an explicit repeat.

Results use versioned presentations over actual public outputs and scoped artifacts: text/Markdown, JSON, tables, metrics, charts with a data-table alternative, files, supported images and audio. Previews are bounded and labelled when truncated. Original downloads retain the complete output. Unknown representations fall back safely; result HTML/JavaScript is not executed. See `docs/personal/PROCESS_PRESENTATIONS.md` for the extension contract.

**Pin to Home** keeps the exact saved process version and starts no work. **Schedule this saved version** opens the existing native calendar editor with that version. Repeated work requires durable Sources and reusable approved code, models, permissions and finite budgets. Preview the timezone/future times and expiry before enabling. Calendar edits preserve target, inputs and expiry; pause/revoke prevent future starts. A missing source or withdrawn approval remains a visible execution problem. Temporary attachments and one-call permissions do not become recurring authority.
