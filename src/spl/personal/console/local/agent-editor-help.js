import {ui} from './ui-copy.js';
import {escapeText as e} from './client.js';
/** Native disclosure: keyboard operable, no hover-only help or new event handler. */
export function editorHelp(id,title,text){return `<details class="agent-help" data-render-key="agent-help-${e(id)}"><summary aria-label="${e(ui("Help"))}: ${e(ui(title))}" title="${e(ui(title))}">?</summary><p>${e(ui(text))}</p></details>`;}
