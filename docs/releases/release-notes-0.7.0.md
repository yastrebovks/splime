# SPLime 0.7.0

Personal is a local workspace for chat, saved Agents, approved Python Functions
and reusable Studio workflows. Start it with `splime-personal`; a fresh home
defaults to `~/splime-personal` and opens directly in the browser. Explicit homes,
existing shortcuts and saved history retain their locations.

## Local workflows and models

- Save and customize Studio presets with typed inputs, exact Function/Agent
  versions, step bindings and durable results. Customize Home shortcuts without
  deleting the underlying tools or workflows.
- Use supported text, vision, speech, OCR, image and data task adapters through
  Studio, the SDK and scoped application connections. Actual availability depends
  on compatible model assets, runtimes and hardware; a file extension alone does
  not establish model compatibility.
- Import compatible custom models and pin exact profiles/revisions. Select runtime
  placement explicitly; an unavailable selected model stops instead of silently
  falling back. Inspect measured qualification, resources and confirmed END.
- Run approved Agents and Functions on real calendar schedules. Keep total Agent
  token budgets, model context and per-response limits separate, with visible
  usage and cancellation that waits for execution END.
- Connect external applications through the Python SDK, MCP and a scoped local
  Model API. Creating or importing metadata does not execute tools or grant access.

## Public Hub reuse

Share signed, immutable Agent and Workflow recipes with exact model/runtime
requirements, permissions, licenses and Function dependencies. Importing required
Functions follows review → local draft → explicit adoption → separate version
approval → exact binding; Agent definitions and permissions have their own review.
Composite and nullable input schemas retain their exact values and constraints.

Portable source snapshots negotiate `spl.public_portable_function_source.v2`.
New SDK requirements use `spl.public_provided_framework.v1`: the installed
framework must satisfy every declared constraint and is never replaced by an
Object dependency. This adds runtime-lock v4 where required; existing v3 locks,
signed releases, Object/Adapter contracts and their independent negotiation remain
unchanged. Older clients stop on unsupported mandatory capabilities before running
new code. Legacy signed HN and rule-search examples retain their exact releases.
Functions and recipes that explicitly require `splime==0.6.3` still require that
installed version; moving them to 0.7.0 needs a separately reviewed new version.
The upgrade never rewrites their signed requirements or silently replaces the SDK.

## Usage controls and compatibility

Content-free technical usage events have a bounded durable outbox, privacy
controls, opt-out, local preview/export and scoped account association. Prompts,
source code, input files and model responses are excluded. Collector configuration
and deployment are separate release requirements. New homes use the official
`https://splime.io` collector by default and begin content-free delivery when
committed events exist, once production collection is ready. Existing homes keep
their saved collector, unconfigured state, credentials and opt-out; they are not
silently migrated. Local capture alone does not prove collector acknowledgement.

Python 3.13+ is required. macOS and Linux remain supported; Windows is unsupported
for this release. The coordinated private Server and Console use base 0.7.0;
Server SQLite schema 54 and `console-server/v1` are unchanged. Back up state and use
the official updater with exact artifact/manifest evidence before deployment.
Standalone legacy `spl-daemon` and development Jupyter packages are separate
distributions; use the daemon bundled with `splime`.

## Validation scope

The completed installed candidate 163 passed one macOS/default-locale L2:
SDK 5805 passed, 33 existing conditional skips and 35 Docker deselections;
Server 1293 passed; Console 1174 passed; 21 golden scenarios, 28 phases total.
An independent fresh Personal imported the existing signed recipe and completed
all four Workflow steps with exact bindings, pinned model identity, durable
reconnect and positive END. Console manual checks passed; Personal native-browser
manual acceptance was blocked by the available browser-control profile and is not
claimed as PASS. Release metadata/build checks are recorded separately.

This is not an L3 release gate. No new Linux/GPU, Windows, Docker, OpenClaw or
unavailable model/runtime qualification is claimed. Model output quality remains
the responsibility of the selected model and the user's task-specific validation.
