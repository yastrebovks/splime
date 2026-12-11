# SPLime 0.7.1

Preparation note: this signed source was superseded before package publication.
Use [0.7.2](release-notes-0.7.2.md).

This coordinated Personal, Server, Console and daemon-image release supersedes
the SDK-only 0.7.0 publication. The published 0.7.0 files and signed source tag
remain immutable. Install the current package with `pip install splime==0.7.1`
and start Personal with `splime-personal`.

The release includes the local workflows, custom model profiles, saved Agents,
approved Python Functions, scheduling, SDK/MCP connections, customizable Home,
Public Hub recipes and content-free usage controls described in
[the 0.7 feature notes](release-notes-0.7.0.md).

The Function run-plan endpoint now returns its intended structured error when
the Function has no model access, rather than raising an undefined-name error.
The existing static-check rules remain enabled; Python formatting and explicit
pytest fixture registration have been improved. The historical Console post-release
fixture explicitly retains its historical base identity when the current release
version changes.

Fresh homes default to `~/splime-personal`, open directly in the browser and use
the official technical-statistics collector. Sharing can be disabled. Existing
homes retain their location, collector configuration and privacy choice. Prompts,
source code, input files and model responses are excluded from technical usage
events. Collection requires a genuinely configured production PostgreSQL service.

Python 3.13+ is required. macOS and Linux are supported; Windows remains unsupported.
The Server schema remains 54 and legacy API/Server capability negotiation is
preserved. Exact pinned historical SDK requirements are never silently rewritten.
Use the published release manifest and official updater for coordinated deployment;
validation results and artifact identities are recorded separately from these
source declarations.

Functional release acceptance and the unchanged strict static-analysis workflow
are reported separately. Accumulated Ruff and strict-mypy findings remain open;
this release does not claim that the strict static-analysis gate passes. See
[validation scope](functional-release-validation.md).
