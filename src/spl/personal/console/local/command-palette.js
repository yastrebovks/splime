import {ui as interfaceText} from './ui-copy.js';
import {ui,isRu} from './ui-copy.js';
import {matchLabels} from './search-labels.js';
import {escapeText as e} from './client.js';
import {overlayChanged,trapFocus} from './popups.js';

export class CommandPalette {
 constructor(client){this.client=client;this.sequence=0;this.results=[];this.index=0;this.previous=null;}
 open(){
  if(this.node||!this.client.session)return;
  this.previous=document.activeElement;this.node=document.createElement('div');this.node.className='task-modal-backdrop';
  this.node.innerHTML=`<section class="local-card task-modal task-palette" role="dialog" aria-modal="true" aria-label="${ui('Search Personal')}" tabindex="-1"><header><label for="personal-command-query">${ui('Search Personal')}</label><button class="button secondary" data-palette-close aria-label="${ui('Close search')}">${interfaceText("Esc")}</button></header><input id="personal-command-query" role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls="personal-command-results" aria-describedby="personal-command-status" autocomplete="off" placeholder="${ui('Tasks, models, Functions, Agents, settings…')}"><p id="personal-command-status" role="status"></p><div id="personal-command-results" role="listbox" aria-label="${ui('Search results')}"></div><footer class="local-muted">${ui('↑ ↓ Select · Enter Open · ⌘/Ctrl Enter Details · Esc Close')}</footer></section>`;
  this.app=document.getElementById('app');this.wasInert=this.app?.inert;if(this.app)this.app.inert=true;
  document.body.append(this.node);this.input=this.node.querySelector('input');this.input.focus();
  this.routeClose=()=>this.close();window.addEventListener('hashchange',this.routeClose,{once:true});
  this.node.addEventListener('input',()=>{clearTimeout(this.timer);this.abort?.abort();this.sequence++;this.results=[];this.paint();this.node.querySelector('[role=status]').textContent=ui('Searching…');this.timer=setTimeout(()=>this.search(),120);});
  this.node.addEventListener('keydown',ev=>this.key(ev));
  this.node.addEventListener('click',ev=>{if(ev.target===this.node||ev.target.closest('[data-palette-close]'))this.close();const option=ev.target.closest('[data-palette-index]');if(option)this.choose(Number(option.dataset.paletteIndex),ev.metaKey||ev.ctrlKey);});
  overlayChanged();this.search();
 }
 close(){if(!this.node)return;this.sequence++;clearTimeout(this.timer);this.abort?.abort();window.removeEventListener('hashchange',this.routeClose);this.node.remove();this.node=null;if(this.app)this.app.inert=this.wasInert;if(this.previous?.isConnected)this.previous.focus({preventScroll:true});overlayChanged();}
 async search(){
  const sequence=++this.sequence;this.abort=new AbortController();this.node.querySelector('[role=status]').textContent=ui('Searching…');this.node.querySelector('[role=listbox]').setAttribute('aria-busy','true');
  try{
   const data=await this.client.call('/search?q='+encodeURIComponent(this.input.value),{signal:this.abort.signal});
   if(sequence!==this.sequence||!this.node)return;
   this.results=data.results;this.index=0;this.paint();
  }catch(error){if(sequence===this.sequence&&this.node&&!this.client.isSessionLoss(error)){this.results=[];this.paint();this.node.querySelector('[role=status]').textContent='Search could not be loaded. Try again.';}}
 }
 paint(){
  this.node.querySelector('[role=listbox]').setAttribute('aria-busy','false');
  this.node.querySelector('[role=listbox]').innerHTML=this.results.map((r,i)=>`<div id="personal-command-${i}" role="option" aria-selected="${i===this.index}" data-palette-index="${i}"><span class="local-muted">${e(r.kind.replaceAll('_',' '))}</span><strong>${e(r.title)}</strong><span>${e(r.subtitle||'')}</span>${r.matched?.length?`<span>Matched: ${e(matchLabels(r.matched))}</span>`:''}</div>`).join('');
  this.node.querySelector('[role=status]').textContent=this.results.length?(isRu()?'Найдено · '+this.results.length:this.results.length+' results'):ui('No results. Try a task or model name.');
  if(this.results.length)this.input.setAttribute('aria-activedescendant','personal-command-'+this.index);else this.input.removeAttribute('aria-activedescendant');
 }
 key(ev){
  if(ev.defaultPrevented)return;
  if(ev.key==='Escape'){ev.preventDefault();this.close();return;}
  if(ev.key==='ArrowDown'||ev.key==='ArrowUp'){ev.preventDefault();this.index=(this.index+(ev.key==='ArrowDown'?1:-1)+this.results.length)%Math.max(1,this.results.length);this.paint();this.node.querySelector('[aria-selected=true]')?.scrollIntoView({block:'nearest'});return;}
  if(ev.key==='Enter'){ev.preventDefault();this.choose(this.index,ev.metaKey||ev.ctrlKey);return;}
  trapFocus(ev,this.node.querySelector('[role=dialog]'),document);
 }
 choose(index,run){
  const row=this.results[index];if(!row)return;
  let url=row.url;if(!run&&row.kind==='function')url='#home?function='+row.id.slice(9);if(!run&&row.kind==='agent')url='#home?agent='+row.id.slice(6);if(!run&&row.kind==='model_profile'&&row.profile?.state==='ready'){const task=Object.keys(row.profile.tasks).find(t=>['asr.transcribe','audio.diarize','ocr.document','vision.describe','tts.speak','image.remove_background','image.generate','image.edit','image.upscale','text.rerank'].includes(t));url=task?'#studio/'+task:'#chat?model='+row.id;}
  if(typeof url!=='string'||!url.startsWith('#'))return;
  this.close();location.hash=url;
 }
}
