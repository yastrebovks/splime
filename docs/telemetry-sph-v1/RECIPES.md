# Portable recipes v1 (final wire contract)

Capabilities: `spl.public.recipes.v1`, `spl.personal.recipe_import.v1`. The legacy
`/public/v1/catalog` and Object/Adapter manifests are unchanged. Recipe discovery
is `/public/v2/recipes`; immutable release envelopes are
`/public/v2/recipes/{release_id}`. `latest` is discovery only.

Server recipe storage is the feature-owned owner-only `public-recipes.sqlite3`,
schema 1. The established main Server database and release identity stay at
schema 54, preserving existing Console wire and database compatibility. A recipe
publication reads publisher authority and signed dependencies from the existing
registry under its store lock; its release and idempotency receipt commit in one
feature-database transaction. No cross-database mutation or implicit downgrade of
an existing database is performed.

Manifest schemas are `spl.public_agent_recipe_manifest.v1` and
`spl.public_workflow_recipe_manifest.v1`. The executable schema is published in
`schemas/recipe-manifest-v1.json`; all contract objects have closed fields.
Envelope schema `spl.public_recipe_distribution.v1` binds `origin`, `manifest`,
`manifest_hash`, `bundle_hash`, detached Ed25519 signature and release identity.
Canonical JSON and the existing signature payload `manifest_hash:bundle_hash`
are reused. A key in an envelope never establishes trust: consumers resolve the
key in an independently configured exact-origin trust set. The default public
origin uses the packaged official registry key. Local curator fixture trust is
separate and explicitly labelled development; fixture runs are not public usage.

Public recipe input schemas use portable typed fields. Functions are exact
signed public-release references, plus an exact source digest for independently
reviewed local reuse. No installed local IDs, paths, grants, private inputs,
schedules or weights are exported. Model artifacts include role/format/bytes,
SHA-256, immutable revision and HTTPS source; runtimes include exact target
artifacts and ABI/backend contract. Weights are reviewed/prepared separately.

Personal endpoints (existing session/Origin/CSRF guards apply):

* `GET /personal/v1/hub`: local fixture/catalog availability and installations.
* `POST /personal/v1/hub/preview`: `{operation_id,distribution,variant_id,bindings:{models:{ref:local_id},functions:{ref:local_version_id}},allow_derived:false}`. Returns a durable plan with `id`, `plan_digest`, three-axis `fit`, `missing`, exact permissions/licenses, `definitions`, `allowed_actions`. It does not execute or download.
* `GET /personal/v1/hub/plans/{id}` recovers that exact plan after transport loss.
* `POST .../{id}/install`: `{operation_id,plan_digest}` creates native local drafts/preset. No approval or execution is implied.
* `POST .../{id}/approve`: `{operation_id,definition_digests,reviewed_permission_ids,plan_digest}` checks every exact definition digest and every permission ID before delegating native approvals.
* `POST .../{id}/qualify`: `{operation_id}` starts the existing exact-profile runtime qualification; no automatic retry.
* `POST .../{id}/run`: `{operation_id,inputs}` invokes ordinary Agent or Studio workflow execution with pinned local IDs and normal admission/END checks.
* `POST .../{id}/diff`: `{distribution}` validates the new signed release and returns public changes and preserved local draft state. Updates always install alongside; old runs/versions/schedules stay pinned.

Each mutation key is durable and conflicts on changed content. Partial import is
recoverable with the same key using native publication/save idempotency. Local
bindings are frozen in a plan; changing model/quantization/settings needs a new
explicit derived plan and approval. Unknown runtime/fit is not a rejection; hard
integrity/permission/runtime incompatibility cannot be overridden. Current
native Workflow execution supports acyclic serial graphs (`concurrency:1`,
`on_error:stop`); unsupported parallel/continue semantics are reported before
installation. Edges and typed bindings are checked even for serial graphs.

Web handoff: `POST /public/v2/recipes/{release_id}/handoff` issues a public-ref-only
single-use short-lived nonce. Personal consumes via the Hub origin; nonce grants
no local authority. The envelope download is the manifest-file fallback. No
localhost scanning, credential URL, redirect or return URL is supported.

Local Hub compatibility projection: `/personal/v1/hub?origin=...&query=...`
fetches the unchanged `/public/v1/catalog/search` and exposes `legacy_items`
with canonical URLs, then negotiates new recipes independently. Missing recipe
capability preserves old Functions/Adapters. No additional fields are sent to an
old server. `/personal/v1/hub/release?origin=...&release_id=...` retrieves and
verifies one immutable signed release using bounded streaming.

Development signing trust has a separate explicit review at `POST /hub/trust`:
`{operation_id,origin,key_id,public_key,reviewed_fingerprint}`. The fingerprint
must match the exact Ed25519 key and is stored separately from downloaded bytes.
The official origin cannot replace the packaged trust pin through this path.
`GET /hub/trust` reveals only public signing-key metadata. No execution grants
are created. All substantial Hub operations use the existing bounded Personal
request executor; there are no background catalog polls.

Set `SPL_PUBLIC_HUB_ORIGIN` explicitly for a loopback development Hub; production
defaults to the official HTTPS origin. Optional `SPL_TELEMETRY_PUBLIC_ORIGIN`
connects server-owned pages to the collector's thresholded public projection.
Only exact recipe cohorts are shown; unavailable, unconfigured and insufficient
evidence are distinct. No raw account/install data is requested.

An accepted web handoff can be consumed at `POST /hub/handoff` with
`{operation_id,origin,release_id,nonce}`. Personal fetches from that exact
capability source and returns only a verified distribution for review. Same
operation recovery is idempotent; it creates no drafts, grants or run.

Public discovery metadata has an 8 MiB bounded local cache; offline responses
include its date and stale state. Cache eviction does not touch installed
versions, user drafts, execution history or results. Local model qualification
uses its accepted pending ID before any older finished measurement; it never
automatically repeats a measurement after transport loss.


### Owner recipe release history

Console exposes the owner panel at `#registry?view=recipes` (`#library?view=recipes` remains an alias). Read access and write authority are shown separately. The panel uses real preflight, exact-digest publication, stored immutable export and explicit per-release withdrawal; it never publishes during preview.

Authenticated owner-user reads use `objects:read` and `libraries:read`; publication and withdrawal retain the existing write scopes and exact manifest review. `GET /recipes/releases?query=&kind=agent&limit=24&offset=0` returns `spl.owner_recipe_releases.v1`, `items`, `has_more` and `offset`. Each summary contains the immutable `release_id`, `identity`, `title`, `summary`, `kind`, `manifest_hash`, `created_at`, `withdrawn`, `public_path` and `distribution_path`. History includes withdrawn releases; only the authenticated owner's rows are selected. Limits are bounded to 100 items per page.

`GET /recipes/releases/{release_id}` returns `{"schema":"spl.owner_recipe_release.v1","release_id":"…","created_at":0,"withdrawn":false,"distribution":{}}`, where `distribution` is the exact stored signed envelope, including for a withdrawn release. A different owner's ID and an unknown ID both return the same `recipe_unavailable` 404. Exporting a record does not republish it or grant runtime permission. These routes use feature schema 1 and leave the main Server schema at 54.

### Web to Personal review file

The public release page offers an ordinary same-origin POST form at `/public/recipes/{release_id}/handoff`. It accepts an empty body and requires the exact configured Hub `Origin`. The attachment `recipe.splime-handoff.json` is `spl.public_recipe_handoff.v1`, containing the origin, immutable release ID, nonce, five-minute expiry, signed-manifest path and `grants_execution:false`. It has `Cache-Control:no-store`, `Referrer-Policy:no-referrer` and `nosniff`. The form shares the existing bounded nonce inventory. No localhost probing, custom protocol handler, browser token, credential or execution grant is involved. The signed-manifest download remains a separate visible fallback.

In Personal, explicitly import and review this file through Hub. The consumer calls `/personal/v1/hub/handoff` with only `operation_id`, `origin`, `release_id` and `nonce`. Before consuming the remote nonce it persists a home-owned journal keyed by the digest of this exact origin/release/nonce. A reload or retry with a new UI operation ID reuses the first durable session; a lost ACK therefore does not consume the reference under a second identity. Successful verified signed bytes are kept in that journal and returned idempotently, with `preview_only:true` and `grants_execution:false`. This step creates no native drafts and runs nothing. Independent origin/key trust, binding review, exact approval, qualification and execution remain separate. An expired or unavailable unconsumed reference offers the original signed-manifest fallback and preserves the saved local session.

## Typed bindings, trust review and saved-source export (build after 147)

Recipe and Studio binding validation share JSON Schema assignment rules. A
Function `result` uses its exact parser-derived output schema, including scalar,
array items and nullable unions. Input fields retain `value_schema` regardless of
the UI control. `json_text` is the explicit serialized JSON output; a `result`
binding never coerces a value to text. Incompatible bindings identify the step
and argument before installation. Confirmed Function results are checked again
before a dependent step is dispatched; original child results remain readable.
Unknown output schemas do not prove a narrower destination schema.

The selected variant's top-level, requirement and model capability lists are
mandatory. Runtime contract, engine, distribution target and backend are checked
before draft creation and again on actions/replay. A different release may be an
explicit derived configuration; an unsupported contract/backend is never silently
substituted. Runtime qualification remains distinct from declared capabilities.
Catalog requirements indexes are evaluated locally with cached hardware/file
facts; no hardware is sent to search. Recipe and legacy catalog cursors remain
separate. A memory model with `complete:false` has unknown working memory:
`required_bytes:null`, known artifact bytes separately, no invented zero KV or
workspace estimate. The absence of model weights does not establish zero total
Function working memory. Legacy all-zero workload estimates project an unknown
total while their immutable signed facts and known zero model/download bytes
remain unchanged.

`GET /personal/v1/hub/trust` retains `origins` and also returns `custom_keys` and
separate package-pinned `official` metadata. Existing `POST /hub/trust` requires
an independently reviewed exact origin/public key/fingerprint. Revocation is
`POST /hub/trust/revoke` with `{operation_id,origin,key_id,
reviewed_fingerprint,confirm:true}`. It is idempotent and does not mutate saved
plans, results or snapshots. New preview/install/approve/qualify/run operations
recheck trust. Saved plan reads return `policy.status=blocked` and no executable
actions when trust was revoked; historical results remain readable. Trust errors
carry `details.action=review_hub_trust`. Official trust cannot be changed here.

Publication preparation starts at `GET /personal/v1/hub/export/sources`, listing
exact saved Agent versions and Workflow configurations. Read-only
`GET /hub/export/source?kind=workflow&id=...&version=N` confirms an explicit older
saved configuration; nonexistent versions are not replaced by latest.
`POST /hub/export`
accepts `source:{kind:'agent'|'workflow',id,version?}`, public
`identity:{owner,library,name,version?}`, public
`metadata:{title,summary,recipe_license,code_license}`, and selected immutable
`dependencies` keyed by exact saved Function ID. Before public metadata is chosen,
empty/unavailable mappings return owner-only `state:needs_mapping` and
`required_dependencies` with names, schemas, source and known exact public
candidates. They never fabricate a public release identity.

After public metadata and licenses are supplied, an unpublished local Function
produces `state:needs_dependencies`: a `manifest_template` plus
`required_functions` with public `function_N` refs and canonical
`portable_object` payloads. This downloadable publication draft contains no local
Function/Core IDs or private bindings. Console first creates each private
Function draft through `POST /recipes/dependencies/drafts`, displays ordinary
publication preflight, and requires explicit ordinary Function activation. Only
then does `POST /recipes/dependencies/resolve` return actual immutable release
pins and exact schemas from the stored source metadata. Console fills the draft
slots and performs the ordinary full recipe preflight and explicit publication.
Preparing or importing the draft never publishes or executes a Function.
The payload's canonical environment is `portable`; Server recomputes its content
hash and reuses an existing exact content-addressed version on replay.

`POST /hub/export/dependency` accepts `{function_id,origin,release_id}` and resolves
bounded signed public metadata under the configured origin trust. The exact Core
version must match the saved Function. It returns a complete `dependency` for the
guided selector; full dependency closure and licenses still require the existing
Server publication preflight. A successful export returns `state:review`, strict
`manifest`, `source_snapshot_digest`, and `review` with public instructions, code,
models, access and licenses. Release/version UUIDs are generated, no publication
or execution occurs. Credentials, grants, local bindings, remembered inputs,
files, history, schedules, weights and quality datasets are excluded. Unsupported
private worker/native executor or installation-local Function model-access dependencies receive a concrete portability
blocker. Arbitrary instruction/source text still requires the owner's explicit
public-content review; automatic checks do not claim to detect every secret.
