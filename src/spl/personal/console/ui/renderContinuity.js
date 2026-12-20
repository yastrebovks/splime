export function captureRenderContinuity(document, window) {
  const active = document?.activeElement;
  const selector = focusSelector(active);
  const selection = selectionState(active);
  return {
    element: active,
    route: globalThis.location?.hash,
    selector,
    selection,
    elementScrollLeft: Number(active?.scrollLeft || 0),
    elementScrollTop: Number(active?.scrollTop || 0),
    windowScrollX: Number(window?.scrollX || 0),
    windowScrollY: Number(window?.scrollY || 0),
  };
}

export function restoreRenderContinuity(document, window, continuity) {
  if (!continuity) return;
  if (continuity.route !== globalThis.location?.hash) return;
  const target = continuity.element?.isConnected ? continuity.element : continuity.selector
    ? document?.querySelector?.(continuity.selector)
    : null;
  if (target && typeof target.focus === "function") {
    target.focus({ preventScroll: true });
    if (continuity.selection && typeof target.setSelectionRange === "function" && (target.nodeName==='TEXTAREA'||['text','search','url','tel','password',undefined].includes(target.type))) {
      target.setSelectionRange(
        continuity.selection.start,
        continuity.selection.end,
        continuity.selection.direction,
      );
    }
    target.scrollLeft = continuity.elementScrollLeft;
    target.scrollTop = continuity.elementScrollTop;
  }
  // Rendering restores an exact position. CSS smooth scrolling would leave an
  // animation running while the next refresh captures its intermediate offset.
  window?.scrollTo?.({
    left: continuity.windowScrollX,
    top: continuity.windowScrollY,
    behavior: "instant",
  });
}

export function focusRouteHeading(document, window) {
  const heading = document?.querySelector?.("#route-title");
  window?.scrollTo?.({ left: 0, top: 0, behavior: "instant" });
  if (heading && typeof heading.focus === "function") {
    heading.focus({ preventScroll: true });
  }
}

export function replaceContentAroundPreservedNode(app, document, html, preservedNode) {
  if (
    !app
    || !preservedNode
    || typeof document?.createElement !== "function"
    || typeof app.insertBefore !== "function"
  ) return false;
  const template = document.createElement("template");
  if (!template || !("content" in template)) return false;
  template.innerHTML = html;
  for (const child of Array.from(app.childNodes || [])) {
    if (child !== preservedNode) child.remove?.();
  }
  app.insertBefore(template.content, preservedNode);
  return true;
}

function selectionState(element) {
  if (
    typeof element?.selectionStart !== "number"
    || typeof element?.selectionEnd !== "number"
  ) {
    return null;
  }
  return {
    start: element.selectionStart,
    end: element.selectionEnd,
    direction: element.selectionDirection || "none",
  };
}

function focusSelector(element) {
  if (!element || element === globalThis.document?.body) return "";
  if (element.id) return `#${cssEscape(element.id)}`;
  // Editors throughout Personal use data addresses, including controls outside
  // forms. Retain the complete address: a port name alone is not unique.
  const address = Array.from(element.attributes || [])
    .filter(attr => (attr.name==='name'||attr.name.startsWith('data-')) && attr.name !== 'data-render-key')
    .map(attr => `[${attr.name}="${cssEscape(attr.value)}"]`).join('');
  if (address) {
    const scope = element.closest?.('[data-render-key],form[id],fieldset[id]');
    const prefix = scope?.id ? `#${cssEscape(scope.id)} ` : scope?.getAttribute?.('data-render-key') ? `[data-render-key="${cssEscape(scope.getAttribute('data-render-key'))}"] ` : '';
    return prefix + element.tagName.toLowerCase() + address;
  }
  const action = element.dataset?.action;
  const scope = element.dataset?.scope;
  if (action && scope) {
    return `[data-action="${cssEscape(action)}"][data-scope="${cssEscape(scope)}"]`;
  }
  const form = element.form;
  if (form?.id && element.name) {
    const candidates = Array.from(form.elements || [])
      .filter((field) => field.name === element.name);
    const index = candidates.indexOf(element);
    return `#${cssEscape(form.id)} [name="${cssEscape(element.name)}"]${index > 0 ? `:nth-of-type(${index + 1})` : ""}`;
  }
  if (action) return `[data-action="${cssEscape(action)}"]`;
  const route = element.dataset?.route;
  if (route) return `[data-route="${cssEscape(route)}"]`;
  return "";
}

function cssEscape(value) {
  if (globalThis.CSS?.escape) return globalThis.CSS.escape(String(value));
  return String(value).replace(/(["\\])/g, "\\$1");
}
