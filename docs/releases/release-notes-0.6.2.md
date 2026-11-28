# SPLime 0.6.2

A disconnected local model API client now cancels generation before response cleanup. A cancellation arriving after the final chunk remains Cancelled only after proven native END; an unproven END remains Unknown. The generated Python example uses the official OpenAI DefaultHttpxClient with trust_env=False so a system proxy cannot keep a loopback stream alive.

The closed MCP component manifest matches the tested modules. SDK test dependencies include the official client used by the integration scenario.

Server and Console keep the coordinated release identity and exact SDK dependency. Server behavior, API contracts, and database schema 54 are unchanged from 0.6.1. Server distributions remain private.

## Validation

The runtime changes passed one complete macOS/default-locale L2: 49 golden scenarios, SDK 4700 passed / 33 existing skips, server 1194 passed, Console 1087 passed. Release metadata and artifact checks are recorded separately for 0.6.2.

## Known limitations

- Physical Linux NVIDIA/AMD execution is not qualified; the owner's hardware report is pending. Windows is unsupported.
- OpenClaw end-to-end is NOT_RUN; XERJ remains rc.100.
- The historical GP22 blank answer has an unknown cause and was not reproduced in the recorded 30/30 rerun.
- Strict host enforcement is unavailable for trusted local Python and local inference.
- Do not install the standalone legacy spl-daemon distribution together with splime; use the daemon bundled with splime.
