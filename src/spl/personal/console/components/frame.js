/** Pure shared Console chrome. Slots contain trusted, escaped presenter HTML. */
export function renderConsoleFrame({ sidebar = "", banners = "", topbar = "", content = "", mobile = "", inert = false, busy = false } = {}) {
  return `<div class="console-shell" ${inert ? 'inert aria-hidden="true"' : ""}>
    ${sidebar}<main class="workspace" aria-labelledby="route-title"${busy ? ' aria-busy="true"' : ""}>
      ${banners}${topbar}${content}
    </main>${mobile}</div>`;
}
