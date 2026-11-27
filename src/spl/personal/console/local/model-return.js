/** Memory-only Draft return snapshots; never mutates server data or another ID. */
export function captureModelReturn(session, saved, edit, dirty, editor, field) {
  if (!session || !saved) return null;
  return { installation:session.installation_id, project:session.project_id, id:saved.draft.id,
    revision:saved.draft.revision, editor, edit:{...edit}, dirty,
    selection:field ? [field.selectionStart,field.selectionEnd] : null };
}
export function applicableReturn(value, session, view) {
  return value && value.installation===session?.installation_id && value.project===session?.project_id && value.id===view?.draft?.id;
}
