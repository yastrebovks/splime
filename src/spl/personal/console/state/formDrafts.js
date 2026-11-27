export function activeModalContinuityKey(state) {
  return String(state?.modal?.draftKey || state?.modal?.type || "");
}

export function captureFormDraft(state, form) {
  const key = formDraftKey(state, form);
  if (!key || !form?.elements) return;
  const fields = {};
  for (const field of Array.from(form.elements)) {
    const name = fieldDraftKey(field);
    if (!name || field.disabled) continue;
    const type = String(field.type || "").toLowerCase();
    if (type === "checkbox" || type === "radio") {
      fields[name] ||= { kind: "choices", values: [] };
      if (field.checked) fields[name].values.push(String(field.value));
      continue;
    }
    if (type === "select-multiple") {
      fields[name] = {
        kind: "choices",
        values: Array.from(field.options || [])
          .filter((option) => option.selected)
          .map((option) => String(option.value)),
      };
      continue;
    }
    fields[name] = { kind: "value", value: String(field.value ?? "") };
  }
  state.formDrafts ||= {};
  state.formDrafts[key] = fields;
}

export function captureFormDrafts(state, root) {
  for (const form of Array.from(root?.querySelectorAll?.("form") || [])) {
    captureFormDraft(state, form);
  }
  const modal = root?.querySelector?.(".modal");
  const draftKey = activeModalContinuityKey(state);
  if (modal && draftKey) {
    state.modalDraftContinuity = {
      draftKey,
      modalType: state.modal?.type || "",
      scrollLeft: Number(modal.scrollLeft || 0),
      scrollTop: Number(modal.scrollTop || 0),
      disclosures: Object.fromEntries(
        Array.from(modal.querySelectorAll?.("[data-draft-disclosure]") || [])
          .map((details) => [details.dataset.draftDisclosure, Boolean(details.open)]),
      ),
    };
  }
}

export function restoreFormDrafts(state, root) {
  for (const form of Array.from(root?.querySelectorAll?.("form") || [])) {
    const draft = state.formDrafts?.[formDraftKey(state, form)];
    if (!draft) continue;
    for (const field of Array.from(form.elements || [])) {
      const saved = draft[fieldDraftKey(field)];
      if (!saved || field.disabled) continue;
      const type = String(field.type || "").toLowerCase();
      if (type === "checkbox" || type === "radio") {
        field.checked = saved.kind === "choices" && saved.values.includes(String(field.value));
      } else if (type === "select-multiple") {
        for (const option of Array.from(field.options || [])) {
          option.selected = saved.kind === "choices" && saved.values.includes(String(option.value));
        }
      } else if (saved.kind === "value") {
        field.value = saved.value;
      }
    }
  }
  const modal = root?.querySelector?.(".modal");
  const continuity = state.modalDraftContinuity;
  if (
    modal
    && continuity?.draftKey === activeModalContinuityKey(state)
    && continuity?.modalType === (state.modal?.type || "")
  ) {
    modal.scrollLeft = Number(continuity.scrollLeft || 0);
    modal.scrollTop = Number(continuity.scrollTop || 0);
    for (const details of Array.from(modal.querySelectorAll?.("[data-draft-disclosure]") || [])) {
      const open = continuity.disclosures?.[details.dataset.draftDisclosure];
      if (typeof open === "boolean") details.open = open;
    }
  }
}

export function clearModalDrafts(state, modalDraftKey) {
  if (!modalDraftKey) return;
  const prefix = `${modalDraftKey}/`;
  for (const key of Object.keys(state.formDrafts || {})) {
    if (key.startsWith(prefix)) delete state.formDrafts[key];
  }
  if (state.modalDraftContinuity?.draftKey === modalDraftKey) {
    state.modalDraftContinuity = null;
  }
}

function fieldDraftKey(field) {
  if (field?.name) return String(field.name);
  if (field?.dataset?.kwarg && field.dataset.name) {
    return `kwarg:${String(field.dataset.name)}`;
  }
  return "";
}

function formDraftKey(state, form) {
  const formId = String(form?.id || form?.getAttribute?.("name") || "");
  if (!formId) return "";
  const modalKey = form.closest?.("[data-modal-draft-key]")?.dataset?.modalDraftKey
    || activeModalContinuityKey(state);
  return modalKey ? `${modalKey}/${formId}` : `page/${formId}`;
}
