/** Shared keyboard, outside-click and route lifecycle for Personal popups. */
export class PopupController {
 constructor(doc){
  this.doc=doc;this.dialogs=new WeakSet();this.previous=new Map();
  doc.addEventListener('click',event=>this.click(event),true);
  doc.addEventListener('keydown',event=>this.keydown(event));
  doc.addEventListener('toggle',event=>{if(event.target.matches?.('details[data-popup]'))this.sync();},true);
  doc.defaultView?.addEventListener('hashchange',()=>this.closeAll(true));
 }
 menus(){return [...this.doc.querySelectorAll('details[data-popup][open]')];}
 closeMenu(menu,focus=true){menu.open=false;menu.querySelector('summary')?.setAttribute('aria-expanded','false');if(focus)menu.querySelector('summary')?.focus();}
 closeDialog(panel){
  panel.querySelector('[data-popup-close],[data-chat="settings-close"],[data-tm="wizard-close"],[data-setup="close"],[data-decision="no"],[data-action="res-dismiss-confirm"]')?.click();
 }
 closeAll(route=false){this.menus().forEach(menu=>this.closeMenu(menu,false));for(const panel of this.doc.querySelectorAll('[role="dialog"][aria-modal="true"]'))if(!route||panel.id!=='chat-model-settings')this.closeDialog(panel);}
 sync(){
  for(const [panel,trigger] of this.previous)if(!panel.isConnected){this.previous.delete(panel);if(trigger?.isConnected&&(!this.doc.activeElement||this.doc.activeElement===this.doc.body))trigger.focus({preventScroll:true});}
  for(const menu of this.doc.querySelectorAll('details[data-popup]')){
   const trigger=menu.querySelector('summary'),items=[...menu.querySelectorAll('div button,div a[href]')];
   trigger?.setAttribute('aria-haspopup','menu');trigger?.setAttribute('aria-expanded',String(menu.open));
   menu.querySelector('div')?.setAttribute('role','menu');items.forEach(item=>item.setAttribute('role','menuitem'));
  }
  for(const panel of this.doc.querySelectorAll('[role="dialog"][aria-modal="true"]')){
   if(this.dialogs.has(panel))continue;this.dialogs.add(panel);this.previous.set(panel,this.doc.activeElement);
   if(!panel.contains(this.doc.activeElement))(panel.querySelector('[autofocus],input:not(:disabled),button:not(:disabled)')||panel).focus({preventScroll:true});
  }
 }
 click(event){
  for(const menu of this.menus()){
   if(!menu.contains(event.target))this.closeMenu(menu,false);
   else if(event.target.closest('button,a[href]'))this.closeMenu(menu);
  }
  const panel=[...this.doc.querySelectorAll('[role="dialog"][aria-modal="true"]')].at(-1);
  if(panel&&!panel.contains(event.target)&&event.target.matches?.('.personal-modal-backdrop,.task-modal-backdrop,.personal-dialog-backdrop'))this.closeDialog(panel);
 }
 keydown(event){
  if(event.defaultPrevented)return;
  const menu=this.menus().at(-1);
  if(menu){
   const items=[...menu.querySelectorAll('[role="menuitem"]:not(:disabled)')],index=items.indexOf(this.doc.activeElement);
   if(event.key==='Escape'){event.preventDefault();this.closeMenu(menu);return;}
   if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)){
    event.preventDefault();const next=event.key==='Home'?0:event.key==='End'?items.length-1:(index+(event.key==='ArrowDown'?1:-1)+items.length)%items.length;items[next]?.focus();return;
   }
   if(event.key==='Tab')this.closeMenu(menu,false);
  }
  const panel=[...this.doc.querySelectorAll('[role="dialog"][aria-modal="true"]')].at(-1);
  if(!panel)return;
  if(event.key==='Escape'){event.preventDefault();this.closeDialog(panel);return;}
  if(event.key==='Tab'){
   const items=[...panel.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary,a[href],[tabindex="0"]')].filter(n=>n.getClientRects().length),index=items.indexOf(this.doc.activeElement);
   if(event.shiftKey&&index<=0){event.preventDefault();items.at(-1)?.focus();}
   else if(!event.shiftKey&&(index<0||index===items.length-1)){event.preventDefault();items[0]?.focus();}
  }
 }
}
