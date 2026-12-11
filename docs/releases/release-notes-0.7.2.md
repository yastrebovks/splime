# SPLime 0.7.2

This coordinated Personal, Server, Console and daemon-image release supersedes
the SDK-only 0.7.0 publication. Published package bytes and signed source tags
remain immutable. Install with `pip install splime==0.7.2` and start Personal
with `splime-personal`.

The release includes the local workflows, custom model profiles, saved Agents,
approved Python Functions, scheduling, SDK/MCP connections, customizable Home,
Public Hub recipes and content-free usage controls described in
[the 0.7 feature notes](release-notes-0.7.0.md).

The Function run-plan endpoint returns its intended structured error when the
Function has no model access. Console source previews receive a coherent current
release declaration, while exact commit and build-time evidence remains confined
to built artifacts. Release verification continues to reject mixed or corrupted
application files. The historical Console post-release fixture explicitly retains
its historical base identity as current versions change.

Fresh homes default to `~/splime-personal`, open directly in the browser and use
the official technical-statistics collector. Sharing can be disabled. Existing
homes retain their location, collector configuration and privacy choice. Prompts,
source code, input files and model responses are excluded from technical usage
events. Collection requires a configured production PostgreSQL service.

Python 3.13+ is required. macOS and Linux are supported; Windows remains unsupported.
The Server schema remains 54 and legacy API/Server capability negotiation is
preserved. Exact pinned historical SDK requirements are never silently rewritten.
Use the published release manifest and official updater for coordinated deployment.

Functional acceptance and strict static analysis are reported separately. Ruff and
strict-mypy findings remain open; this release does not claim a green static-analysis
gate. See [validation scope](functional-release-validation.md).
