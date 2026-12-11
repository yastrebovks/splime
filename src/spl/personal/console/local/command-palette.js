import {matchLabels} from './search-labels.js';
import {escapeText as e} from './client.js';

export class CommandPalette {
 constructor(client){this.client=client;this.sequence=0;this.results=[];this.index=0;this.previous=null;}
 open(){
  if(this.node||!this.client.session)return;
  this.previous=document.activeElement;this.node=document.createElement('div');this.node.className='task-modal-backdrop';
  this.node.innerHTML='<section class="local-card task-modal task-palette" role="dialog" aria-modal="true" aria-label="Search Personal"><div class="local-actions"><label for="personal-command-query">Search Personal</label><button class="button secondary" data-palette-close aria-label="Close search">Esc</button></div><input id="personal-command-query" role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls="personal-command-results" autocomplete="off" placeholder="Tasks, models, Functions, Agents, settings…"><p id="personal-command-status" role="status"></p><div id="personal-command-results" role="listbox" aria-label="Search results"></div><p class="local-muted">↑ ↓ Select · Enter Open · ⌘/Ctrl Enter Details · Esc Close</p></section>';
  document.body.append(this.node);this.input=this.node.querySelector('input');this.input.focus();
  this.node.addEventListener('input',()=>{clearTimeout(this.timer);this.abort?.abort();this.sequence++;this.timer=setTimeout(()=>this.search(),120);});
  this.node.addEventListener('keydown',ev=>this.key(ev));
  this.node.addEventListener('click',ev=>{if(ev.target===this.node||ev.target.closest('[data-palette-close]'))this.close();const option=ev.target.closest('[data-palette-index]');if(option)this.choose(Number(option.dataset.paletteIndex),ev.metaKey||ev.ctrlKey);});
  this.search();
 }
 close(){this.sequence++;clearTimeout(this.timer);this.abort?.abort();this.node?.remove();this.node=null;this.previous?.focus?.();}
 async search(){
  const sequence=++this.sequence;this.abort=new AbortController();
  try{
   const data=await this.client.call('/search?q='+encodeURIComponent(this.input.value),{signal:this.abort.signal});
   if(sequence!==this.sequence||!this.node)return;
   this.results=data.results;this.index=0;this.paint();
  }catch(error){if(sequence===this.sequence&&this.node&&!this.client.isSessionLoss(error))this.node.querySelector('[role=status]').textContent='Search could not be loaded. Try again.';}
 }
 paint(){
  this.node.querySelector('[role=listbox]').innerHTML=this.results.map((r,i)=>`<div id="personal-command-${i}" role="option" aria-selected="${i===this.index}" data-palette-index="${i}"><span class="local-muted">${e(r.kind.replaceAll('_',' '))}</span><strong>${e(r.title)}</strong><span>${e(r.subtitle||'')}</span>${r.matched?.length?`<span>Matched: ${e(matchLabels(r.matched))}</span>`:''}</div>`).join('');
  this.node.querySelector('[role=status]').textContent=this.results.length?this.results.length+' results':'No results. Try a task or model name.';
  if(this.results.length)this.input.setAttribute('aria-activedescendant','personal-command-'+this.index);else this.input.removeAttribute('aria-activedescendant');
 }
 key(ev){
  if(ev.key==='Escape'){ev.preventDefault();this.close();return;}
  if(ev.key==='ArrowDown'||ev.key==='ArrowUp'){ev.preventDefault();this.index=(this.index+(ev.key==='ArrowDown'?1:-1)+this.results.length)%Math.max(1,this.results.length);this.paint();this.node.querySelector('[aria-selected=true]')?.scrollIntoView({block:'nearest'});return;}
  if(ev.key==='Enter'){ev.preventDefault();this.choose(this.index,ev.metaKey||ev.ctrlKey);return;}
  if(ev.key==='Tab'){const close=this.node.querySelector('button');if(ev.shiftKey&&document.activeElement===close){ev.preventDefault();this.input.focus();}else if(!ev.shiftKey&&document.activeElement===this.input){ev.preventDefault();close.focus();}}
 }
 choose(index,run){
  const row=this.results[index];if(!row)return;
  let url=row.url;if(!run&&row.kind==='function')url='#home?function='+row.id.slice(9);if(!run&&row.kind==='agent')url='#home?agent='+row.id.slice(6);if(!run&&row.kind==='model_profile'&&row.profile?.state==='ready'){const task=Object.keys(row.profile.tasks).find(t=>['asr.transcribe','audio.diarize','ocr.document','vision.describe','tts.speak','image.remove_background','image.generate','image.edit','image.upscale','text.rerank'].includes(t));url=task?'#studio/'+task:'#chat?model='+row.id;}
  if(typeof url!=='string'||!url.startsWith('#'))return;
  this.close();location.hash=url;
 }
}
