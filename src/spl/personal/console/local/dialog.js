import {escapeText as e} from './client.js';
/** One owner decision, in this page. No browser-owned prompts or polling. */
export function ownerDialog({title,message='',action='Confirm',value,destructive=false}){
 return new Promise(resolve=>{
  const previous=document.activeElement,root=document.createElement('div');root.className='personal-modal-backdrop owner-dialog';
  root.innerHTML=`<section role="dialog" aria-modal="true" aria-labelledby="owner-dialog-title" class="personal-wizard"><h2 id="owner-dialog-title">${e(title)}</h2><p>${e(message)}</p>${value!==undefined?`<label>Conversation title<input maxlength="200" value="${e(value)}"></label>`:''}<div class="local-actions"><button class="button ${destructive?'destructive':'primary'}" data-decision="yes">${e(action)}</button><button class="button secondary" data-decision="no">Cancel</button></div></section>`;
  const app=document.getElementById('app'),wasInert=app?.inert;if(app)app.inert=true;document.body.append(root);
  const controls=[...root.querySelectorAll('input,button')];let settled=false;
  const finish=accepted=>{if(settled)return;settled=true;const input=root.querySelector('input');const result=accepted?(input?input.value.trim():true):null;if(accepted&&input&&!result){input.focus();return void(settled=false);}window.removeEventListener('hashchange',routeClose);root.remove();if(app)app.inert=wasInert;if(previous?.isConnected)previous.focus({preventScroll:true});resolve(result);};
  const routeClose=()=>finish(false);window.addEventListener('hashchange',routeClose,{once:true});
  root.addEventListener('click',ev=>{const b=ev.target.closest('[data-decision]');if(b)finish(b.dataset.decision==='yes');});
  root.addEventListener('keydown',ev=>{if(ev.key==='Escape'){ev.preventDefault();finish(false);}else if(ev.key==='Enter'&&ev.target.tagName==='INPUT'){ev.preventDefault();finish(true);}else if(ev.key==='Tab'){const i=controls.indexOf(document.activeElement);if(ev.shiftKey&&i<=0){ev.preventDefault();controls.at(-1).focus();}else if(!ev.shiftKey&&(i<0||i===controls.length-1)){ev.preventDefault();controls[0].focus();}}});
  (root.querySelector('input')||controls.at(-1)).focus();root.querySelector('input')?.select();
 });
}
