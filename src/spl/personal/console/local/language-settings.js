import {escapeText as e} from './client.js';
import {filePicker} from './file-picker.js';
import {setInterfaceLanguage,ui} from './ui-copy.js';

const path='/experience/languages';
const invalid='Choose a valid Personal language pack.';
const builtins={en:'English',ru:'Русский'};
function languageName(code){
 if(Object.hasOwn(builtins,code))return builtins[code];
 try{return new Intl.DisplayNames([code],{type:'language'}).of(code);}
 catch{return code;}
}

export class LanguageSettings {
 constructor(client,render){
  this.client=client;
  this.render=render;
  this.sequence=0;
  this.reset();
 }
 reset(){
  this.sequence++;
  this.selected='en';
  this.installed=[];
  this.busy=this.unavailable=this.open=false;
  this.restored=false;
  this.error=this.notice='';
  this.pack=null;
  setInterfaceLanguage('en');
 }
 apply(snapshot){
  const {selected,installed,strings}=snapshot;
  if(!Array.isArray(installed)||!['en','ru',...installed].includes(selected)||!strings)throw new Error('Invalid language settings');
  this.selected=selected;
  this.installed=installed;
  setInterfaceLanguage(selected,strings);
 }
 async restore(){
  if(this.restored||this.busy)return;
  const seq=++this.sequence;
  try{
   const snapshot=await this.client.call(path,{timeoutMs:3000});
   if(seq!==this.sequence)return;
   this.apply(snapshot);
   this.unavailable=false;
   this.restored=true;
  }catch{
   // A failed preference read must never prevent access to the workspace.
   if(seq===this.sequence)this.unavailable=true;
  }
 }
 async save(change){
  if(this.busy)return;
  const seq=++this.sequence;
  const install=!!change.install;
  this.busy=true;
  this.error=this.notice='';
  this.render();
  try{
   const snapshot=await this.client.call(path,{method:'POST',body:change});
   if(seq!==this.sequence)return;
   this.apply(snapshot);
   this.notice='Language saved';
   this.pack=null;
   this.open=false;
   const picker=document.getElementById('interface-pack');
   if(picker)picker.value='';
   const details=document.getElementById('language-import');
   if(details)details.open=false;
  }catch(error){
   if(seq===this.sequence)this.error=error.code==='invalid_language_pack'?invalid:'Could not save the language. Try again.';
  }finally{
   if(seq===this.sequence){
    this.busy=false;
    this.render();
    const select=document.getElementById('interface-language');
    if(select){
     select.value=this.selected;
     if((!install||!this.error)&&document.activeElement===document.body)select.focus({preventScroll:true});
    }
   }
  }
 }
 async preview(file){
  if(this.busy||!file)return;
  const seq=++this.sequence;
  this.open=true;
  this.pack=null;
  this.error=this.notice='';
  try{
   if(file.size>384*1024)throw new Error(invalid);
   const pack=JSON.parse(await file.text());
   if(seq!==this.sequence)return;
   if(pack?.version!==1||typeof pack.locale!=='string'||!/^[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-[A-Z]{2}|-[0-9]{3})?$/.test(pack.locale)
     ||/^(en|ru|und|zxx)(-|$)/.test(pack.locale)||!pack.strings||typeof pack.strings!=='object'||Array.isArray(pack.strings)||!Object.keys(pack.strings).length)throw new Error(invalid);
   this.pack=pack;
  }catch{
   if(seq!==this.sequence)return;
   this.error=invalid;
  }
  this.render();
 }
 view(){
  const disabled=this.busy?'disabled':'';
  const pack=this.pack;
  const options=['en','ru',...this.installed].map(code=>`<option value="${e(code)}" lang="${e(code)}" ${code===this.selected?'selected':''}>${e(languageName(code))}</option>`).join('');
  const title=ui('Interface language');
  const alert=this.unavailable?'Could not load language settings.':this.error;
  return `<section class="local-card language-settings" aria-labelledby="language-title" data-render-key="ui-language">
   <div class="language-choice"><div><h2 id="language-title"><label for="interface-language">${e(title)}</label></h2>
    <p id="language-hint" class="local-muted">${e(ui('Applies to this Personal home. Chat replies follow the conversation language.'))}</p></div>
   ${this.unavailable?`<button type="button" class="button secondary" id="retry-languages">${e(ui('Retry'))}</button>`:`<select id="interface-language" aria-describedby="language-hint" ${disabled}>${options}</select>`}</div>
   ${this.unavailable?'':`<details id="language-import" ${this.open?'open':''}><summary>${e(ui('Add a language'))}</summary>
    <p class="local-muted">${e(ui('Use a trusted JSON pack up to 384 KB. Missing translations appear in English.'))}</p>
    <div class="local-actions">${filePicker(`id="interface-pack" accept=".json,application/json" aria-label="${e(ui('Language pack'))}" ${disabled}`)}
    ${pack?`<button id="install-language" type="button" class="button" ${disabled}>${e(ui(this.installed.includes(pack.locale)?'Replace and use':'Install and use'))} · ${e(languageName(pack.locale))} (${e(pack.locale)})</button>`:''}</div></details>`}
   ${alert?`<p role="alert" class="local-error">${e(ui(alert))}</p>`:''}
   <span role="status" class="language-status local-muted">${e(ui(this.busy?'Saving…':this.notice))}</span>
  </section>`;
 }
}
