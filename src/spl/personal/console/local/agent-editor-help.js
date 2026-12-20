import {escapeText as e} from './client.js';
/** Native disclosure: keyboard operable, no hover-only help or new event handler. */
export function editorHelp(id,title,text){return `<details class="agent-help" data-render-key="agent-help-${e(id)}"><summary aria-label="Help: ${e(title)}" title="${e(title)}">?</summary><p>${e(text)}</p></details>`;}
