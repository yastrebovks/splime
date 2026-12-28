# Changelog

All notable changes to the `splime` package are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.7.6] - 2026-12-28

- Connect an external MCP server from Personal settings. Review the destination and arguments before each tool call. If a service stops responding after a request, check it before trying again.
- Route remote model and external MCP requests through a local SOCKS5 proxy without authentication. Local connections stay on this computer.
- Run up to four independent Python functions concurrently in Studio. Steps wait for their inputs. Functions that use models or declare side effects stay sequential. The default is one branch.
- Switch between English and Russian or import an additional JSON language pack.
- Keep instructions specific to each Studio step. Review a saved process before editing it. Existing revisions retain their original instructions.
- Optional controls add versioned Function descriptions, richer Task search and manual text skills. These controls are off by default.

## [0.7.5] - 2026-12-25

- Review a plan in Chat, see which steps are complete and follow the current step. Check model choices and revise individual instructions before starting.
- Keep the next message and its attachments while editing an earlier turn. Chat warns you if another tab has changed the conversation.
- Save selected results and run a process again with new files. Replacing a file preserves the assignments of the other inputs.
- Stop a pending run, recover an interrupted step and distinguish model activity from a completed response in Chat and the browser tab.
- Inspect and revise a process in Studio. Internal step conversations stay out of the chat list.

## [0.7.4] - 2026-12-20

- Plan multi-step tasks in Personal, review proposed changes, undo edits and reuse approved processes with new inputs.
- Keep clarification answers and attached files through planning retries. Check that saved parameters match the steps that use them.
- Use local and remote models with explicit decisions about data transfer and tool execution.
- Switch interface languages under Settings → General. English is the default. Chat language follows the conversation independently.
- Keep the Server and Console on the same release identity. The main database remains at schema 54 and the collector at schema 2.

## [0.7.3] - 2026-12-11

- Restore reviewed recipe and historical producer source bytes: these texts are content-addressed inputs, not formatting-only implementation details.
- Keep the structured Function run-plan error and coherent declared Console identity fixes.
- Prepare complete functional CI with exact installed SDK/Server packages, absolute interpreter identity, Node prerequisites and explicitly synthetic portable unit fixtures.
- Align Server installation and migration documentation with the coordinated release.

## [0.7.2] - 2026-12-11

- Return the intended structured Function run-plan error when model access is unavailable.
- Keep Console source-preview declarations coherent while preserving artifact-only build evidence and strict file-integrity checks.
- Keep historical Console post-release fixtures bound to their original release identity.
- Document functional acceptance separately from the remaining strict static-analysis debt.

## [0.7.0] - 2026-12-11

- Add customizable saved Studio workflows, Home actions, real Function/Agent schedules and scoped SDK/MCP/Model API connections.
- Add signed Public Hub Agent/Workflow recipes, exact required-Function review/adopt/approve/bind and preserved nullable/composite inputs.
- Enforce explicit installed-framework requirements without replacing the SDK; preserve legacy signed releases and independent Object/Adapter access.
- Configure content-free delivery to the official collector for new homes, with opt-out and a supported initial transport override; preserve all existing home policies and collectors.

- Distinguish total Agent/Function token budgets, model context and response length; show confirmed usage and active/delegate reserves, count native vision input, and prevent truncated-tool dispatch or unsafe Agent replay. New Agent defaults use32768 total tokens with independently approved response limits.

- Add task catalog v2, multilingual search, Studio’s four local task executors, scoped media and task SDK/Function access.
- Add explicit runtime placement and version/one-call consent for generated/external host code, with END-aware cancellation and shared admission.
- Preserve legacy model identities and upgrade Personal schema 27 → 28 independently of daemon/server schemas.
- Add deterministic task qualification, official recipe drafts, Task tools, image attachments and runtime/media controls.

## [0.6.2]

- Cancel local model streams when their HTTP client disconnects; require confirmed process END for Cancelled.
- Make the generated official OpenAI client example connect directly to loopback.
- Refresh the closed MCP component integrity manifest for the tested modules.
- Coordinate SDK, private server and Console identity; schema 54 unchanged.

## [0.6.1]

- Fix server Worker-detail reads blocking concurrent worker connect and heartbeat.
- Keep Console/server release identity aligned; schema 54 unchanged.
- Log safe connection-error stack locations without private exception values.

## [0.4.13] - 2026-10-14

### Fixed

- Anonymous Public Hub reads respect HTTP 429 `Retry-After` with a bounded retry
  budget and visible progress. Long waits and exhausted retries report a specific
  rate-limit error; receipt POST requests are never replayed automatically.
- Public current-process dependency diagnostics show one bounded summary of
  publication, installed and loaded versions without component/source paths.
  `SPLClient.inspect_dependencies(ref)` exports every comparison as a list
  without running the artifact; missing-package errors retain complete payloads.
- Catalogue synchronization negotiates bounded, resumable, content-addressed
  transfers and atomically commits complete snapshots, including large objects
  and intentionally empty catalogues. Small legacy snapshots remain supported.
- Catalogue and permanent event failures have actionable diagnostics separate
  from connection health; heartbeat and independent work continue.
- Unusable synchronization responses retain unacknowledged events for bounded
  retry with their original IDs. Only validated matching receipts acknowledge
  work; response validity is reported separately from network reachability.
- Malformed optional receipt diagnostics cannot interrupt healthy heartbeats
  or block independent acknowledgements. Diagnostic normalization validates
  JSON field types and preserves confirmed authentication, transport and
  invalid-response evidence over conflicting body metadata.
- Commercial catalogue revision conflicts invalidate the affected Console
  cache before one bounded recovery attempt. Recovery preserves the selected
  offer, price and account/session context and reports failed refreshes.
- Self-identity uses `/whoami` and the canonical owner profile without requiring
  the user-directory `teams:read` scope.
- Console displays an inline themed startup shell before external resources,
  with timeout/retry recovery. Concurrent SHA-256 verification, verified module
  execution and conditional asset reuse reduce redundant startup transfers.
- Candidate checks install built wheels in isolated environments and exercise
  anonymous execution with pandas 2 and 3. Private server wheels are excluded
  from the public GitHub release upload declaration.

### Compatibility

- Requires Python 3.13 or newer. Anonymous current-process Public Hub execution
  keeps using the caller's environment; version warnings do not install packages.
- Server schema 49 is a forward migration. Deploy the server before upgraded
  daemons. Rolling back across this migration requires restoring the matching
  database backup and the previous server artifact together.

See `release/0.4.13` for validation records and the release procedure.

## [0.4.12] - 2026-10-03

### Fixed

- Console archives now carry the same schema-3 integrity contract used by the
  browser bootstrap, including stylesheets, every public asset and the build
  fingerprint. Fingerprint ordering is independent of the host locale.
- Windows embedded-cache writes no longer attempt POSIX directory fsync.
  Bounded reads preserve binary bytes, including CRLF and control-Z, and
  read-only cache trees are removable without following symlinks.
- Release regression checks preserve published history, portable SQLite
  fixtures and the required NumPy/pandas test dependencies.

The 0.4.11 source tag was retained for audit history. Its Console archive did
not pass deployment verification and was not deployed or published to PyPI.

## [0.4.11] - 2026-10-03

### Added

- Public Functions and native Pipelines can explicitly opt into
  `current-process-v1` at publication. On CPython 3.13, the embedded client
  passes native Python inputs directly and exposes the returned object through
  `run.value`, including pandas DataFrames and NumPy arrays.
- Signed v2 manifests capture dependency provenance. Missing dependencies stop
  execution before published code loads; version differences produce warnings.
  Dependencies remain managed by the caller's environment.

### Fixed

- Native Pipeline result normalization preserves shared references and concrete
  container cycles, and reports cyclic explicit result-wrapper chains without
  recursion errors or rendering caller data.
- Release identity generation updates Console module cache queries, server
  framework requirements, README installation commands and Docker defaults.
- The server no longer implicitly selects an adjacent framework source tree.
  Local source and wheel development require an explicit selection.

### Compatibility

- Existing signed public releases keep their original execution profile. The
  current-process profile requires a new release published with that profile;
  `trust=True` does not change an existing release's contract.
- Native inputs are passed by reference and may be modified by published code.
  The profile does not install packages, isolate user code, enforce hard
  timeouts, or cross Docker, subprocess or remote node boundaries.

## [0.4.10] - 2026-09-30

### Added

- Pipeline adapters now transport non-JSON values across per-node
  `venv-subprocess` and Docker boundaries in both directions. Exact adapter
  dependencies are verified in the target environment; same-format fan-out
  shares one canonical artifact, different save identities create variants,
  and kept runs resume from verified frozen variants.

### Fixed

- Isolated adapter transport now rejects closed-schema, path, file-type,
  hard-link, identity-race, size, checksum, adapter-identity and dependency
  tampering before decoding or user code. Adapter and execution failures are
  stage-specific, diagnostics are bounded, and the SPL-free runner blocks
  access to an accidentally installed conductor package.
- JSON-native isolated calls retain their exact legacy inline protocol and do
  not create adapter staging or artifact directories. Ambiguous untyped
  non-JSON outputs provide `.as_format(...)` repair guidance, while run-level
  adapter overrides retain precedence and provenance.
- Anonymous Public Object run receipts are now flushed within one bounded
  shutdown allowance, so short-lived embedded clients reliably report ordered
  `started` and terminal states without delaying Object execution or hanging
  interpreter shutdown when the registry is unavailable.
- Public runtime locks now use the closed `spl.public_runtime_lock.v3`
  installed-framework contract. Verified third-party wheels remain isolated,
  while the installed `splime` 0.4.10 distribution is the sole compiler and
  execution authority; the separate public-worker distribution is removed.

## [0.4.9] - 2026-08-24

### Fixed

- Public Objects now execute through the installed `splime` framework. The
  erroneous separate public-worker distribution and its artifact contract have
  been removed; signed runtime locks contain only Object dependencies and the
  minimum compatible framework version.
- Isolated embedded environments receive an authenticated projection of the
  installed framework and reject dependency wheels that attempt to provide or
  replace the `spl` package, including via wheel `.data` projections, or install
  Python startup hooks.

### Compatibility

- The change is additive to the existing framework, daemon, cookbook and
  private execution APIs. Public releases using the corrected runtime-lock
  contract require `splime>=0.4.9`.

## [0.4.8] - 2026-08-21

### Added

- Revision-aware Object and Library Adapter Descriptions, deterministic public
  eligibility, immutable signed public releases, and capability-negotiated
  compatibility behavior.
- Anonymous public resolution, manifests and verified bundles plus
  ``SPLClient.embedded()`` for daemon-free, exact-release local execution.
- A dedicated deterministic public catalog, canonical server-rendered profiles,
  active release history, Similar Objects, authenticated votes, full-download
  accounting, and privacy-minimized best-effort embedded run receipts.
- `SPLClient.call()` and `submit()` now accept closed per-Run `adapters`
  mappings for independent input and output transport. The public registry
  includes inline JSON, opaque files, UTF-8 text files, binary files,
  DataFrame JSON-split/semicolon-CSV/XLSX, and PNG/Pillow; custom adapters use
  the same generic lifecycle without adding library branches to the Run core.
- Adapter-backed remote Runs use atomic input/bundle admission, verified
  content identities, claim-fenced downloads and explicit two-sided policy for
  custom code. `FileInput` stages an existing regular file without decoding it
  in the caller.

### Compatibility

- Published 0.1.2 through 0.4.7 artifacts were inventoried without assuming a
  contiguous version sequence. Restored wrappers preserve confirmed historical
  facade spellings; unsupported additive operations fail before mutation.
- Omitting `adapters` preserves the legacy JSON request/result shape. Existing
  `Deployment.run()` edge adapters, `.as_format(...)`, resume behavior and
  immutable Object source/version identities are unchanged.

## [0.4.6] - 2026-07-30

### Added

- The integrated daemon can advertise bounded Worker-operation, installed
  build, telemetry-policy, and terminal execution-manifest evidence to a
  compatible server. Missing or invalid additive evidence remains unknown;
  none of these fields proves capacity, compatibility, or readiness.
- Terminal Run synchronization can include an allowlisted manifest digest and
  summary plus producer-node evidence derived from exact retained artifact
  identity. Full manifests remain local.
- Release tooling now separates tracked declarations, externally resolved
  source revisions, artifact-side build evidence, and host deployment
  receipts. No tracked component identity is required to contain its own final
  Git commit or artifact hash.

### Changed

- Typed archive rejections are terminal for the affected outbound sync event
  instead of being retried forever. Other retry behavior is unchanged.
- All new daemon/server fields are additive. Existing YAML/IR, public Python
  imports and signatures, local object/version/run identities, retained data,
  and local-only daemon operation remain compatible with 0.4.5.
- `allow_unfenced_claims` retains its 0.4.x-compatible default of `true`.
  Changing that default remains deferred to a future major release.

## [0.4.5] - 2026-07-27

### Changed

- **Docker isolation default:** object Docker runs now use a cold per-run
  container with only that run directory mounted read-write. Warm pooling
  requires explicit `docker_pool_enabled`/`--docker-pool-enabled` consent and a
  positive pool size; enabling it warns that pooled containers share the runs
  directory and are only for single-tenant, mutually-trusting workloads. On
  the audit host, 15 already-local hardened Python-image starts measured
  119.9 ms median and 137.1 ms p95 (about 105.1 ms median above native Python
  startup); this measurement is host-specific.
- **Privacy default:** daemon observability now uses ``metadata`` telemetry.
  Inputs, results, error details, stdout/stderr, and artifact bodies stay local.
  ``diagnostic`` adds only redacted/truncated errors and stdout/stderr;
  ``full`` also opts in to redacted inputs, results, and supported text artifact
  bodies. The active level and withheld-content state are visible in daemon
  diagnostics and the Console. Historical data already retained by a central
  server is not erased automatically.
- Credentialed daemon/server requests, including URLs with username/password
  userinfo, now require a direct HTTPS endpoint and never follow redirects.
  Exact loopback HTTP remains available for
  development with a warning. The only other plaintext exception is the exact
  Docker-host callback route carrying only a run-scoped capability. Deployments
  using HTTP or redirects must reconnect with
  ``spl-daemon server-connect --server-url https://your-server/api`` (or pass
  the final HTTPS ``server_url=`` to the Python client) before upgrading.
- Nodes returning `None` now record a JSON `null` instead of an unfreezable value. Their fingerprints change, so the first run after upgrading recomputes them once. Cached/resumable state for other nodes is unaffected.
- Finite Python integers and floats retain the 0.4.4 JSON acceptance contract,
  including integers outside JavaScript's safe-integer range. The Console
  displays received finite numbers without claiming exact representation for
  every Python integer; a versioned lossless browser-number protocol is
  deferred to 0.5.0. Non-finite floats and strings containing lone UTF-16
  surrogates are still rejected before persistence.
- **Daemon retention default:** omitted `keep` deliberately remains `True` for
  `SPLClient`/daemon runs. Although the API design also supports
  `keep=False` and `keep="on_failure"`, older workers accidentally forced
  every daemon run to `True`; preserving the observed default prevents an
  upgrade from deleting existing callers' run data. Local `Deployment` runs
  continue to default to `"on_failure"`.
- The `allow_unfenced_claims` compatibility setting defaults to `true` in
  0.4.5 so pre-0.4.5 daemons can finish unfenced work when no fenced claim is
  active. Every accepted legacy write warns and is audited. It remains `true`
  in 0.4.6; a future major release may flip it after operators have confirmed
  that every daemon advertises claim fencing.
- Self-hosted servers no longer default to SPLime's Firebase project or API
  key. Identity providers must be configured for each deployment. The removed
  Firebase API key was a public client-side realm identifier, not a secret;
  this corrects a trust boundary, not a leaked secret.
- `require_approval_exec` was never enforced; the control has been removed.
  Run approval is not implemented.

### Fixed

- Edge adapter summaries (`run list/show`, run progress, daemon run routes) no
  longer let the save half mask a higher-precedence load half: `source_level`
  now reports the dominant half (`run-override` > `edge` > `pipeline` >
  `port-default`), and each row additionally carries additive `save_level` and
  `load_level` fields. Previously a resume that overrode only the load half at
  run level was summarized as `pipeline`.
- Daemon startup now locks its home before opening SQLite or replacing the
  endpoint, keeps a stable per-home Docker identity with generation fencing,
  and refuses a second live daemon with an actionable endpoint/PID message.
  Docker cleanup is label-scoped and handles attributable unlabeled legacy
  pools without a global prefix sweep.
- Docker pool selection and reservation are atomic; eviction cannot remove an
  in-use lease, stale generations cannot execute against a replacement, and a
  timed-out lease is quarantined and destroyed instead of being reused.
  Native POSIX worker timeouts now terminate and reap the complete process
  group. All finite managed-subprocess timeouts, including environment builds,
  fail closed on Windows until Job Object support is available; fresh local
  daemon execution is therefore POSIX-only in this release. Windows lock-file
  privacy continues to depend on an owner-private inherited home-directory
  DACL.
- Real ``NodeRemote`` worker callbacks now authenticate with a short-lived,
  run- and node-scoped capability. The worker environment and callback protocol
  receive no daemon master token, registered node identities are compared with
  exact JSON types, and the callback credential is revoked when the run becomes
  terminal. Native and ``venv-subprocess`` runtimes execute trusted code under
  the daemon's OS user and filesystem permissions. The scoped capability limits
  the normal worker protocol; it does not prevent arbitrary same-UID file reads.
  Use Docker, subject to reviewed mounts and Docker-host trust, or OS-account
  isolation for code not trusted with that user's daemon endpoint state.
- Run telemetry is redacted and bounded before queue persistence. Run-linked
  queue payloads have a seven-day TTL, compact after acknowledgement, and
  cascade when their local run is deleted. Full-telemetry artifact collection
  rejects symlink/reparse entries and enforces pre-materialization component,
  file, aggregate-body, accepted-count, and total-directory-scan limits. Scan
  truncation/unavailability is reported as a lower-bound count instead of an
  exact count; POSIX uses descriptor-relative no-follow access and the portable
  fallback revalidates directory/file identities around each bounded read.
  Metadata node/text/stream-size work, synthesized stream collection, explicit
  pointer handling for contract-unreadable JSON, and repeated-value replacement
  are bounded as well; truncation and omissions remain explicit.
- Object registration is now all-or-nothing: every bundled pipeline validates
  function/import references, ports, links, UUIDs/cycles, and runtime/adapter
  tags before any aggregate row is written. Valid YAML remains stored
  byte-for-byte unchanged.
- Daemon workers now receive the exact stored `keep` policy. `keep=False`
  removes terminal run files and `keep="on_failure"` removes successful run
  files only after the manifest and required sync are durable. Failed
  `"on_failure"` runs retain their seven-day expiry, while a compact run record
  survives transient-file cleanup.
- Current clients acknowledge transient delivery only after the result and all
  requested artifacts are fetched. Older clients receive a bounded 15-minute
  post-terminal lease, renewed by result/artifact reads, before one daemon
  scheduler thread performs cleanup. Failed downloads remain unacknowledged for
  retry. Pending sync, active runs, historical pre-migration rows, and internal
  server-job artifact handoff remain protected.
- Transient resume behavior is explicit: `resume(..., keep=False)` is rejected,
  and already removed parent state reports that it cannot be resumed. Use
  `keep=True` for a reliably resumable chain.
- Pre-authentication server rate limits now always reserve a stable effective-
  peer bucket before credential validation. Rotating invalid `Authorization`
  values cannot create fresh buckets, and raw credential text is never used as
  a rate-limit key.
- Administrator authority, target-state and last-administrator validation, the
  protected grant/revoke mutation, and its audit event now share one serialized
  database transaction. A revocation committed by another worker therefore
  takes effect before any later protected mutation.
- Non-finite timeout values are rejected at configuration boundaries and again
  immediately before subprocess or container creation. `NaN` and infinities
  can no longer leave a spawned child behind when a runtime API rejects the
  timeout.

## [0.4.4] - 2026-07-14

### Added

- Owner-scoped library reads now distinguish same-slug libraries across users;
  canonical ids and unique `@handle` references are accepted throughout the
  server, daemon, and SDK read/run boundaries.
- `SPLClient.whoami()`, `SPLClient.users()`, owner-aware
  `client.library.list/get/grants`, owner annotations, `owned` library rows, and
  D1 resolution receipts are available without changing old payloads.
- Console Settings supports a one-shot handle claim and shared-library views
  show owner badges only when a same-slug collision is visible.

### Changed

- Library-scoped reads and runs now auto-resolve exactly one accessible foreign
  same-slug match after the caller's own namespace misses. Ambiguity is a loud,
  sorted candidate error; writes never auto-resolve.
- Destructive boolean inputs are strict and invalid spellings return 400.
- Live functions with positional-only, keyword-only, variadic, or captured
  closure inputs are rejected before publication because the current YAML
  shape cannot preserve them.

### Fixed

- Acceptance hotfixes (F-01..F-04c): the closure guard no longer rejects functions whose
  comprehension or generator reads their own parameters (a nested generator lists enclosing
  parameters as free variables); the server-channel heartbeat records a cause on every failure
  path, backs off, re-handshakes and is restarted by a watchdog, and the sync queue drains in
  bounded batches with a terminal-failure guard for oversized/unserializable events; D1
  auto-resolve applies to the daemon's machine token, not only to console users; the channel
  breaker opens on a threshold, recovers through a coalesced half-open probe, state surfaces
  probe as well, and retries are decided by failure phase (a TLS handshake timeout never reached
  the server and is retried for any method).


- Provider identities no longer derive canonical account ids from lossy email
  normalization; immutable provider subjects map to opaque user ids, with
  exact-email legacy adoption and fail-closed mismatches.
- Invalid or offset-misordered token expiry values can no longer keep a token
  active; legacy malformed values are quarantined with audit records.
- Team-policy grant provenance and transactional recomputation remove derived
  access when membership or policy state changes.
- Sync retries are idempotent through daemon locking and a transactional server
  inbox that returns stored results on replay.
- Local and server run transitions use guarded compare-and-set semantics,
  persist `starting` before worker launch, recover stale nonterminal work, and
  freeze terminal results.
- Fixed full-admin development credentials and Console token-secret inference
  are removed; dev sessions are random and loopback-only.

### Operations

- Run `spl-server reconcile-team-policy-grants --home <server-home>` once after
  upgrading and inspect skipped legacy grants. Refactor and republish any live
  functions that the stricter serializer rejects; existing YAML is unchanged.

## [0.4.3] - 2026-07-11

### Added

- `SPLClient.pull(...)`, `POST /server-objects/pull`, and `spl-daemon pull`
  now mirror one accessible server object into the local daemon cache with
  `pulled`, `skipped`, `failed`, and `ambiguous_names` receipt keys; repeat
  pulls are idempotent by content hash.
- `SPLClient.pull_all(...)` and `spl-daemon pull --all` now mirror the visible
  server catalog with owner/library filters, dry-run planning, progress output,
  and failure-tolerant aggregate receipts without writing anything during
  `dry_run=True`.
- `spl-daemon doctor` now reports the selected enrolled owner/machine identity
  and stored/stale server-connection counts, while `spl-daemon connections-list`
  and `spl-daemon connections-prune` expose and clean stale connection rows.

### Changed

- Bare-name lookup misses in `SPLClient.signature()`, `describe()`, `inputs()`,
  `outputs()`, and `decomposition()` now explain when the daemon has no server
  connection and point to `client.connect_server(...)` or `client.pull(...)`.
- Bare-name local lookup misses now name same-name objects stored under other
  owners and ask callers to pass `owner=`/`library=` or reconnect under that
  identity; local object tables show an `owner` column only when multiple owners
  are present locally.
- Publishing a same-name local object under another owner now adds a receipt
  warning and daemon log line explaining that this creates a separate object
  whose versions do not continue the other owner's chain.
- No server-side changes are required for the pull wave; the SDK and local
  daemon use the existing server catalog/object surfaces.

### Fixed

- Multi-identity safety: heartbeat sync now sends only events owned by the
  currently enrolled owner, holds events for other identities pending for a
  later reconnect under that owner, and adopts legacy pre-enrollment events
  under the first connected owner with an explicit daemon log line.
- Pulled server-origin mirrors stay addressable after a daemon restart without
  a server connection; bare-name lookup now uses the last enrolled owner
  identity even when the live remote connection lease is absent.
- Current server credentials are selected deterministically for the daemon
  home's machine id before falling back to newest `updated_at`, so a fresher
  active row from another machine cannot silently change the caller identity.
- Ownerless failed-enrollment rows no longer participate in daemon identity
  selection: failed enrollments stay `enroll_failed`, repeated attempts reuse
  one pending row, old homes backfill the machine sidecar from a single owned
  active connection, and doctor/logs warn when identity degrades to `local`.
- Offline integrity: stored `status='connected'` credentials no longer make
  publish, local sync kicks, or server proxy routes wait on the central server
  after restart or network loss; live-channel decisions now require a recent
  successful heartbeat/connect, local mutations return immediately, and
  `/server/*` proxy failures include `central_server_unreachable`.
- Offline heartbeat failures no longer replace enrolled identity rows or delete
  their secrets; already damaged replaced identity rows are reported by doctor
  with a reconnect remediation.
- Server lease rejection safety: heartbeat 401/403/404/409 responses now keep
  the stored owner identity as `needs_reconnect`, leave secrets intact, keep
  bare-name local lookup under the enrolled owner, and ask users to reconnect to
  restore sync.
- Test safety: pytest now forces an isolated daemon home and file-backed
  secrets, fails fast on attempts to open `~/.spl-daemon`, and runs cookbook
  smoke against a temporary local daemon instead of a live user daemon.
- Client offline presentation now treats `central_server_unreachable` the same
  as a missing server connection for `machines()`, `libraries()`, server object
  listings, and describe freshness, while bare-name fallback reports a
  `client.pull(...)` remediation instead of surfacing the raw proxy failure.
- Remote signature cache lookups are owner-concrete: bare remote-node refs are
  enriched with the current stored owner before cache access, so changing daemon
  identity cannot return another owner's cached signature.

## [0.4.2] - 2026-07-10

Republish of 0.4.1 with a daemon lifecycle fix. The `v0.4.1` tag exists in git
but was never published to PyPI: the CI gate caught a shutdown race before the
artifact was uploaded. 0.4.2 contains everything listed under 0.4.1 below plus
the fix.

### Fixed

- Daemon shutdown now joins local run threads (30s bound) before store
  teardown; closing the SQLite-backed store is idempotent and serialized under
  the store lock, and post-shutdown run-state writes degrade to a logged
  warning instead of crashing the interpreter (CI segfault in
  `test_yaml_compat_corpus`).

## [0.4.1] - 2026-07-10 (tagged, not published to PyPI; superseded by 0.4.2)

Docker-line follow-up for the 0.4 runtime release. No migration is required:
public APIs, YAML, daemon HTTP contracts, object-level `RUNTIME_BACKENDS`, and
non-Docker pipelines remain compatible.

### Added

- Per-node `docker` runtime for Python function nodes, using the existing
  SPL-free work-dir protocol (`input.json`, `result.json`, generated module,
  stdlib runner, stdout/stderr files, artifacts).
- Daemon-side image delivery for Docker nodes: the daemon pre-ensures the
  object environment image or passes explicit `runtime_config.docker.image`
  through `node_runtime_environments`; local client runs require the explicit
  image.
- `spl-daemon doctor` now reports per-node Docker availability with actions for
  missing Docker CLI, unreachable daemon, local client runs without an image,
  and nested object-Docker worker contexts.
- Cookbook guidance for choosing `native`, `venv-subprocess`, or `docker`
  node runtimes, including an opt-in explicit-image Docker example.

### Changed

- Docker nodes use shared hardening and user-option helpers plus a dedicated
  node-network helper: `auto` and `none` run with `--network none`, while
  explicit images that need runtime network access can set
  `runtime_config.docker.network` to `enabled`.
- Per-node Docker manifest records use `resolved.image_tag` instead of a
  Python interpreter path; explicit images now get the same stable
  `config_hash` in daemon and local runs.
- Object-level Docker workers set an additive environment marker so nested
  per-node Docker is rejected before execution.
- Docker node container names include a short random suffix to avoid retry
  collisions with containers left behind by hard Docker daemon failures.
- Connected `SPLClient.signature()`, `describe()`, `inputs()`, and `outputs()`
  now auto-resolve a bare local miss through the accessible server catalog when
  there is exactly one matching server object; duplicate names require explicit
  `owner=`/`library=` instead of assuming a default library.
- `SPLClient.run_show(id)` now auto-routes local retained-run ids to the local
  manifest store when `local` is not set; daemon 404s report the detected id
  namespace, `runs()` hints at `runs(local=True)` when local retained runs
  exist, and `client.resume()` rejects local run ids with the `Deployment.resume`
  remediation.
- `SPLClient.decomposition()` and `draw_pipeline()` now use the same connected
  bare-name server catalog fallback as `signature()`; object list reprs label
  local/server/catalog scope, `describe()` warns when a newer server version is
  visible, and `forget()` receipts say that only the local cache was changed.

### Fixed

- Object-level Docker runs are covered against retained manifests, `run-show`,
  `run-prune`, owner-only retained-state permissions, and daemon resume.
- Object-level Docker resume stages parent retained state into the mounted run
  directory before the container worker starts and resolves that staged path
  against the run root instead of the worker current directory.
- Docker node failures report non-zero exits, missing `result.json`, and
  timeout cleanup in the same node-scoped error family as `venv-subprocess`.
- The daemon worker's legacy `Deployment` fallback preserves the node
  environment provider so Docker node image metadata is not dropped.

## [0.4.0] - 2026-07-09

Preparation release for multilingual pipelines, implemented on Python only:
adapters split into save/load halves with artifact tags, runs become persistent
data with manifests and resume, and runtime becomes a per-node property. The
public API and 0.2.x/0.3.x YAML stay compatible; the only intended default
change is `keep="on_failure"` for local runs.

### Added

- Save/load adapter halves behind the unchanged public `Adapter` facade;
  artifact refs carry an additive `tag`; mismatched halves fail loudly on the
  tag comparison before any bytes are read; additive `!DSaveAdapter` and
  `!DLoadAdapter` YAML forms.
- Built-in `json` default edge adapter with a four-level resolution hierarchy
  (port default -> pipeline -> edge -> run override) that records the winning
  source level per edge; the JSON-native inline short-circuit stays byte-
  identical (ADR-002).
- Run-level adapter overrides keyed by `(alias, port)` on `run()` and
  `resume()` — no node republish needed.
- Static save/load tag compatibility warnings at pipeline build and daemon
  registration, plus an optional `example` probe via
  `spl-daemon doctor --pipeline`.
- Versioned run manifests with deterministic node fingerprints (single core
  fingerprint module); retained state lives under `SPL_RUNS_HOME` /
  `<daemon_home>/runs` with owner-only permissions.
- Resume from a recalculation set `S`: selected nodes plus descendants
  recompute, everything else is frozen and digest-validated; every resume
  creates a new run with `parent_run_id` lineage.
- Run management: `spl-daemon run-list/run-show/run-prune`, daemon
  `POST /runs/<id>/resume`, `DELETE /runs/<id>`, `/runs/prune`,
  `/runs/tag-stats`; client `runs()/run_show()/resume()/prune_runs()` with
  local variants; 7-day retention TTL for kept failures.
- Per-node runtime tags (`native`, `venv-subprocess`, reserved `docker`) with
  adapter-style resolution recorded in manifests and run progress;
  `venv-subprocess` executes function nodes through the SPL-free runner and
  honors `runtime_config["node_timeout_seconds"]`.
- Local edge-tag statistics aggregated from retained manifests.
- Converter-node recipe in the cookbook and a bilingual
  fail -> change -> continue demo notebook.
- Server-connection quality: technical machine display names are reconciled
  with server-side token names, and the daemon client exposes `list_tokens()`.

### Changed

- `keep="on_failure"` is the new default for local runs; successful default
  runs still clean up (manifest materialization is deferred for successful
  runs per ADR-003), failed runs retain state with a TTL.
- Retained state is redacted by default: `run-show` summarizes inline values
  unless full output is explicitly requested.
- Reserved `run()`/`resume()` parameter names emit a warning when they collide
  with free pipeline input ports.

### Fixed

- Daemon-side `venv-subprocess` nodes: functions restored from `object.yaml`
  no longer break module generation (YAML `inspect.getsource` results fall
  back to the IR function body).
- Non-JSON inputs into `venv-subprocess` fail fast with a clear error naming
  the node and port instead of a raw serialization traceback.
- Adapter compatibility warnings deduplicate by content, not object identity.

## [0.3.0] - 2026-07-08

Portability and correctness release for environment resolution, worker
execution, release gates, and public-surface checks. No breaking changes to the
public API, HTTP contracts, database schema, `object.yaml` format, or run-dir
file protocol; new run-report fields are additive.

### Added

- Local interpreter resolution by environment name for server-origin objects;
  `env_python` is provenance, not an execution authority. Substitutions are
  logged, exposed in run state/progress, and reported by doctor on minor-version
  mismatch.
- SPL-free execution for supported functional nodes: the daemon generates a
  flat Python module and runs it with a stdlib-only runner; pipelines, async,
  decorated, and spl-importing functions stay on the legacy worker with an
  explicit `worker_runtime` marker.
- Environment builds prefer `uv venv --relocatable` + `uv pip install --strict`
  with a transparent pip fallback; the selected builder is recorded in build
  records, `install.log`, and the environment spec hash.
- Parameterized release gates: `Release/release.sh VERSION` and
  `tools/bump_version.py` centralize version sweeps and pre-publish checks.

### Changed

- Daemon and server signature contracts pin provenance semantics for `env`,
  `env_python`, and `env_python_version`.
- Python HTTP clients get default timeouts (60 s control, 300 s streaming);
  calls that block until a run finishes honor the caller's `timeout_seconds`
  and are exempt from the default cap.
- Enrollment accepts only `http`/`https` URLs with a non-empty host.
- Public examples and installers use the canonical `from spl import SPLClient`.

### Fixed

- Deduplicated synced versions no longer relink a non-null `remote_version_id`;
  collisions are logged.
- Shim/facade re-exports are locked by parameterized public-API tests.
- Landing checker validates public notebook markers and Docker deployment pins
  against the package version.

## [0.2.5] - 2026-07-07

Presentation and pipeline-output release. No breaking changes: the new view
types subclass `dict`/`list`, so code that indexes, iterates, calls `.get()`,
compares with plain containers, or serializes with `json.dumps` is unaffected.

### Added

- Compact notebook/terminal views for service-shaped payloads (new internal
  `spl/_views.py`). Object listings, run records, signatures, decompositions,
  inputs/outputs, artifact and event lists now render as bounded, human-readable
  tables in the terminal (`__repr__`) and in Jupyter (`_repr_html_`) instead of
  dumping raw JSON. Each view is a thin `dict`/`list` subclass, so the
  underlying data and its programmatic access are unchanged.
- `PipelineGraphWidget` prints a one-line summary (title, node/link/port counts)
  instead of its graph JSON.

### Changed

- Pipeline results are normalized into typed artifacts on the daemon worker.
  Values the JSON protocol cannot carry are materialized through registered type
  adapters, walking nested mappings/sequences with stable, de-duplicated artifact
  names. Values with no adapter raise a clear `TypeError` naming the path and type
  and pointing to `add_adapter(...)`. Explicit `__spl_artifacts__` declarations are
  copied through as before.

### Tests

- Seven new tests: four for the presentation views and three integration cases
  for the worker's result normalization and artifact naming.

## [0.2.4] - 2026-07-05

Library-governance release for the client SDK and daemon; the client-side
counterpart to the server's `libraries:write` scope. No breaking changes.

### Changed

- Central-library admin operations (create/update/delete, grants, references,
  copies, entry removal) authenticate with the user token as
  `Authorization: Bearer <user_token>`; reads use the user token when present and
  fall back to the machine token. With no user token, the client fails fast with a
  clear `401` instead of sending a request the server would reject.

### Fixed

- Deleting a whole central-server library now fails clearly instead of calling a
  missing endpoint: `client.library.delete()` raises `NotImplementedError`
  (pointing to the Console archive action or `client.library.remove_entry()`), and
  the daemon route `DELETE /server/libraries/<ref>` returns `501 Not Implemented`.

## [0.2.3] - 2026-07-04

Bugfix release. No API changes.

### Fixed

- Publishing a function defined inside an `if`/`with`/another function no longer
  fails with `IndentationError`: the source is dedented before `ast.parse` in both
  places that read it (`serialize_function` and the IR parser entry).

## [0.2.2] - 2026-07-04

Hotfix release. Version 0.2.1 was prepared but never published; its fixes ship
here. No breaking API changes.

### Fixed

- Nodes pulled from a server run on machines with a different Python layout: the
  daemon resolves a usable interpreter for server-origin objects (stored path →
  same-named env → local `default` → the daemon's own interpreter) and repairs a
  local env whose interpreter has disappeared.
- TLS certificate verification is consistent across host Python installs — all
  HTTPS calls to the central server (including streaming artifact uploads) verify
  against the bundled `certifi` CA store. New pinned runtime dependency: `certifi`.

### Changed (from the unpublished 0.2.1)

- README "Project status" no longer pins a hardcoded version number.
- `sphinx-build -W` no longer fails on a duplicate `NodeRemote` object description.

## [0.2.0] - 2026-07-03

- Public API cleanup (WP-07b): implementation moved behind `spl` facade with
  warning shims, deprecated 0.1.4 aliases removed.
- Run progress and `doctor` hardening, docs regeneration, canonical test suite.

## [0.1.5] - 2026-07-03

- Fixed scoped signature lookup.

## [0.1.4] - 2026-07-02

- Object identity and reconcile; API reorganization (facade, receipts, views,
  deprecations); cookbook smoke test.

## [0.1.3] - 2026-07-01

- `register_env` defaults to the daemon interpreter (seamless native and
  container workflows).

## [0.1.2] - 2026-06-30

- Early pre-release packaging.

## [0.1.0] - 2026-06-29

- Initial release: turn trusted Python functions into versioned, portable nodes
  reusable across projects and executed locally or remotely.

[Unreleased]: https://github.com/yastrebovks/splime/compare/v0.7.6...HEAD
[0.4.13]: https://github.com/yastrebovks/splime/compare/v0.4.12...v0.4.13
[0.4.12]: https://github.com/yastrebovks/splime/compare/v0.4.11...v0.4.12
[0.4.11]: https://github.com/yastrebovks/splime/compare/v0.4.10...v0.4.11
[0.4.10]: https://github.com/yastrebovks/splime/compare/v0.4.9...v0.4.10
[0.4.9]: https://github.com/yastrebovks/splime/compare/v0.4.8...v0.4.9
[0.4.8]: https://github.com/yastrebovks/splime/compare/v0.4.7...v0.4.8
[0.4.7]: https://github.com/yastrebovks/splime/compare/v0.4.6...v0.4.7
[0.4.6]: https://github.com/yastrebovks/splime/compare/v0.4.5...v0.4.6
[0.4.5]: https://github.com/yastrebovks/splime/compare/v0.4.4...v0.4.5
[0.4.4]: https://github.com/yastrebovks/splime/compare/v0.4.3...v0.4.4
[0.4.3]: https://github.com/yastrebovks/splime/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/yastrebovks/splime/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/yastrebovks/splime/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/yastrebovks/splime/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/yastrebovks/splime/compare/v0.2.5...v0.3.0
[0.2.5]: https://github.com/yastrebovks/splime/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/yastrebovks/splime/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/yastrebovks/splime/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/yastrebovks/splime/compare/v0.2.0...v0.2.2
[0.2.0]: https://github.com/yastrebovks/splime/compare/v0.1.5...v0.2.0
[0.1.5]: https://github.com/yastrebovks/splime/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/yastrebovks/splime/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/yastrebovks/splime/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/yastrebovks/splime/compare/v0.1.0...v0.1.2
[0.1.0]: https://github.com/yastrebovks/splime/releases/tag/v0.1.0
