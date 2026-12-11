# Personal usage and Hub recipes

This page describes usage controls and Hub recipes in Personal 0.7.0.
The contracts are `spl.personal_telemetry.v1`, `spl.personal.recipe_import.v1`
and `spl.public.recipes.v1`; existing Server `/sync`, operational Runs and
Object/Adapter distribution keep their separate contracts.

## Start Personal

After installing the candidate framework, run:

```sh
splime-personal
```

The launcher starts or reuses a background instance, opens its browser and uses
`~/splime-personal` regardless of the terminal's current directory. A new home
opens initial setup; an existing home opens Home. No sign-in code is required.
The owner-controlled launcher grants the local browser/SDK session; private
APIs still require that session, with loopback Host/Origin, CSRF, generation and
installation checks. Model, Function, Docker, MCP and Model API permissions are
separate from local access and from statistics consent.

For another home, including a path with spaces:

```sh
splime-personal --home "/absolute/path/My Personal"
splime-personal --no-browser --home "/absolute/path/My Personal"
```

`open`, `serve` and `stop` remain explicit commands; `serve` is foreground and
opens no browser unless `--browser` is supplied. An occupied preferred port
causes ordinary background launch to choose another port; it does not stop a
different home. Existing homes and explicit desktop-launcher paths are not moved.
See the main [Personal guide](../../PERSONAL.md).

## Privacy, delivery and coverage

New homes default to optional technical sharing ON and show a dismissible notice.
For a **new home**, content-free sharing is enabled and its initial collector is
`https://splime.io`. Committed events use the bounded outbox and ordinary delivery
worker; confirmed delivery requires a collector acknowledgement. Existing homes
retain their saved collector, including an unconfigured origin, custom endpoint,
credentials and opt-out. No historical events are reconstructed.

Private, offline and test installations can choose their initial transport before
creating a home: `SPL_PERSONAL_COLLECTOR_ORIGIN=https://collector.example`, or
`SPL_PERSONAL_COLLECTOR_ORIGIN=off` for no configured outbound collector. The exact
`off` value leaves local counters/capture enabled; it does **not** change the
sharing policy. Other values use the same HTTPS/loopback-origin validation as
the owner configure API. This environment setting never changes an existing
home, even when its saved origin is empty. To stop sharing, use Usage opt-out or
`splime-personal usage off`; to configure an existing home, use `usage.configure`.

Open **Settings → Privacy & usage** (`#settings/privacy`). One switch controls
optional Personal analytics and optional Hub usage receipts. OFF clears unsent
upload events and prevents new optional uploads; Tasks, local counters, model
use, necessary catalog requests and local hardware matching continue. A request
already in flight may have reached the collector; OFF cannot undo accepted data.
ON begins a new future-only privacy epoch without backfilling the OFF period.
Collected-data deletion is a separate, explicitly confirmed action.

The page reads actual serializer output for **Preview actual pending JSON**. It
shows pending event count/bytes, delivery state and last successful delivery.
`Not sent yet`, unavailable information and zero observations are distinct.
Local counter rows distinguish lifecycle status and confirmed END where captured.
Local export contains content-free counts, policy and coverage, not task inputs,
results or history. Safe facts include successful startup, entity family/revision
creation, authoritative execution transitions and actual generation usage;
unknown token counts stay unknown. Instructions, prompts, responses, Function
source/arguments/results, files, paths, private names and credentials are excluded.
Private model identities are installation-scoped pseudonyms; public identities
require trusted public manifests. Hardware uses existing measurements, including
one Apple unified-memory pool, without an extra idle hardware poller.

Statistics start at `capture_started_at`; they do not reconstruct previous use or
claim lifetime totals. Queue expiry/overflow or unsupported capture is reported
as coverage gaps. Execution completion, runtime END and answer quality are
separate facts. Curator/demo/qualification traffic does not become ordinary
public usage. Existing legacy receipts are not added to new telemetry as unique
runs without an authoritative correlation.

Explicit OFF survives restore reconciliation. A copied/restored home may be
fenced from uploading until the owner reviews **Reset telemetry identity**.
Reset retires prior upload authority where available, preserves local product
history/counters and leaves sharing OFF until a separate choice to enable it.
It is not a way to reclaim another account's attributed history.

### CLI and SDK

Commands connect to the running home's owner-controlled launcher; they do not
print bootstrap codes or authentication credentials:

```sh
splime-personal usage status
splime-personal usage off
splime-personal usage preview --home "/absolute/path/My Personal"
splime-personal usage export --home "/absolute/path/My Personal" > local-statistics.json
splime-personal usage on --home "/absolute/path/My Personal"
splime-personal usage send --home "/absolute/path/My Personal"
```

`send` requests bounded delivery; its return does not prove collector ACK. Read
status afterwards. It cannot enable sharing or bypass missing configuration.
The installed SDK facade requires an absolute home:

```python
from pathlib import Path
from spl.usage_client import PersonalUsageClient

usage = PersonalUsageClient(Path.home() / "splime-personal")
status = usage.status()
usage.sharing(False, expected_revision=status["revision"])
pending = usage.preview()  # Safe serializer output, not a fabricated sample.
local_statistics = usage.export()
```

To point at an explicitly operated local collector:

```python
usage.configure("http://127.0.0.1:9890")
# Enabling is a separate, revision-checked owner action when desired.
status = usage.status()
usage.sharing(True, expected_revision=status["revision"])
usage.send()
```

Network origins require HTTPS except loopback HTTP. Personal, private Server and
central Hub/collector origins are independent. Configuring an origin does not
confer signing trust, account authority or execution permission.

### Account association and collected-data management

Local launch does not require an account. To associate future activity, start an
ownership challenge in Privacy & usage. It returns the telemetry installation ID
and one-time nonce. In an authenticated canonical Console, open **Overview →
Personal analytics → Associate or manage a Personal installation**. Request the
narrow `telemetry:claim` capability for those exact values and paste it back into
Personal. The configured canonical authority supplies issuer/subject from the
actual Server session. A client-provided account ID, self-hosted Server token or
upload credential cannot grant account/global analytics authority. No capability
belongs in a URL, browser history, support bundle or telemetry event.

Earlier anonymous activity needs the separate, initially unchecked interval
consent and a `telemetry:history` capability. The UI converts labelled local times
to unambiguous ISO timestamps. Login/claim does not automatically attribute past
activity. Account A's periods never transfer to B; unlink stops future association
and does not delete or transfer previously accepted data.

Anonymous installation management uses the separate saved management credential
for its unassociated periods. Associated periods require the corresponding
account export/delete capability. **Request collector export** downloads one
bounded raw-event page. When `next_cursor` is present the UI labels it Partial and
requires **Download next export page**. Pages are numbered; aggregates/association
metadata may repeat and must not be summed. No next cursor means the current
retained authorized export has no further raw page, not lifetime coverage.
Programmatically, explicitly request each next page with:

```python
page = usage.manage("export")  # Anonymous installation scope.
if page.get("next_cursor") is not None:
    next_page = usage.manage("export", cursor=page["next_cursor"])
```

For an account scope, pass its short-lived narrow capability on every page:
`usage.manage("export", capability=capability, cursor=cursor)`. Ownership is checked
by the collector. Deletion retains its documented minimal erasure/replay proof;
local Tasks and models are not removed. See the collector policy below.

## Hub: review exact releases before execution

Open **Hub** (`#hub`). The independent Hub origin is explicit. A connected catalog
combines Agent/Workflow recipes with real legacy Function/Adapter entries. Old
Hubs without recipe capability can still return legacy entries; recipe support
is discovered from the actual source, not guessed from a Server version. Legacy
cards open their canonical public page and retain the existing installation
path; they are never sent to recipe preview. Local curator fixtures are marked
separately and are not substituted for an empty/offline connected catalog.

Search/filter state remains in the route. Runtime support, estimated memory fit
and observed performance have independent labels. Unknown fit is not a hard
incompatibility or a measurement. Preview reads the full signed exact envelope;
it does not execute code, download weights, grant permissions or enable schedules.
The manifest-file import is the fallback for opening a public recipe in Personal.
Signing trust comes from configured exact-origin keys, never from an embedded key.

The saved plan ID survives reload. Map exact installed model and approved Function
versions, review versions/models/licenses/dependencies/permission IDs, then create
local drafts. Review exact Agent definition digests and every requested permission
before approval. Prepare missing exact components through the existing Models or
Function review path. Qualification is an explicit real runtime check of the pinned
configuration, and is distinct from downloaded weights or signature validation.
A changed model/quantization/source creates an explicitly reviewed Customized
configuration; no hidden fallback is selected.

Run user inputs only after the backend exposes the plan's `run` action. Tasks
retains actual work, trace, exact model configuration and END status. A new release
is compared and installed alongside; local edits and already running
versions/schedules keep their pins. Agents and Studio show **From Hub**, immutable
release/manifest/variant and Customized provenance without resetting open drafts.

### Supported owner API path

All local routes below are under `/personal/v1`, inherit local session protections
and return the existing Personal response envelope. The owner `PersonalClient`
handles launcher bootstrap, cookie, CSRF and generation headers. Example preview:

```python
import json
from pathlib import Path
from uuid import uuid4
from spl.personal.local_python.mcp import PersonalClient

client = PersonalClient(Path.home() / "splime-personal")
distribution = json.loads(Path("recipe.splime-recipe.json").read_text())
plan = client.call("/hub/preview", {
    "operation_id": str(uuid4()),
    "distribution": distribution,
    "variant_id": distribution["manifest"]["variants"][0]["id"],
    "bindings": {
        "models": {"main": "EXACT_INSTALLED_PROFILE_ID"},
        "functions": {"calculation": "EXACT_APPROVED_FUNCTION_VERSION_ID"},
    },
    "allow_derived": False,
})
print(plan["id"], plan["state"], plan["missing"])
```

Replace reference keys and IDs with those declared by the selected manifest and
actual installed versions; the placeholders are not a runnable model selection.
Continue through the saved plan only after review:

| Route | Purpose |
|---|---|
| `GET /hub?origin=…&query=…` | Actual-source discovery/search, local choices and installations |
| `GET /hub/release?origin=…&release_id=…` | Bounded full signed release retrieval |
| `POST /hub/preview` | Durable review plan; no execution |
| `GET /hub/plans/{id}` | Recover authoritative state, frozen pins and allowed actions |
| `POST /hub/plans/{id}/install` | `{operation_id, plan_digest}`; local drafts |
| `POST /hub/plans/{id}/approve` | `{operation_id, plan_digest, definition_digests, reviewed_permission_ids}` |
| `POST /hub/plans/{id}/qualify` | `{operation_id}`; explicit exact runtime check |
| `POST /hub/plans/{id}/run` | `{operation_id, inputs}`; ordinary native admission/execution |
| `GET /hub/plans/{id}/runs/{run_id}` | Native run, pinned origin and declared-output validation |
| `POST /hub/plans/{id}/diff` | `{distribution}`; exact changes and preserved local edits |

Preserve a mutation's operation ID after an unknown response and read saved state
before retrying; do not allocate a new ID merely because transport failed.
Qualification/run is not automatically repeated. For a separately approved exact
Agent version, `AgentClient(home).run(exact_agent_version_id, prompt)` remains the
native SDK path; see [Agents guide](../../AGENTS_GUIDE.md). MCP uses the generated
Integrations configuration and the same owner launcher bootstrap; telemetry
consent does not change its tool approvals. See [portable recipe contracts](RECIPES.md)
for signing schemas, permissions, handoff, derivation and compatibility details.

## Operate local Server and collector separately

Use already installed candidate packages or the prepared development environment;
these commands do not install dependencies. Run the ordinary test Server with its
own isolated home:

```sh
spl-server serve --home "/absolute/path/test-server" --host 127.0.0.1 --port 9876
```

The collector requires a real PostgreSQL database and the installed
`spl-server[telemetry]` extra. With an operator-provisioned independent test DSN:

```sh
export SPL_TELEMETRY_DSN='postgresql://ROLE@127.0.0.1/isolated_telemetry'
spl-telemetry migrate
spl-telemetry serve --host 127.0.0.1 --port 9890
```

Use the deployment secret facility for actual credentials; do not paste them into
tracked files or evidence. The DSN above is a placeholder, not a database created
by these commands. Personal never provisions PostgreSQL. Discovery is
`GET http://127.0.0.1:9890/telemetry/v1`; no Server login is needed to discover
capabilities. Upload, management and account/admin read authorities remain
separate. Canonical signing configuration, CORS, backup/restore, migrations,
maintenance and retention are documented in
[the Server collector guide](../../../spl-server/docs/telemetry-v1.md).

Console **Personal analytics** reads only the independently configured collector
with an explicitly obtained account/admin capability. The ordinary Server
analytics view is retained. Missing collector/capability, no data, uncollected
facts and delayed observations are shown separately; UTC-only daily bins are
explicit. Retained raw data is 90 days and attributable aggregates at most
24 months. Public comparable cohorts require at least 30 valid executions and
10 installations; successful END is not published answer-quality evidence.

This documentation is not PostgreSQL acceptance evidence. A runnable migration,
fixture or local non-DB test does not establish live ingest/claim/retention PASS;
the round report must identify any real PostgreSQL path not exercised.
