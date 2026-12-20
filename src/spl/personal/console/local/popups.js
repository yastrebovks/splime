/** Shared keyboard, outside-click and route lifecycle for Personal popups. */
const focusable='button:not(:disabled),input:not(:disabled):not([type="hidden"]),select:not(:disabled),textarea:not(:disabled),summary,a[href],[tabindex="0"]';
export function focusableControls(panel){return [...panel.querySelectorAll(focusable)].filter(node=>!node.closest('[inert],[hidden]')&&node.getClientRects().length);}
export function trapFocus(event,panel,doc=panel.ownerDocument){
 if(event.key!=='Tab')return;
 const items=focusableControls(panel),index=items.indexOf(doc.activeElement);
 if(!items.length){event.preventDefault();panel.focus({preventScroll:true});}
 else if(event.shiftKey&&index<=0){event.preventDefault();items.at(-1).focus();}
 else if(!event.shiftKey&&(index<0||index===items.length-1)){event.preventDefault();items[0].focus();}
}
export function viewportBounds(view){
 const viewport=view.visualViewport;
 return {left:viewport?.offsetLeft||0,top:viewport?.offsetTop||0,width:viewport?.width||view.innerWidth,height:viewport?.height||view.innerHeight};
}
export function overlayChanged(doc=document){doc.dispatchEvent?.(new Event('personal-overlay-change'));}
export class PopupController {
 constructor(doc){
  this.doc=doc;this.dialogs=new WeakSet();this.previous=new Map();this.positioned=new Map();this.geometry=()=>this.positionOpen();
  doc.addEventListener('click',event=>this.click(event),true);
  doc.addEventListener('keydown',event=>this.keydown(event));
  doc.addEventListener('personal-overlay-change',()=>this.sync());
  doc.addEventListener('toggle',event=>{if(event.target.matches?.('details[data-popup]'))this.sync();},true);
  doc.defaultView?.addEventListener('hashchange',()=>this.closeAll(true));
 }
 menus(){return [...this.doc.querySelectorAll('details[data-popup][open], details.personal-nav-more[open]')];}
 panels(){return [...this.doc.querySelectorAll('[role="dialog"][aria-modal="true"]')];}
 closeMenu(menu,focus=true){menu.open=false;this.releaseMenu(menu);if(!menu.matches?.('.personal-nav-more'))menu.querySelector('summary')?.setAttribute('aria-expanded','false');if(focus)menu.querySelector('summary')?.focus();this.watchGeometry();}
 releaseMenu(menu){
  const panel=this.positioned.get(menu);if(!panel)return;
  if(typeof panel.hidePopover==='function'&&panel.matches(':popover-open'))panel.hidePopover();
  panel.removeAttribute('popover');panel.removeAttribute('data-popup-positioned');
  for(const name of ['--popup-left','--popup-top','--popup-width','--popup-height'])panel.style.removeProperty(name);
  this.positioned.delete(menu);
 }
 closeDialog(panel){
  const close=panel.querySelector('[data-popup-close],[data-palette-close],[data-chat="settings-close"],[data-tm="wizard-close"],[data-setup="close"],[data-decision="no"],[data-action="res-dismiss-confirm"]');
  close?.click();this.watchGeometry();return Boolean(close);
 }
 closeAll(route=false){this.menus().forEach(menu=>this.closeMenu(menu,false));for(const panel of this.panels())if(!route||panel.id!=='chat-model-settings')this.closeDialog(panel);}
 watchGeometry(){
  const needed=this.positioned.size>0||this.panels().length>0;if(needed===this.watching)return;
  this.watching=needed;const view=this.doc.defaultView,method=needed?'addEventListener':'removeEventListener';
  view?.[method]('resize',this.geometry);this.doc[method]('scroll',this.geometry,true);
  view?.visualViewport?.[method]('resize',this.geometry);view?.visualViewport?.[method]('scroll',this.geometry);
 }
 positionOpen(){
  const view=this.doc.defaultView;if(!view)return;const bounds=viewportBounds(view);
  for(const panel of this.panels()){
   panel.style.setProperty('--overlay-viewport-height',bounds.height+'px');panel.style.setProperty('--overlay-viewport-top',bounds.top+'px');
  }
  for(const [menu,panel] of this.positioned){
   if(!menu.isConnected||!menu.open){this.releaseMenu(menu);continue;}
   const anchor=menu.querySelector('summary')?.getBoundingClientRect();if(!anchor)continue;
   const inset=12,gap=6,width=Math.max(0,bounds.width-inset*2);
   panel.style.setProperty('--popup-width',width+'px');
   const room=Math.max(0,bounds.height-inset*2),below=Math.max(0,Math.min(room,bounds.top+bounds.height-inset-anchor.bottom-gap)),above=Math.max(0,Math.min(room,anchor.top-bounds.top-inset-gap));
   panel.style.setProperty('--popup-height',Math.max(0,Math.max(below,above))+'px');
   const rect=panel.getBoundingClientRect(),left=Math.max(bounds.left+inset,Math.min(anchor.right-rect.width,bounds.left+bounds.width-inset-rect.width));
   const top=rect.height<=below||below>=above?anchor.bottom+gap:anchor.top-gap-rect.height;
   panel.style.setProperty('--popup-left',left+'px');panel.style.setProperty('--popup-top',Math.max(bounds.top+inset,top)+'px');
  }
  this.watchGeometry();
 }
 sync(){
  for(const [panel,trigger] of this.previous)if(!panel.isConnected){this.previous.delete(panel);if(trigger?.isConnected&&(!this.doc.activeElement||this.doc.activeElement===this.doc.body))trigger.focus({preventScroll:true});}
  for(const [menu] of this.positioned)if(!menu.isConnected||!menu.open)this.releaseMenu(menu);
  for(const menu of this.doc.querySelectorAll('details[data-popup]')){
   const trigger=menu.querySelector('summary'),panel=menu.querySelector(':scope > div');if(!panel)continue;
   const formMenu=Boolean(panel.querySelector('input,select,textarea')),items=[...panel.querySelectorAll('button,a[href]')];
   trigger?.setAttribute('aria-haspopup',formMenu?'true':'menu');trigger?.setAttribute('aria-expanded',String(menu.open));
   panel.setAttribute('role',formMenu?'group':'menu');items.forEach(item=>formMenu?item.removeAttribute('role'):item.setAttribute('role','menuitem'));
   if(menu.open){
    // Reconciliation removes derived attributes; the open controller restores its top layer.
    panel.setAttribute('data-popup-positioned','');this.positioned.set(menu,panel);
    if(typeof panel.showPopover==='function'){panel.setAttribute('popover','manual');if(!panel.matches(':popover-open'))panel.showPopover();}
   }
  }
  for(const panel of this.panels()){
   if(this.dialogs.has(panel))continue;this.dialogs.add(panel);this.previous.set(panel,this.doc.activeElement);
   // A body-level modal must not sit behind a previously opened native top-layer menu.
   for(const menu of this.menus())if(!panel.contains(menu))this.closeMenu(menu,false);
   if(!panel.hasAttribute('tabindex'))panel.setAttribute('tabindex','-1');
   if(!panel.contains(this.doc.activeElement))(panel.querySelector('[autofocus]')||focusableControls(panel)[0]||panel).focus({preventScroll:true});
  }
  this.positionOpen();this.watchGeometry();
 }
 click(event){
  for(const menu of this.menus()){
   if(!menu.contains(event.target))this.closeMenu(menu,false);
   else if(event.target.closest('button,a[href]'))this.closeMenu(menu);
  }
  const panel=this.panels().at(-1);
  if(panel&&!panel.contains(event.target)&&event.target.matches?.('.personal-modal-backdrop,.task-modal-backdrop,.personal-dialog-backdrop'))this.closeDialog(panel);
 }
 keydown(event){
  if(event.defaultPrevented)return;
  const panel=this.panels().at(-1),menu=this.menus().at(-1);
  if(menu&&(!panel||panel.contains(menu))){
   const items=[...menu.querySelectorAll('[role="menuitem"]:not(:disabled)')],index=items.indexOf(this.doc.activeElement);
   if(event.key==='Escape'){event.preventDefault();this.closeMenu(menu);return;}
   if(items.length&&['ArrowDown','ArrowUp','Home','End'].includes(event.key)&&!event.target.matches?.('input,select,textarea,[contenteditable]')){
    event.preventDefault();const next=event.key==='Home'?0:event.key==='End'?items.length-1:(index+(event.key==='ArrowDown'?1:-1)+items.length)%items.length;items[next]?.focus();return;
   }
   if(event.key==='Tab'){
    const content=menu.querySelector(':scope > div');
    // The navigation disclosure is a list of links, not an ARIA menu.
    // Tab reaches all links, and leaving the disclosure closes it.
    const controls=menu.matches('.personal-nav-more')?focusableControls(menu):content?.getAttribute('role')==='group'?focusableControls(content):[];
    const at=controls.indexOf(this.doc.activeElement);
    if(!controls.length||at<0||(event.shiftKey?at===0:at===controls.length-1))this.closeMenu(menu,false);
    else if(menu.matches('.personal-nav-more')&&!event.altKey&&!event.ctrlKey&&!event.metaKey){
     // Some WebKit configurations skip anchors when tabbing. Keep the
     // disclosure navigable, leaving native traversal at both boundaries.
     event.preventDefault();controls[at+(event.shiftKey?-1:1)].focus();
    }
   }
  }
  if(!panel)return;
  if(event.key==='Escape'){if(this.closeDialog(panel))event.preventDefault();return;}
  trapFocus(event,panel,this.doc);
 }
}
