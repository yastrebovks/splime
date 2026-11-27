import { escapeHtml as esc } from "../ui/format.js";
import { targetKey } from "../domain/fleetConsole112.js";
import { renderOffline114 } from "./fleetOffline114.js";
import { renderTerminal115 } from "./terminalRecovery115.js";

const button = (action, label, disabled = false, extra = "") => `<button type="button" class="button secondary" id="fleet112-${action}" data-action="fleet112-${action}"${disabled ? " disabled" : ""}${extra}>${esc(label)}</button>`;
const metric = (name, value) => `<div><dt>${esc(name)}</dt><dd>${esc(value ?? "Unknown")}</dd></div>`;
const usage = value => value === null || value === undefined ? "Unknown — hold/reconciliation retained" : `${value.actions} actions · ${value.tokens} tokens · ${value.canonical_ms} canonical ms`;
const targetIdentity = target => [target.machine_id, target.installation_id, target.connection_id, target.connection_epoch].join(" / ");
const phase = value => ({ prepared: "Prepared — not delivered", server_accepted: "Server accepted", target_accepted: "Target accepted — start not confirmed", running: "Running", result_committed: "Result committed", failed: "Failed", cancelled: "Cancelled" }[value] || value);

/** End alignment keeps an owned result heading below the sticky topbar. */
export function focusOperationResult119(target) {
  target?.focus?.({ preventScroll:true });
  target?.scrollIntoView?.({ block:"end", inline:"nearest", behavior:"instant" });
}

/** A separate, stable text-only live region survives whole-screen redraws. */
export function createOperationFeedback119({ document = globalThis.document, id, language = "en" } = {}) {
  let scope = "", previous = "", region = null;
  const ru = language === "ru";
  function ensureRegion() {
    if (region?.isConnected) return region;
    region = document?.getElementById?.(id);
    if (!region && document?.createElement && document?.body?.appendChild) {
      region = document.createElement("div"); region.id = id;
      region.setAttribute("role", "status"); region.setAttribute("aria-live", "polite"); region.setAttribute("aria-atomic", "true");
      region.setAttribute("lang", ru ? "ru" : "en");
      region.style.cssText = "position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap;border:0";
      document.body.appendChild(region);
    }
    return region;
  }
  function reset() { scope = ""; previous = ""; if (region) region.textContent = ""; }
  function publish(context, intent, { error = false, uncertain = false, resultRead = false } = {}) {
    if (context !== scope) { reset(); scope = context; }
    const d = intent?.delivery;
    const facts = [intent?.cancelled_before_delivery ? "cancelled_before_delivery" : d?.phase || (intent ? "prepared" : ""), d?.cancel || "none", d?.resource_end || "unobserved", d ? d.usage !== null : null, Boolean(d?.result), resultRead, Boolean(error), uncertain];
    const signature = JSON.stringify(facts);
    if (signature === previous || (!intent && !error)) return false;
    const p = facts[0];
    const phases = ru ? { prepared:"Prepared, not delivered", server_accepted:"Accepted by server", target_accepted:"Accepted by target; start unconfirmed", running:"Running", result_committed:"Result saved on server", cancelled:"Cancellation confirmed", cancelled_before_delivery:"Cancelled before delivery", failed:"Failed", unknown:"Outcome unknown" } : { prepared:"Prepared, not delivered", server_accepted:"Server accepted", target_accepted:"Target accepted; start not confirmed", running:"Running", result_committed:"Result committed", cancelled:"Cancelled", cancelled_before_delivery:"Cancelled before delivery", failed:"Failed", unknown:"Outcome unknown" };
    const parts = intent ? [phases[p] || (ru ? "Status needs checking" : "State requires review")] : [];
    if (d) {
      parts.push((ru ? { none:"Cancellation not requested", requested:"Cancellation requested; stopping unconfirmed", delivered:"Cancellation delivered; stopping checked separately", effective:"Cancellation confirmed" } : { none:"Cancellation not requested", requested:"Cancellation requested; stop not confirmed", delivered:"Cancellation delivered; stop checked separately", effective:"Cancellation confirmed" })[d.cancel] || (ru ? "Cancellation status unknown" : "Cancellation unknown"));
      parts.push((ru ? { unobserved:"END not observed", unknown:"END unknown; holds remain", confirmed:"Completion proof saved" } : { unobserved:"Resource END unobserved", unknown:"Resource END unknown; holds retained", confirmed:"Recorded resource END confirmed" })[d.resource_end] || (ru ? "END unconfirmed" : "Resource END unconfirmed"));
      parts.push(d.usage === null ? (ru ? "Usage unknown; accounting stays conservative" : "Usage unknown; accounting remains conservative") : (ru ? "Usage recorded" : "Usage recorded"));
      if (resultRead) parts.push(ru ? "Saved result read; UTF-8 and digest verified" : "Saved result read; UTF-8 and digest verified");
      else if (d.result) parts.push(ru ? "Saved result available to read" : "Saved result available for a separate read");
    }
    if (error) parts.push(ru ? "Response unconfirmed. Read the error message" : "Response not confirmed. Read the error message");
    if (uncertain) parts.push(ru ? "Read the original operation first. A new execution is blocked" : "Read the original operation first; no new execution is authorized");
    ensureRegion();
    if (!region) return false;
    previous = signature; region.textContent = parts.join(". ") + "."; return true;
  }
  ensureRegion();
  return { publish, reset };
}

/** Escaped text only; rendering and opening this panel never grants execution. */
export function renderFleetDelivery112(view) {
  const c = view.catalog, row = view.selectedTarget, intent = view.intent, busy = Boolean(view.busy);
  const operationTarget = intent?.submission.request.target;
  const wrongWorker = Boolean(operationTarget && operationTarget.machine_id !== view.machineId);
  const locked = Boolean(view.key) || busy;
  const prepared = intent && !intent.delivery && !intent.cancelled_before_delivery;
  const canDeliver = prepared && !busy && !view.mustRead && intent.send_count < 3 && !wrongWorker;
  const canCancel = intent && !intent.cancelled_before_delivery && !busy && !wrongWorker;
  return `<section class="panel surface-stack fleet112-panel" data-fleet112-machine="${esc(view.machineId)}" data-fleet112-key="${esc(view.key)}" aria-labelledby="fleet112-title">
    <div class="panel-head"><div><span class="panel-label">Addressed operation</span><h2 id="fleet112-title" tabindex="-1">Run a trusted script on this device</h2><p>The Server routes one immutable operation. This browser is a client, not a target installation.</p></div>${button("refresh", view.catalogStatus === "loading" ? "Refreshing…" : "Refresh device facts", view.catalogStatus === "loading" || busy)}</div>
    <p class="muted fleet112-identity">Server: ${esc(view.authority)} · Account: ${esc(c?.account_id || "Not observed")}</p>
    ${view.error ? `<div id="fleet112-error" tabindex="-1" class="callout warning" role="alert"><strong>${esc(view.error.message)}</strong><p><code>${esc(view.error.code)}</code></p><p>Your original key and selected Draft remain unchanged. Read the original operation before deciding what to do next.</p></div>` : ""}
    ${view.blocker ? `<p id="fleet112-blocker" class="callout warning" role="status">${esc(view.blocker)}</p>` : ""}
    ${renderFacts(row, c)}
    <form id="${esc(view.openFormId)}" data-fleet112-form="open" class="fleet112-open-form">
      <label for="fleet112-open-key">Open an existing operation key</label><div class="button-row"><input id="fleet112-open-key" name="operation_key" data-fleet112-open-key value="${esc(view.keyInput)}" maxlength="128" autocomplete="off" spellcheck="false" aria-describedby="fleet112-open-help"${busy ? " disabled" : ""}><button class="button secondary" type="submit"${busy ? " disabled" : ""}>Read original operation</button></div><small id="fleet112-open-help">Opening a key is read-only. You can use the same key from Personal Console; no new Task or delivery is created.</small>
    </form>
    ${!intent ? renderDraft(view, locked) : renderIntent(view)}
    ${view.key ? `<div class="fleet112-key"><span>Original operation key</span><code>${esc(view.key)}</code><small>Keep this key for readback after a lost response. It contains no input or credential.</small></div>` : ""}
    ${view.key && !intent ? `<div class="button-row">${button("read", "Read original key", busy)}${view.frozen ? button("prepare", "Review the same saved selection again", busy, ' aria-describedby="fleet112-open-help"') : ""}${button("new", "New blank Draft", busy)}</div>` : ""}
    ${wrongWorker ? `<p class="callout warning">This operation belongs to ${esc(operationTarget.machine_id)}. <a href="#worker:${encodeURIComponent(operationTarget.machine_id)}?operation=${encodeURIComponent(intent.key)}">Open that Worker to manage this operation</a>.</p>` : ""}
    ${intent ? `<div class="button-row fleet112-operation-actions">${button("deliver", "Deliver this saved plan", !canDeliver, ' aria-describedby="fleet112-deliver-help"')}${button("read", "Refresh original operation", busy)}${button("cancel", intent.delivery ? "Request cancellation of this operation" : "Cancel before delivery", !canCancel)}${button("result", "Read saved result", busy || !intent.delivery?.result)}${button("new", "New blank Draft", busy)}</div><p id="fleet112-deliver-help" class="muted">${esc(intent.cancelled_before_delivery ? "Cancelled before delivery; no Run was created." : intent.delivery ? "Already delivered. Readback and cancellation address the original attempt." : view.mustRead ? "The last response is uncertain. Read the original key before another explicit delivery." : intent.send_count >= 3 ? "The bounded delivery allowance is exhausted. Keep the original key for reconciliation." : "Review the exact plan below. Delivery is a separate explicit action; prepare/upload alone does not create a Run or start code.")}</p>` : ""}
    ${view.result ? `<section class="surface-stack" aria-labelledby="fleet112-result-title"><h3 id="fleet112-result-title" tabindex="-1">Saved result — verified bytes</h3><p>Availability: ${esc(view.result.availability)} · ${esc(view.result.ref.bytes)} bytes · SHA256 <code>${esc(view.result.ref.sha256)}</code></p><pre class="fleet112-result" tabindex="0">${esc(view.result.text)}</pre></section>` : ""}
    ${renderTerminal115(view.terminal)}
    ${renderOperations(view)}
    ${view.offline?renderOffline114(view.offline):''}
    <small>Device observations are declared snapshots with Server receive time. They are not GO, physical attestation or Linux hardware qualification. Current Server and local admission guards still apply.</small>
  </section>`;
}

function renderFacts(row, c) {
  if (!row) return `<p class="muted">No owned device observation is loaded. Existing operations can still be read by their original key.</p>`;
  const o = row.observation;
  return `<details class="fleet112-facts"><summary>Target identity, policy and observed facts</summary><dl class="fleet112-grid">
    ${metric("Device", row.name)}${metric("Exact target", targetIdentity(row.target))}${metric("Connection", row.connection_status)}${metric("Last seen", row.last_seen_at)}${metric("Lease expires", row.lease_expires_at)}
    ${metric("Observation received", o?.received_at)}${metric("Profile digest", o?.profile_digest)}${metric("Code SHA256", o?.code_sha256)}${metric("Environment", o ? `${o.environment.os} / ${o.environment.arch} / ${o.environment.runtime}` : null)}${metric("Interpreter SHA256", o?.environment.python_sha256)}
    ${metric("Profile permission (declared)", o?.permission_state || "unknown")}${metric("Remote control", o ? (o.remote_enabled ? "ON" : "OFF") : null)}${metric("Drained", o?.drained)}${metric("Host enabled", o?.host_enabled)}${metric("Queue paused", o?.queue_paused)}${metric("Enforcement grade", o?.enforcement_grade)}${metric("Resource sample time", o?.resource_sampled_at)}${metric("Resource state", o?.resource_state)}${metric("Account policy revision", c?.policy?.revision)}${metric("Policy expires", c?.policy?.expires_at)}
  </dl></details>`;
}
function renderDraft(view, locked) {
  const d = view.draft, rows = view.catalog?.workloads || [];
  const targets = (view.catalog?.targets || []).filter(row => row.target.machine_id === view.machineId);
  const missingTarget = d.target_key && !targets.some(row => targetKey(row.target) === d.target_key);
  const bindingLabel = row => `${row.name} · installation ${row.target.installation_id} · connection ${row.target.connection_id} · epoch ${row.target.connection_epoch} · ${row.connection_status}${row.blocked_reason ? ` · ${row.blocked_reason}` : ""}`;
  const numeric = (name, label, min, max) => `<label for="${view.formId}-${name}">${label}<input id="${view.formId}-${name}" data-fleet112-field name="${name}" type="number" inputmode="numeric" min="${min}" max="${max}" value="${esc(d[name])}" required></label>`;
  return `<form id="${esc(view.formId)}" data-fleet112-form="prepare" class="surface-stack"><fieldset${locked ? " disabled" : ""}><legend>1. Select the exact allowed workload and input</legend>
    <label for="${view.formId}-target">Exact device binding<select id="${view.formId}-target" data-fleet112-field name="target_key" required aria-describedby="fleet112-target-help"><option value="">Choose an installation, connection and epoch</option>${missingTarget ? `<option value="${esc(d.target_key)}" selected>Previously selected binding — absent from current view</option>` : ""}${targets.map(row => { const key = targetKey(row.target); return `<option value="${esc(key)}"${key === d.target_key ? " selected" : ""}>${esc(bindingLabel(row))}</option>`; }).join("")}</select></label><small id="fleet112-target-help">The exact binding stays selected across refreshes. Multiple bindings require an explicit choice; an absent binding is never replaced automatically.</small>
    <label for="${view.formId}-workload">Workload version<select id="${view.formId}-workload" data-fleet112-field name="object_version_id" required><option value="">Select an exact version</option>${rows.map(row => `<option value="${esc(row.id)}"${row.id === d.object_version_id ? " selected" : ""}>${esc(row.name)} · ${esc(row.version)} · ${esc(row.id)}</option>`).join("")}</select></label>
    <label for="${view.formId}-text">Selected text<textarea id="${view.formId}-text" data-fleet112-field name="text" rows="5" aria-describedby="fleet112-text-help${view.error ? " fleet112-error" : ""}">${esc(d.text)}</textarea></label><small id="fleet112-text-help">Up to 4096 UTF8 bytes. Only this text, the selected code and an optional explicit copy as one input are sent to the Server; no local paths, home, history or credentials.</small>
    <label class="fleet112-checkbox"><input data-fleet112-field type="checkbox" name="include_input"${d.include_input ? " checked" : ""}>Include these same UTF8 bytes as one selected input artifact</label>
    <div class="fleet112-grid">${numeric("canonical_ms", "Canonical time ceiling (ms)", 15000, 300000)}${numeric("deadline_seconds", "Deadline from prepare (seconds)", 30, 3600)}${numeric("retention_seconds", "Result retention (seconds)", 60, 86400)}${numeric("max_output_bytes", "Maximum output (bytes)", 1, 16384)}</div>
    <p class="muted">Profile: trusted owner text · model: none · tasks 1/actions 1/tokens 0. The Server receives the selected inputs and checks the execution constraints.</p>
    </fieldset><button type="submit" class="button primary" id="fleet112-prepare"${locked || view.blocker ? " disabled" : ""}${view.blocker ? ' aria-describedby="fleet112-blocker"' : ""}>2. Review execution request — no execution</button></form>`;
}
function renderIntent(view) {
  const i = view.intent, s = i.submission.spec, r = i.submission.request, delivery = i.delivery;
  const textBytes = new TextEncoder().encode(s.text).length, inputBytes = s.inputs.reduce((total, x) => total + x.bytes, 0);
  return `<section class="surface-stack" aria-labelledby="fleet112-plan-title"><h3 id="fleet112-plan-title" tabindex="-1">Immutable saved plan</h3><dl class="fleet112-grid">${metric("Status", i.cancelled_before_delivery ? "Cancelled before delivery" : phase(delivery?.phase || "prepared"))}${metric("Exact target", targetIdentity(r.target))}${metric("Account / recorded origin", `${i.account_id} / ${i.origin_id}`)}${metric("Workload version ID", r.workload.object_version_id)}${metric("Code SHA256", s.code.sha256)}${metric("Profile", s.profile)}${metric("Model", r.workload.model_sha256 === null ? "None" : "Unsupported")}${metric("Environment", `${s.environment.os} / ${s.environment.arch} / ${s.environment.runtime}`)}${metric("Request digest", i.digest)}${metric("Selected payload bytes", `${s.code.bytes} code + ${textBytes} text + ${inputBytes} explicit inputs (protocol overhead excluded)`)}${metric("Deadline", s.deadline)}${metric("Retention", `${s.output.retention_seconds} seconds`)}${metric("Output cap", `${s.output.max_bytes} bytes`)}${metric("Ceilings", usage(r.authorization.ceilings))}${metric("Delivery reservations", `${i.send_count} of 3 maximum`)}${metric("Server Run / attempt", delivery ? `${delivery.run_id} / ${delivery.attempt_id}` : "Not created")}${metric("Target Task / Run", delivery ? `${delivery.target_task_id || "Not observed"} / ${delivery.target_run_id || "Not observed"}` : "Not created")}${metric("Cancellation", delivery?.cancel || "Not requested")}${metric("Resource END", delivery?.resource_end || "Unobserved")}${metric("Usage", usage(delivery?.usage))}</dl>
    <details><summary>Exact selected text and input pins</summary><pre class="fleet112-result" tabindex="0">${esc(s.text)}</pre>${s.inputs.map(x => `<p>${esc(x.bytes)} bytes · SHA256 <code>${esc(x.sha256)}</code> · retention ${esc(x.expires_at || "reported by Server")}</p>`).join("")}</details>
    <p class="muted">Result commit, cancellation and resource END are separate facts. Unknown usage remains unknown; browser closure does not stop or clean up the executor.</p>
    ${i.intent_history?.length ? `<details><summary>Preparation and delivery journal</summary><ol class="fleet112-history">${i.intent_history.map(h => `<li>${esc(h.seq)} · ${esc(h.phase)}${h.code ? ` · ${esc(h.code)}` : ""}</li>`).join("")}</ol></details>` : ""}
    ${i.history.length ? `<ol class="fleet112-history" aria-label="Original operation history">${i.history.map(h => `<li>Revision ${esc(h.revision)} · ${esc(phase(h.phase))} · cancel ${esc(h.cancel)} · END ${esc(h.resource_end)} · ${esc(usage(h.usage))}</li>`).join("")}</ol>` : ""}</section>`;
}
function renderOperations(view) {
  const operations = (view.catalog?.operations || []).filter(row => row.target.machine_id === view.machineId);
  return `<details><summary>Operations on this device (${operations.length}${view.catalog?.more?.operations ? "+" : ""})</summary>${operations.length ? `<ul class="fleet112-history">${operations.map(row => `<li><a href="#worker:${encodeURIComponent(row.target.machine_id)}?operation=${encodeURIComponent(row.key)}">${esc(row.key)}</a> · ${esc(phase(row.phase))} · cancel ${esc(row.cancel)} · END ${esc(row.resource_end)} · ${esc(usage(row.usage))}</li>`).join("")}</ul>` : `<p>No operation is listed in this finite Server view. Open an existing key for an exact read.</p>`}</details>`;
}
