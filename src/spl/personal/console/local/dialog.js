import {ui as interfaceText} from './ui-copy.js';
import {escapeText as e} from './client.js';
import {isRu} from './ui-copy.js';
import {overlayChanged,trapFocus} from './popups.js';
let sequence=0;
/** One owner decision, in this page. No browser-owned prompts or polling. */
export function ownerDialog({title,message='',action='Confirm',value,destructive=false}){
 return new Promise(resolve=>{
  const previous=document.activeElement,root=document.createElement('div'),titleId='owner-dialog-title-'+(++sequence);root.className='personal-modal-backdrop owner-dialog';
  root.innerHTML=`<section role="dialog" aria-modal="true" aria-labelledby="${titleId}" class="personal-wizard owner-dialog-panel" tabindex="-1"><header><h2 id="${titleId}">${e(title)}</h2><button class="button secondary" data-decision="no" aria-label="${isRu()?'Закрыть окно':'Close dialog'}">×</button></header><div class="personal-overlay-body"><p>${e(message)}</p>${value!==undefined?`<label>${interfaceText("Conversation title")}<input maxlength="200" value="${e(value)}"></label>`:''}</div><footer class="local-actions"><button class="button ${destructive?'destructive':'primary'}" data-decision="yes">${e(action)}</button><button class="button secondary" data-decision="no">${isRu()?'Отмена':'Cancel'}</button></footer></section>`;
  const app=document.getElementById('app'),wasInert=app?.inert;if(app)app.inert=true;document.body.append(root);
  const controls=[...root.querySelectorAll('input,button')];let settled=false;
  const finish=accepted=>{if(settled)return;settled=true;const input=root.querySelector('input');const result=accepted?(input?input.value.trim():true):null;if(accepted&&input&&!result){input.focus();return void(settled=false);}window.removeEventListener('hashchange',routeClose);root.remove();if(app)app.inert=wasInert;if(previous?.isConnected)previous.focus({preventScroll:true});overlayChanged();resolve(result);};
  const routeClose=()=>finish(false);window.addEventListener('hashchange',routeClose,{once:true});
  root.addEventListener('click',ev=>{const b=ev.target.closest('[data-decision]');if(b)finish(b.dataset.decision==='yes');else if(ev.target===root)finish(false);});
  root.addEventListener('keydown',ev=>{if(ev.defaultPrevented)return;if(ev.key==='Escape'){ev.preventDefault();finish(false);}else if(ev.key==='Enter'&&ev.target.tagName==='INPUT'){ev.preventDefault();finish(true);}else trapFocus(ev,root.querySelector('[role=dialog]'),document);});
  (root.querySelector('input')||controls.at(-1)).focus();root.querySelector('input')?.select();
  overlayChanged();
 });
}
