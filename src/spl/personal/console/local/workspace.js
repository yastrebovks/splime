import {ui as interfaceText} from './ui-copy.js';
/** Main Personal flow. Existing APIs own permissions, budgets, versions and END. */
import { escapeText as e, operationKey } from './client.js';
import { defaultInputs, inputFields, parseArgument } from './inputs.js';
import { status13 } from './console13.js';
import {taskName} from './density.js';

export const attentionStates = ['awaiting_input', 'needs_review', 'failed', 'waiting_resources'];
export function taskTitle(task) {
  return taskName(task);
}
export function taskRows(tasks, { attention = false } = {}) {
  return tasks.slice(0, attention ? 3 : 5).map(t => `<article class="personal-task-row"><div><h3>${e(taskTitle(t))}</h3><p>${e(status13(t.state))}</p></div><a class="${attention?'button secondary':'personal-recent-open'}" href="#task/${e(t.id)}">${attention?'Open task':'Open'}</a></article>`).join('');
}

export class HomeWorkspace {
  constructor(client, hooks) { this.client = client; this.h = hooks; this.buffers = new Map(); this.reset(); }
  reset() { this.items = []; this.loading = false; this.error = ''; this.current = null; this.scope = null; }
  buffer() {
    const s = this.client.session;
    if (!s) return null;
    const scope = [s.installation_id, s.project_id, s.owner_id].join(':');
    if (!this.buffers.has(scope)) {
      if (this.buffers.size >= 8) throw { code: 'buffer_capacity' };
      let pending=null;
      try { const saved=JSON.parse((this.h.storage||globalThis.sessionStorage)?.getItem('splime.home.d2:'+scope)||'null');if(saved&&/^[0-9a-f-]{36}$/.test(saved.id)&&['solution','model'].includes(saved.kind))pending=saved; } catch {}
      this.buffers.set(scope, { solution: '', values: {}, raw: {}, errors: {}, text: '', expected: '', busy: false, pending, message: '' });
    }
    this.scope = scope;
    return this.buffers.get(scope);
  }
  rememberPending(b) {
    const storage=this.h.storage||globalThis.sessionStorage;
    if(!storage)throw {code:'local_intent_storage_unavailable'};
    const key='splime.home.d2:'+this.scope;
    if(b.pending){try{storage.setItem(key,JSON.stringify(b.pending));}catch{b.pending=null;throw {code:'local_intent_storage_unavailable'};}}else storage.removeItem(key);
  }
  async enter() {
    const owner = this.h.owner(); this.loading = true; this.error = ''; this.h.render();
    try {
      const items = await this.client.call('/solution-drafts');
      if (!this.h.owns(owner)) return;
      this.items = items; const b = this.buffer();
      const available = items.filter(v => !v.archived);
      if (!b.solution && available.length === 1) this.select(available[0].manifest.solution.id, false);
    } catch (error) { if (!this.h.auth(error, owner) && this.h.owns(owner)) this.error = 'Could not load solutions. Refresh to try again.'; }
    finally { if (this.h.owns(owner)) { this.loading = false; this.h.render(); } }
  }
  selected() { const b = this.buffer(); return this.items.find(v => v.manifest.solution.id === b?.solution); }
  select(id, render = true) {
    const b = this.buffer(); if (!b || b.busy || b.pending) return;
    b.solution = id; b.errors = {}; b.message = ''; b.values = defaultInputs(this.selected()?.manifest.manifest.input_schema); b.raw = {}; b.expected = '';
    if (render) this.h.render();
  }
  input(target) {
    const b = this.buffer(); if (!b || b.busy || b.pending) return false;
    if (target.id === 'home-solution') { this.select(target.value); return true; }
    if (target.id === 'home-request') { b.text = target.value; return true; }
    if (target.id === 'home-expected') { b.expected = target.value; return true; }
    if (target.dataset.argument !== undefined) {
      const name = target.dataset.argument, spec = this.selected()?.manifest.manifest.input_schema.properties?.[name] || {};
      b.raw[name] = target.value;
      try { const value = parseArgument(target.value, spec); if (value === undefined) delete b.values[name]; else b.values[name] = value; delete b.errors[name]; }
      catch (error) { b.errors[name] = error.message === 'Unexpected end of JSON input' ? 'Enter a valid JSON value.' : error.message; }
      return true;
    }
    return false;
  }
  page(tasks, { operation = '', restore = '' } = {}) {
    const b = this.buffer(), selected = this.selected(), manifest = selected?.manifest.manifest;
    const attention = tasks.filter(t => attentionStates.includes(t.state) && !t.archived);
    const model = b.solution === '__model__';
    const setup = !this.items.length && !this.loading && !this.error;
    const fields = manifest ? inputFields(manifest.input_schema, b.values, b.errors, 'home-input', b.raw) : '';
    const composer = `<section class="local-card personal-composer"><h2>${setup ? 'Add your first Python function' : 'Run a task'}</h2>${setup ? `<p>${interfaceText("Run tasks on your computer with your Python Functions.")}</p><a class="button primary" href="#library/functions?new=1">${interfaceText("Add a function")}</a>` : `<form id="home-run" class="local-form" novalidate><div class="personal-input-field"><label for="home-solution">${interfaceText("Function")}</label><select id="home-solution" ${b.pending || b.busy ? 'disabled' : ''}><option value="">${interfaceText("Choose a function")}</option>${this.items.map(v => `<option value="${e(v.manifest.solution.id)}" ${b.solution === v.manifest.solution.id ? 'selected' : ''}>${e(v.manifest.manifest.title)}</option>`).join('')}<option value="__model__" ${model ? 'selected' : ''}>${interfaceText("Ask a local model")}</option></select></div>${fields}${manifest && !Object.keys(manifest.input_schema.properties || {}).length ? `<p>${interfaceText("This Function takes no named inputs.")}</p>` : ''}${model ? `<label for="home-request">${interfaceText("What should be done?")}<textarea id="home-request" required maxlength="4096" placeholder="${interfaceText("Ask your installed local model…")}">${e(b.text)}</textarea></label>` : ''}<details class="personal-options"><summary>${interfaceText("Options")}</summary>${manifest ? `<label for="home-expected">${interfaceText("Expected result (JSON)")}<textarea id="home-expected" rows="2" placeholder="${interfaceText("Use the saved test result for matching inputs")}">${e(b.expected)}</textarea></label><p>${interfaceText("New inputs require an expected result to check against.")}</p><a href="#function/${e(selected.manifest.solution.id)}">${interfaceText("Function settings and tests")}</a>` : ''}<p><a href="#new">${interfaceText("Advanced task options")}</a></p></details><div class="personal-composer-footer"><button type="submit" class="button primary" ${b.busy || b.pending || (!model && !selected?.capabilities.run) ? 'disabled' : ''}>${b.busy ? 'Starting…' : 'Run'}</button></div>${selected && !selected.capabilities.run ? `<p>${interfaceText("Finish setting up this Function.")} <a href="#setup">${interfaceText("Open setup")}</a></p>` : ''}</form>`}${this.loading ? `<p role="status">${interfaceText("Loading Functions…")}</p>` : ''}${this.error ? `<p role="alert">${e(this.error)}</p>` : ''}${b.message ? `<p role="status">${e(b.message)}</p>` : ''}${b.pending ? `<button class="button secondary" data-workspace-action="recover">${interfaceText("Check previous request")}</button>` : ''}</section>`;
    return restore + operation + '<div class="personal-home-grid">' + (attention.length ? `<section class="local-card personal-attention"><h2>${interfaceText("Needs attention")}</h2>${taskRows(attention, { attention: true })}</section>` : '') + composer + `<section class="local-card personal-recent"><h2>${interfaceText("Recent tasks")}</h2>${tasks.length ? taskRows(tasks.filter(t => !t.archived)) + `<a href="#tasks">${interfaceText("View all tasks")}</a>` : `<p>${interfaceText("Your results will appear here.")}</p>`}</section></div>`;
  }
  async run(recover = false) {
    const b = this.buffer(), owner = this.h.owner();
    if (b.busy || (b.pending && !recover) || this.h.blocked()) return;
    b.busy = true; b.message = ''; this.h.render();
    try {
      let preview;
      if (recover) {
        if (!b.pending) return;
        preview = await this.client.call((b.pending.kind==='model'?'/drafts/':'/solution-operations/') + b.pending.id);
        if(preview.draft?.id!==b.pending.id||!preview.summary||!preview.request_digest)throw {code:'identity_mismatch'};
      } else if (b.solution === '__model__') {
        if (!b.text.trim()) {b.message='Enter a request.';return;}
        b.pending={kind:'model',id:operationKey()};this.rememberPending(b);
        preview = await this.h.modelDraft(b.text,b.pending.id);
      } else {
        const selected = this.selected(), manifest = selected?.manifest.manifest;
        if (!selected?.capabilities.run) return;
        for (const name of manifest.input_schema.required || []) if (b.values[name] === undefined) b.errors[name] = 'Enter a value.';
        if (Object.keys(b.errors).length) { b.message = 'Check the marked inputs.'; return; }
        const ref = { id: selected.manifest.solution.id, revision: selected.manifest.solution.revision, digest: selected.manifest.digest };
        const body = { operation_id: operationKey(), solution_ref: ref, arguments: structuredClone(b.values), effect_consent: true };
        if (b.expected.trim()) body.expected_output = JSON.parse(b.expected);
        b.pending = { kind:'solution',id: body.operation_id };this.rememberPending(b);
        preview = await this.client.call('/solution-drafts/' + ref.id + '/compose', { method: 'POST', body });
      }
      if (!this.h.owns(owner)) return;
      // A saved preview issues no execution right. The same explicit Run now
      // enters the existing intent/admission path, including its recovery key.
      await this.h.accept(preview, () => { b.pending = null;this.rememberPending(b); });
    } catch (error) {
      if (this.h.auth(error, owner) || !this.h.owns(owner)) return;
      if ([400, 403, 409, 422].includes(error.status) && !['receipt_pending', 'storage_busy'].includes(error.code)) {b.pending = null;this.rememberPending(b);}
      b.message = error.code === 'local_intent_storage_unavailable' ? 'This tab cannot save request recovery. Enable session storage before starting a task.' : error.code === 'explicit_owner_output_criterion_required' ? 'Enter an expected result for these inputs in Options.' : error.code === 'invalid_schema' ? 'Check the input types and expected result.' : 'The request is not confirmed. Check its status before trying again.';
    } finally { b.busy = false; if (this.h.owns(owner)) this.h.render(); }
  }
  async editTask(view) {
    const input = view.execution.solution_input;
    if (!input) return false;
    const owner = this.h.owner();
    const value = await this.client.call('/solution-drafts/' + input.solution_ref.id + '/revisions/' + input.solution_ref.revision);
    if (!this.h.owns(owner)) return true;
    this.items = [value, ...this.items.filter(v => v.manifest.solution.id !== input.solution_ref.id)];
    const b = this.buffer(); b.solution = input.solution_ref.id; b.values = structuredClone(input.arguments); b.expected = JSON.stringify(input.expected_output); b.raw = {}; b.errors = {};
    this.h.home(); return true;
  }
}
