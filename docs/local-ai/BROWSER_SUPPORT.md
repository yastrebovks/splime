# Personal browser support

Personal supports the current and previous major versions of Chrome/Edge,
Firefox including current ESR, and Safari on macOS/iOS. Chromium on Linux is
also supported. The same browser policy applies to Console and the landing page.
Personal remains a local service on the owner's machine; browser support does
not imply that the Python daemon runs on iOS.

The Console workspace's `pnpm test` checks Console and canonical Personal JS/CSS
against the shared Browserslist targets. `pnpm test:browser` requires Chromium,
Firefox and WebKit and checks sign-in, setup, Models sorting/filtering/details,
chat Enter/focus/stream/Stop, settings, inline Agent approval and Integrations.
The SSE fixture runs on loopback; model downloads are not part of this UI gate.
The general release preflight and UI gate require every engine. WebKit checks
engine compatibility; physical iOS testing remains a separate device check.

See `spl-frontend/docs/browser-support.md` for exact commands, checked platform
prerequisites and the platform-specific offline browser cache next to QA wheels.
