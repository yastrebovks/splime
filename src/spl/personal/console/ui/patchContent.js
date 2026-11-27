/** Reconcile trusted rendered HTML while retaining unchanged DOM and user state. */
export function patchContent(root, html) {
  const document = root.ownerDocument, active = document.activeElement;
  const selection = document.getSelection();
  const range = selection?.rangeCount ? {anchor:selection.anchorNode,anchorOffset:selection.anchorOffset,focus:selection.focusNode,focusOffset:selection.focusOffset} : null;
  const template = document.createElement('template');
  template.innerHTML = html;
  patchChildren(root, template.content);
  if (active?.isConnected && document.activeElement !== active) active.focus({preventScroll:true});
  if (range?.anchor?.isConnected && range?.focus?.isConnected) {
    const bound = (node, offset) => Math.min(offset, node.nodeType === 3 ? node.length : node.childNodes.length);
    selection.setBaseAndExtent(range.anchor,bound(range.anchor,range.anchorOffset),range.focus,bound(range.focus,range.focusOffset));
  }
}
function key(node) {
  if (node.nodeType !== 1) return '';
  return node.id || node.getAttribute('data-render-key') || node.getAttribute('data-task-href') || '';
}
function compatible(a, b) {
  return a && a.nodeType === b.nodeType && a.nodeName === b.nodeName && key(a) === key(b);
}
function patchChildren(root, next) {
  const keyed = new Map(Array.from(root.childNodes).filter(key).map(n => [key(n), n]));
  let cursor = root.firstChild;
  for (const wanted of Array.from(next.childNodes)) {
    const candidate = key(wanted) ? keyed.get(key(wanted)) : cursor;
    if (compatible(candidate, wanted)) {
      if (candidate !== cursor) {
        if (typeof root.moveBefore === 'function') root.moveBefore(candidate, cursor);
        else root.insertBefore(candidate, cursor);
      }
      patchNode(candidate, wanted);
      cursor = candidate.nextSibling;
    } else {
      root.insertBefore(wanted, cursor);
    }
  }
  while (cursor) {
    const next = cursor.nextSibling;
    cursor.remove();
    cursor = next;
  }
}
function patchNode(current, next) {
  if (current.nodeType !== 1) {
    if (current.nodeValue !== next.nodeValue) current.nodeValue = next.nodeValue;
    return;
  }
  // Disclosure state belongs to the reader, not to a background status poll.
  const keepOpen = current.nodeName === 'DETAILS';
  for (const attr of Array.from(current.attributes)) {
    if (!(keepOpen && attr.name === 'open') && !next.hasAttribute(attr.name)) current.removeAttribute(attr.name);
  }
  for (const attr of Array.from(next.attributes)) {
    if (!(keepOpen && attr.name === 'open') && current.getAttribute(attr.name) !== attr.value) current.setAttribute(attr.name, attr.value);
  }
  const value = next.value, checked = next.checked;
  patchChildren(current, next);
  if (current.nodeName === 'INPUT' && current.type !== 'file') {
    if (current.value !== value) current.value = value;
    if (current.checked !== checked) current.checked = checked;
  }
  if (['TEXTAREA', 'SELECT'].includes(current.nodeName) && current.value !== value) current.value = value;
}
