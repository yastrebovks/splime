# SPLime 0.7.6 candidate for local evaluation

Use a separate Personal home. Back up the stopped installation before an upgrade. This build migrates Personal from schema 30 to 35. It migrates Server from schema 54 to 56. Shut down **all** Server writers before the change, then restart them on the same version. Check the installed versions and the schema reported by each service. A mixed deployment is unsupported.

## Local features

All three switches default to off. Set them on the Personal process before launch. Remove a switch and restart the stopped controller to disable the corresponding feature. Allow running local work to finish or cancel it and wait for its final status before restarting.

* `SPL_FUNCTION_INFO=1` adds descriptions for one exact Function version. Open the version in Library, inspect the proposed text, check input names and result fields, then save a draft or approve it. A draft leaves the previous approved text in search. Withdraw the description to remove it from search. Approving documentation never approves code. A new Function version needs its own review.
* `SPL_TASK_ENRICHMENT=1` also requires Function descriptions. Task can suggest compatible Functions using approved local terms. Recheck the choice when the description or the code approval changes. Examples stay out of the index. The regular operation search still decides eligibility and records the proof. `SPL_TASK_SEMANTIC=compare` is a separate developer experiment requiring consent to local semantic search. It does not select operations or enable generation.
* `SPL_MANUAL_SKILLS=1` adds **Text skills** to Library and Agent details. Import one local directory containing a regular UTF-8 `SKILL.md` up to 64 KiB. The directory name must match `name` in the flat YAML header. Read the entire snapshot, including differences from the previous version, and review any prerequisites. Unsupported requirements prevent approval. Attach the reviewed version to an approved local Agent. Select one reference for one interactive run. The reference uses context and can influence tool choices. Only existing native Function permissions apply. Review their approval settings before use. Pause a binding or revoke a version to prevent further use. Previous outputs may already contain information from the reference.

A minimal file in a folder named `report-check` follows.

```markdown
---
name: report-check
description: Verify totals in a short report
---
Check the subtotal before reporting a total. Ask for missing quantities.
```

Automatic selection, resource loading from a Skill, delegated use, MCP, background use and inclusion in remote requests are unavailable.

## Fleet evaluation boundary

Standard startup has no configured Fleet model channel. There is no deployment switch for users. The integration tests supply two separate Personal instances and a Server with both a verified user session and an enrolled device credential per participant. They use disposable data, a private transient directory, a shared ephemeral encryption key, a separate commitment key and an explicit allowance for the target account. Guest access requires a separate Server opt-in. Do not use working accounts or a public endpoint for these tests.

In this controlled configuration, open Settings → Devices → Fleet model access on the receiving installation B. Check the Server, account and machine. Allow one already loaded local model for 15 minutes, with at most 256 input tokens, 96 output tokens and 60 seconds of active time. An explicit new window replaces the old grants. The Server enforces the cumulative account ceiling. For a guest, check the exact recipient account ID, model, expiry and quota owner before inviting. The recipient accepts on A for that installation. Anyone operating B can potentially observe the text it processes.

On A choose a Fleet model in a new Chat. Review the Server, owner, device, model and exact message before sending. The Server and B process this one message. The target account supplies the quota. B must explicitly wait for a request. A checks the original request to retrieve its response. The current profile delivers text after generation. It has no live token stream, automatic retry, continuation, alternate provider, tool calls, files, Skill transmission or Agent, Task and Studio integration.

## Stop and recover

On A choose **Stop** on the original request. On B use **Pause** to close admission, **Stop and revoke** to withdraw availability or **Revoke access** for one guest. Stopping after permission to start is asynchronous. A missing acknowledgement or expired lease can leave the full reservation in place. Keep the Server and both controllers available for status, cancellation and settlement. Check the receipt on B and the original request on A. Confirm the same attempt has an END receipt with measured usage or confirmed no-start. Only then close the receiving process. Recovery must never rerun the prompt. If evidence is missing, keep admission off and preserve the original journals and ledger. Expired response fragments may be unrecoverable.

For a Personal MOVE, use the supported offline backup and rebind flow. Review cards and references again before reactivating them. Retained Fleet drafts need fresh consent in a new turn. The old software refuses a newer schema. Keep both the pre-upgrade backup and current data. Generic Server snapshot rollback is refused when Fleet state is present. Do not replace current credentials, revocations or usage history with an older copy. Reconciliation and re-enrollment need separate operator qualification. No physical two-device or production deployment claim is made here.
