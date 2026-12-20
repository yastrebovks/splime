import {ui} from './ui-copy.js';
/** Home stores shortcuts to Studio; execution and configuration remain in Studio. */
import {escapeText as e} from './client.js';
import {icon} from '../icons.js';
import {usageText as t} from './usage-i18n.js';

const clone=value=>structuredClone(value);
const key=value=>value.kind+':'+value.id;
const kinds=['native','text','function','agent','workflow'];
const kindName=kind=>({native:t('home.type.native','Native task'),text:t('home.type.text','Text task'),function:t('home.type.function','Function'),agent:t('home.type.agent','Agent'),workflow:t('home.type.workflow','Workflow')})[kind]||(kind==='process'?t('home.type.process','Process'):'');
const raw=value=>({kind:value.kind,id:value.id,name:value.name?.trim()||null,...(value.kind==='process'?{version:value.version}:{})});
const button=(action,label,{id='',disabled=false,focus='',extra=''}={})=>`<button type="button" class="button secondary" data-home-action="${action}" data-home-id="${e(id)}" ${focus?`data-home-focus="${e(focus)}"`:''} ${disabled?'disabled':''} ${extra}>${e(label)}</button>`;
const target=value=>value.kind==='process'?'#studio/process/'+encodeURIComponent(value.id)+'?version='+encodeURIComponent(value.version)+'&from=home':value.kind==='internal'?({chat:'#chat?new=1',run:'#home?run=1'})[value.id]||null:'#studio/preset/'+encodeURIComponent(value.id)+'?from=home';

export function homeShortcutPinned(state,presetId){return !!state?.actions?.some(a=>a.kind==='preset'&&a.id===presetId);}
export function homeShortcutError(error){
 const messages={home_invalid:t('home.invalid','Check the shortcut names and selected scenarios, then save again.'),home_duplicate:t('home.duplicate','This action already has a Home shortcut. Remove the duplicate before saving.'),home_revision_conflict:t('home.conflict','Home changed in another tab. Your changes are kept. Reload the saved list and compare before saving.'),home_preset_unavailable:t('home.preset.unavailable','This Studio scenario is archived or missing. Restore it in Studio before adding its shortcut.'),home_layout_unsupported:t('home.layout.unsupported','Saved Home uses an unsupported format. Update Personal to open it; the stored layout has been kept.'),connection_lost:t('home.offline','Personal could not be reached. Your changes are kept; reload the saved Home before retrying.'),preset_missing:t('home.missing','This Studio scenario is unavailable. The shortcut can be removed without deleting saved work.'),invalid_schema:t('home.invalid','Check the shortcut names and selected scenarios, then save again.')};
 const message=error?.publicMessage;
 return messages[error?.code]||(message&&message!==error?.code&&!/^[a-z][a-z0-9_]*$/.test(message)?message:t('home.failed','The Home change could not be confirmed. Your changes are kept. Reload the saved list before retrying.'));
}
export async function setPresetHomeShortcut(client,preset,{pinned=true,state=null}={}){
 const current=state||await client.call('/experience/home');
 return client.call('/experience/home',{method:'POST',body:{action:pinned?'pin':'unpin',expected_revision:current.revision,preset_id:typeof preset==='string'?preset:preset.id}});
}

export class HomeActions {
 constructor(client,h){this.client=client;this.h=h;this.reset();}
 reset(){this.retire();this.value=null;this.draft=[];this.editing=false;this.dirty=false;this.error='';this.notice='';this.conflict=false;this.remote=null;this.undo=null;this.localUndo=null;this.picker=false;this.choices=[];this.hasMore=false;this.query='';this.kind='all';}
 retire(){this.sequence=(this.sequence||0)+1;this.loading=false;this.busy=false;this.choiceLoading=false;this.choiceSequence=(this.choiceSequence||0)+1;}
 current(sequence,owner){return sequence===this.sequence&&this.h.owns(owner);}
 async enter({review=false}={}){
  const sequence=++this.sequence,owner=this.h.owner();this.loading=true;this.error='';
  try{const value=await this.client.call('/experience/home');if(!this.current(sequence,owner))return;
   if(this.dirty&&this.value&&value.revision!==this.value.revision&&!review){this.remote=value;this.conflict=true;this.error=homeShortcutError({code:'home_revision_conflict'});}
   else{this.value=value;if(!this.dirty)this.draft=clone(value.actions);if(review){this.remote=value;this.conflict=false;this.notice=t('home.reviewed','The saved list is shown below. Your local edits are kept; compare both lists before choosing Save Home.');}}
  }catch(error){if(this.current(sequence,owner)&&!this.client.isSessionLoss?.(error))this.error=homeShortcutError(error);}
  finally{if(this.current(sequence,owner)){this.loading=false;this.h.render();}}
 }
 item(action){const saved=this.value?.items?.find(v=>key(v)===key(action));if(saved)return saved;const preset=this.choices.find(v=>v.id===action.id);return {...action,title:preset?.name||({chat:t('home.chat','Start a chat'),run:t('home.run','Run a Function or Agent')})[action.id]||action.name||action.id,preset_kind:preset?.config.kind,status:action.kind==='internal'||preset?'ready':'missing'};}
 title(action){
  const item=this.item(action),title=item.title||action.id;
  if(item.builtin===true&&(!action.name||action.name===title))return ui(title);
  return action.name||(action.kind==='internal'?ui(title):title);
 }
 shortcut(a){
  const glyph=a.kind==='internal'?(a.id==='chat'?'chat':'play'):a.kind==='process'?'sync':'studio';
  return `<span class="home-shortcut-icon" aria-hidden="true">${icon(glyph)}</span><span class="home-shortcut-name">${e(this.title(a))}</span>`;
 }
 focus(selector){this.h.render();globalThis.document?.querySelector?.(selector)?.focus();}
 customize(){if(!this.editing){this.draft=clone(this.value?.actions||[]);this.dirty=false;}this.editing=true;this.localUndo=null;this.focus('[data-home-name]');}
 changed(){this.dirty=JSON.stringify(this.draft.map(raw))!==JSON.stringify(this.value?.actions||[]);this.error='';this.notice=t('home.unsaved','Home changes are kept in this tab. Save Home to apply them.');}
 input(el){
  if(this.busy&&(el.dataset?.homeName!==undefined||el.dataset?.homeQuery!==undefined||el.dataset?.homeKind!==undefined))return true;
  if(el.dataset?.homeName!==undefined){const action=this.draft.find(a=>key(a)===el.dataset.homeName);if(action){action.name=el.value||null;this.changed();this.h.render();}return true;}
  if(el.dataset?.homeQuery!==undefined){this.query=el.value;return true;}
  if(el.dataset?.homeKind!==undefined){this.kind=el.value;this.h.render();return true;}
  return false;
 }
 keydown(ev){
  const row=ev.target.closest?.('[data-home-row]');if(!this.editing||!row||!ev.altKey||!['ArrowUp','ArrowDown'].includes(ev.key))return false;
  ev.preventDefault();this.move(row.dataset.homeRow,ev.key==='ArrowUp'?-1:1);return true;
 }
 move(id,direction){const index=this.draft.findIndex(a=>key(a)===id),next=index+direction;if(index<0||next<0||next>=this.draft.length)return;
  [this.draft[index],this.draft[next]]=[this.draft[next],this.draft[index]];this.changed();this.notice=t('home.moved','Shortcut moved. Save Home to apply the order.');this.focus(`[data-home-name="${id}"]`);
 }
 async choicesPage(append=false){
  const sequence=++this.choiceSequence,owner=this.h.owner();this.choiceLoading=true;this.error='';this.h.render();
  try{const params=new URLSearchParams({q:this.query,scope:'all',archived:'0',offset:String(append?this.choices.length:0),limit:'24'}),value=await this.client.call('/studio/presets?'+params);
   if(sequence!==this.choiceSequence||!this.h.owns(owner))return;this.choices=append?[...this.choices,...value.items]:value.items;this.hasMore=!!value.has_more;
  }catch(error){if(sequence===this.choiceSequence&&this.h.owns(owner)&&!this.client.isSessionLoss?.(error))this.error=homeShortcutError(error);}
  finally{if(sequence===this.choiceSequence&&this.h.owns(owner)){this.choiceLoading=false;this.h.render();}}
 }
 async commit(actions,{undo=true,call=(...args)=>this.client.call(...args)}={}){
  const before=clone(this.value.actions),value=await call('/experience/home',{method:'POST',body:{action:'save',expected_revision:this.value.revision,actions:actions.map(raw)}});
  this.value=value;this.draft=clone(value.actions);this.dirty=false;this.conflict=false;this.remote=null;this.editing=false;this.picker=false;this.localUndo=null;
  this.undo=undo?{actions:before,revision:value.revision}:null;this.notice=t('home.saved','Home saved. Studio scenarios, results and schedules are unchanged.');
 }
 async action(action,id=''){
  if(this.busy)return;
  if(action==='customize'){this.customize();return;}
  if(action==='up'||action==='down'){this.move(id,action==='up'?-1:1);return;}
  if(action==='picker-close'){this.picker=false;this.focus('[data-home-action="add"]');return;}
  if(action==='add'){if(!this.editing)this.customize();this.picker=true;await this.choicesPage();this.focus('[data-home-query]');return;}
  if(action==='search'||action==='more'){await this.choicesPage(action==='more');return;}
  if(action==='select'||action==='select-internal'){
   const kind=action==='select'?'preset':'internal';if(kind==='internal'&&!['chat','run'].includes(id))return;
   if(!this.draft.some(a=>a.kind===kind&&a.id===id)){this.draft.push({kind,id,name:null});this.changed();}else this.notice=t('home.already','This scenario already has a Home shortcut.');
   this.picker=false;this.focus(`[data-home-name="${kind}:${id}"]`);return;
  }
  if(action==='cancel'){this.editing=false;this.draft=clone(this.value?.actions||[]);this.dirty=false;this.conflict=false;this.remote=null;this.picker=false;this.localUndo=null;this.error='';this.notice=t('home.cancelled','Unsaved Home changes discarded.');this.focus('[data-home-action="customize"]');return;}
  if(action==='remove'&&this.editing){this.localUndo=clone(this.draft);this.draft=this.draft.filter(a=>key(a)!==id);this.changed();this.notice=t('home.removed.local','Shortcut removed from this draft. The saved scenario is kept. Save Home to apply.');this.focus('[data-home-action="undo-local"]');return;}
  if(action==='undo-local'&&this.localUndo){this.draft=this.localUndo;this.localUndo=null;this.changed();this.h.render();return;}
  if(action==='reload'){await this.enter({review:true});return;}
  if(action==='use-saved'){this.draft=clone(this.value.actions);this.dirty=false;this.remote=null;this.conflict=false;this.notice=t('home.saved.loaded','Saved Home loaded. No server change was made.');this.h.render();return;}
  if(this.busy||!this.value)return;const owner=this.h.owner(),sequence=this.sequence;this.busy=true;this.error='';this.h.render();
  const call=async(...args)=>{const value=await this.client.call(...args);if(!this.current(sequence,owner))throw {code:'home_retired'};return value;};
  try{
   if(action==='save'){if(this.conflict)throw {code:'home_revision_conflict'};await this.commit(this.draft,{call});}
   else if(action==='remove')await this.commit(this.value.actions.filter(a=>key(a)!==id),{call});
   else if(action==='undo'&&this.undo){const previous=this.undo;this.draft=clone(previous.actions);this.dirty=true;const value=await call('/experience/home',{method:'POST',body:{action:'save',expected_revision:previous.revision,actions:previous.actions}});this.value=value;this.draft=clone(value.actions);this.undo=null;this.dirty=false;this.notice=t('home.undone','Previous Home shortcuts restored.');}
   else if(action==='defaults'){const before=clone(this.value.actions),value=await call('/experience/home',{method:'POST',body:{action:'restore_defaults',expected_revision:this.value.revision}});this.value=value;this.draft=clone(value.actions);this.undo={actions:before,revision:value.revision};this.dirty=false;this.conflict=false;this.remote=null;this.notice=t('home.defaults.restored','Default shortcuts restored. Saved scenarios and their settings were not replaced.');}
   else if(action==='dismiss-setup')this.value=await call('/experience/home',{method:'POST',body:{action:'dismiss_setup',expected_revision:this.value.revision}});
   else if(action==='restore-preset'){const preset=await call('/studio/presets/'+encodeURIComponent(id));await call('/studio/presets/'+encodeURIComponent(id)+'/presentation',{method:'POST',body:{action:'restore',expected_revision:preset.revision}});const value=await call('/experience/home');if(this.dirty&&this.value.revision!==value.revision){this.conflict=true;this.remote=value;}else this.value=value;this.notice=t('home.preset.restored','Studio scenario restored. Its saved settings are kept.');}
  }catch(error){if(this.current(sequence,owner)&&!this.client.isSessionLoss?.(error)){this.error=homeShortcutError(error);if(error.code==='home_revision_conflict'){this.conflict=true;this.editing=true;}}}
  finally{if(this.current(sequence,owner)){this.busy=false;this.h.render();}}
 }
 savedList(actions=this.value?.actions||[]){return `<ul class="home-saved-list">${actions.map(a=>`<li>${e(this.title(a))}</li>`).join('')}</ul>`;}
 pickerView(){const choices=this.choices.filter(c=>this.kind==='all'||c.config.kind===this.kind);return `<section class="home-action-picker" aria-labelledby="home-picker-title"><header><h3 id="home-picker-title">${e(t('home.add','Add action'))}</h3>${button('picker-close',t('home.close','Close picker'))}</header><div class="local-actions">${['chat','run'].filter(id=>!this.draft.some(a=>a.kind==='internal'&&a.id===id)).map(id=>button('select-internal',id==='chat'?t('home.chat','Start a chat'):t('home.run','Run a Function or Agent'),{id})).join('')}</div><p>${e(t('home.picker.help','Choose a saved Studio scenario. Home keeps a shortcut; its settings stay in Studio.'))}</p><div class="local-form"><label for="home-preset-search">${e(t('home.search','Search scenarios'))}<input id="home-preset-search" type="search" data-home-query value="${e(this.query)}"></label>${button('search',t('home.search.button','Search'),{disabled:this.choiceLoading})}<label for="home-preset-kind">${e(t('home.type','Scenario type'))}<select id="home-preset-kind" data-home-kind><option value="all">${e(t('home.all','All types'))}</option>${kinds.map(k=>`<option value="${k}" ${this.kind===k?'selected':''}>${e(kindName(k))}</option>`).join('')}</select></label></div>${this.choiceLoading?`<p role="status">${e(t('home.picker.loading','Loading saved scenarios…'))}</p>`:''}<ul class="home-preset-choices">${choices.map(c=>`<li><div><strong>${e(c.name)}</strong><p>${e(kindName(c.config.kind))}</p></div>${button('select',this.draft.some(a=>a.kind==='preset'&&a.id===c.id)?t('home.added','Already added'):t('home.add','Add action'),{id:c.id,disabled:this.draft.some(a=>a.kind==='preset'&&a.id===c.id)})}</li>`).join('')}</ul>${!choices.length&&!this.choiceLoading?`<p>${e(this.hasMore?t('home.picker.more.matches','No matching type on the loaded pages. Load more scenarios or choose another type.'):t('home.picker.empty','No scenarios match. Change the search or create one in Studio.'))}</p>`:''}${this.hasMore?button('more',t('home.more','Load more'),{disabled:this.choiceLoading}):''}<a href="#studio/presets/new">${e(t('home.create','Create Studio scenario'))}</a></section>`;}
 page(){
  const v=this.value;if(!v)return `<section class="local-card home-actions"><h2>${e(t('home.actions','Quick actions'))}</h2><p role="${this.error?'alert':'status'}">${e(this.error||t('home.loading','Loading Home shortcuts…'))}</p>${this.error?button('reload',t('home.retry','Reload Home')):''}</section>`;
  const actions=this.editing?this.draft:v.actions;
  return `<fieldset class="home-actions-controls" ${this.busy?'disabled aria-busy="true"':''}>${this.h.setupIncomplete?.()&&!v.setup_hint_hidden?`<aside class="local-card home-setup-hint" aria-label="${e(t('home.setup.hint','Setup reminder'))}"><p>${e(t('home.setup.help','Finish setup when you are ready. Your Home actions remain available.'))}</p><div class="local-actions"><button class="button secondary" data-setup="open">${e(t('home.setup.finish','Finish setup'))}</button>${button('dismiss-setup',t('home.setup.dismiss','Dismiss reminder'),{disabled:this.busy})}</div></aside>`:''}<section class="local-card home-actions" aria-labelledby="home-actions-title"><header><h2 id="home-actions-title">${e(this.editing?t('home.customize','Customize Home'):t('home.actions','Quick actions'))}</h2>${!this.editing?button('customize',t('home.customize','Customize Home')):''}</header>${this.error?`<p class="local-message local-error" role="alert">${e(this.error)}</p>`:''}${this.notice?`<p role="status" aria-live="polite">${e(this.notice)}</p>`:''}${this.conflict?`<p>${e(t('home.conflict.help','Nothing was overwritten. Reload the saved list to compare; your local list will stay here.'))}</p>${button('reload',t('home.reload.saved','Reload saved list'),{disabled:this.loading})}`:''}${this.remote?`<details open><summary>${e(t('home.current.saved','Current saved Home'))}</summary>${this.savedList(this.remote.actions)}${button('use-saved',t('home.use.saved','Use saved list instead'))}</details>`:''}${this.editing?`<p>${e(t('home.edit.help','Rename shortcuts or use Move up / Move down. Alt+↑ / Alt+↓ also moves the focused shortcut. Editing a shortcut does not edit its Studio scenario.'))}</p><ol class="home-actions-editor">${actions.map((a,index)=>{const id=key(a);return `<li data-home-row="${e(id)}" data-render-key="home-edit-${e(id)}"><label for="home-name-${e(a.id)}">${e(t('home.shortcut.name','Shortcut name'))}<input id="home-name-${e(a.id)}" data-home-name="${e(id)}" value="${e(a.name||'')}" placeholder="${e(this.item(a).title)}"></label><p>${e(this.item(a).title)}${a.kind==='preset'?' · '+e(kindName(this.item(a).preset_kind)):a.kind==='process'?' · '+e(kindName('process'))+' · '+e(t('home.version','Version'))+' '+e(a.version):''}</p><div class="local-actions">${button('up',t('home.up','Move up'),{id,disabled:index===0,extra:`aria-label="${e(t('home.up','Move up')+' '+this.title(a))}"`})}${button('down',t('home.down','Move down'),{id,disabled:index===actions.length-1,extra:`aria-label="${e(t('home.down','Move down')+' '+this.title(a))}"`})}${button('remove',t('home.remove','Remove shortcut'),{id,extra:`aria-label="${e(t('home.remove.name','Remove {name} from Home',{name:this.title(a)}))}"`})}${a.kind==='preset'?`<a href="#studio/presets/edit/${encodeURIComponent(a.id)}">${e(t('home.edit.scenario','Edit scenario'))}</a>`:''}</div></li>`;}).join('')}</ol><div class="local-actions">${button('add',t('home.add','Add action'))}${button('save',t('home.save','Save Home'),{disabled:this.busy||!this.dirty||this.conflict})}${button('cancel',t('home.cancel','Cancel changes'),{disabled:this.busy})}${this.localUndo?button('undo-local',t('home.undo.remove','Undo removal')):''}</div>`:`<div class="home-action-grid">${actions.map(a=>{const item=this.item(a),href=target(a);return `<article class="home-action-card ${a.kind==='preset'&&item.status==='ready'?'has-edit':''}" data-render-key="home-action-${e(key(a))}">${item.status==='ready'&&href?`<a class="home-action-link" href="${e(href)}" data-shortcut="${a.kind==='internal'?e(a.id):e(a.kind)}">${this.shortcut(a)}</a>`:`<strong>${e(this.title(a))}</strong><p>${e(item.status==='archived'?t('home.archived','Studio scenario is archived'):t('home.missing','Studio scenario is unavailable'))}</p>`}${a.kind==='preset'?`<div class="local-actions">${item.status==='ready'?`<a class="home-action-edit" href="#studio/presets/edit/${encodeURIComponent(a.id)}" aria-label="${e(t('home.edit.name','Edit {name}',{name:this.title(a)}))}" title="${e(t('home.edit.name','Edit {name}',{name:this.title(a)}))}">${icon('edit')}</a>`:item.status==='archived'?button('restore-preset',t('home.restore.preset','Restore scenario'),{id:a.id,disabled:this.busy}):'<a href="#studio">'+e(t('home.open.studio','Open Studio'))+'</a>'}${item.status!=='ready'?button('remove',t('home.remove','Remove shortcut'),{id:key(a),disabled:this.busy,extra:`aria-label="${e(t('home.remove.name','Remove {name} from Home',{name:this.title(a)}))}"`}):''}</div>`:''}</article>`;}).join('')}</div>`}${!actions.length?`<p>${e(t('home.empty','Home has no shortcuts. Your Studio scenarios and results are still available.'))}</p><div class="local-actions">${button('add',t('home.add','Add action'))}${button('defaults',t('home.defaults','Restore defaults'),{disabled:this.busy})}</div>`:''}${this.picker?this.pickerView():''}${this.undo?button('undo',t('home.undo','Undo Home change'),{disabled:this.busy||this.conflict}):''}${this.editing&&actions.length?button('defaults',t('home.defaults','Restore defaults'),{disabled:this.busy}):''}</section></fieldset>`;
 }
}
