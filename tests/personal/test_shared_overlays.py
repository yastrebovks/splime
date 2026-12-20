from .test_chat_ui2 import js


def test_modal_focus_trap_cycles_both_edges_and_handles_empty_modal():
    js('''const {trapFocus}=await import(ROOT_URI+'/popups.js');
const doc={activeElement:null},controls=[0,1,2].map(id=>({id,closest:()=>null,getClientRects:()=>[1],focus(){doc.activeElement=this;}}));
const panel={ownerDocument:doc,querySelectorAll:()=>controls,focus(){doc.activeElement=this;}};
const key=shiftKey=>({key:'Tab',shiftKey,preventDefault(){this.prevented=true;}});
doc.activeElement=controls[2];let ev=key(false);trapFocus(ev,panel);if(!ev.prevented||doc.activeElement!==controls[0])throw Error('Tab escaped modal');
doc.activeElement=controls[0];ev=key(true);trapFocus(ev,panel);if(!ev.prevented||doc.activeElement!==controls[2])throw Error('Shift+Tab escaped modal');
doc.activeElement=controls[1];ev=key(false);trapFocus(ev,panel);if(ev.prevented)throw Error('Native interior Tab was replaced');
controls.length=0;ev=key(false);trapFocus(ev,panel);if(!ev.prevented||doc.activeElement!==panel)throw Error('Empty modal released focus');''')


def test_popup_geometry_uses_visible_viewport_flips_and_bounds_offscreen_anchors():
    js('''const {PopupController}=await import(ROOT_URI+'/popups.js');
const view={innerWidth:1440,innerHeight:900,visualViewport:{offsetLeft:0,offsetTop:40,width:375,height:400,addEventListener(){},removeEventListener(){}},addEventListener(){},removeEventListener(){}};
const doc={defaultView:view,addEventListener(){},removeEventListener(){},querySelectorAll:()=>[]};const controller=new PopupController(doc),values=new Map();
let anchor={right:370,top:400,bottom:444};const menu={isConnected:true,open:true,querySelector:()=>({getBoundingClientRect:()=>anchor})};
const panel={style:{setProperty:(k,v)=>values.set(k,v)},getBoundingClientRect:()=>({width:Math.min(280,parseFloat(values.get('--popup-width'))),height:Math.min(600,parseFloat(values.get('--popup-height')))})};controller.positioned.set(menu,panel);controller.positionOpen();
let left=parseFloat(values.get('--popup-left')),top=parseFloat(values.get('--popup-top')),height=parseFloat(values.get('--popup-height'));
if(left<12||left+280>363||top<52||top+height>428||top>=anchor.top)throw Error('Menu did not flip inside the keyboard-sized viewport');
anchor={right:800,top:-1000,bottom:-956};controller.positionOpen();height=parseFloat(values.get('--popup-height'));top=parseFloat(values.get('--popup-top'));
if(height>376||top<52||top+height>428)throw Error('Offscreen anchor expanded popup beyond viewport');''')


def test_menu_top_layer_keeps_its_dom_and_geometry_listeners_stop_on_close():
    js('''const {PopupController}=await import(ROOT_URI+'/popups.js');
const attached=new Set(),view={innerWidth:375,innerHeight:700,addEventListener:(k,v)=>attached.add(k),removeEventListener:k=>attached.delete(k)};
const attrs=new Map(),styles=new Map();let open=false,triggerFocus=0;
const trigger={setAttribute(){},focus(){triggerFocus++;},getBoundingClientRect:()=>({right:350,top:100,bottom:144})};
const panel={style:{setProperty:(k,v)=>styles.set(k,v),removeProperty:k=>styles.delete(k)},setAttribute:(k,v)=>attrs.set(k,v),removeAttribute:k=>attrs.delete(k),querySelector:()=>null,querySelectorAll:()=>[],getBoundingClientRect:()=>({width:200,height:120}),showPopover(){open=true;},hidePopover(){open=false;},matches:()=>open};
const menu={isConnected:true,open:true,querySelector:s=>s==='summary'?trigger:panel};
const doc={defaultView:view,addEventListener(){},removeEventListener(){},querySelectorAll:s=>s==='details[data-popup]'?[menu]:s==='details[data-popup][open]'?(menu.open?[menu]:[]):[]};
const controller=new PopupController(doc);controller.sync();if(!open||!attrs.has('popover')||controller.positioned.get(menu)!==panel||!attached.has('resize'))throw Error('Menu failed to enter top layer on the original node');
attrs.clear();styles.clear();open=false;controller.sync();if(!open||!attrs.has('popover')||!attrs.has('data-popup-positioned')||!styles.has('--popup-left'))throw Error('Status reconciliation stranded the open menu outside its top layer');
controller.closeMenu(menu);if(open||menu.open||attrs.has('popover')||controller.positioned.size||attached.has('resize')||triggerFocus!==1)throw Error('Closed menu retained geometry work or lost focus');''')


def test_popup_without_popover_uses_bounded_geometry_and_never_hijacks_form_arrows():
    js('''const {PopupController}=await import(ROOT_URI+'/popups.js');
const values=new Map(),panel={style:{setProperty:(k,v)=>values.set(k,v),removeProperty:k=>values.delete(k)},setAttribute(){},removeAttribute(){},querySelector:()=>({}),querySelectorAll:()=>[],getBoundingClientRect:()=>({width:250,height:200})};
const trigger={setAttribute(){},getBoundingClientRect:()=>({right:350,top:600,bottom:644})},menu={isConnected:true,open:true,querySelector:s=>s==='summary'?trigger:panel,querySelectorAll:()=>[]};
const doc={defaultView:{innerWidth:375,innerHeight:667,addEventListener(){},removeEventListener(){}},addEventListener(){},removeEventListener(){},querySelectorAll:s=>s.startsWith('details')?[menu]:[]};
const controller=new PopupController(doc);controller.sync();if(!values.has('--popup-left')||parseFloat(values.get('--popup-top'))>=600)throw Error('Fallback was not viewport positioned');
const event={key:'ArrowDown',target:{matches:()=>true},preventDefault(){throw Error('Native form arrow hijacked');}};controller.keydown(event);''')


def test_palette_focus_cycles_and_route_close_restores_background():
    js('''const {CommandPalette}=await import(ROOT_URI+'/command-palette.js');
const doc={activeElement:null},controls=[0,1].map(id=>({id,closest:()=>null,getClientRects:()=>[1],focus(){doc.activeElement=this;}})),panel={querySelectorAll:()=>controls};globalThis.document=doc;
const palette=new CommandPalette({});let removed=0,restored=0,routeRemoved=0;globalThis.window={removeEventListener:()=>routeRemoved++};
palette.node={querySelector:()=>panel,remove(){removed++;}};palette.app={inert:true};palette.wasInert=false;palette.previous={isConnected:true,focus(){restored++;}};
for(const [active,shift,expected] of [[controls[1],false,controls[0]],[controls[0],true,controls[1]]]){doc.activeElement=active;let prevented=false;palette.key({key:'Tab',shiftKey:shift,preventDefault(){prevented=true;}});if(!prevented||doc.activeElement!==expected)throw Error('Palette Tab escaped');}
palette.close();palette.close();if(removed!==1||restored!==1||routeRemoved!==1||palette.app.inert)throw Error('Palette close was not idempotent or left background inert');''')


def test_palette_failed_or_late_search_never_opens_stale_results():
    js('''const {CommandPalette}=await import(ROOT_URI+'/command-palette.js');
const status={},list={innerHTML:'',setAttribute(){}},input={value:'current',setAttribute(){},removeAttribute(){}};
const palette=new CommandPalette({call:async()=>{throw Error('offline');},isSessionLoss:()=>false});palette.input=input;palette.results=[{id:'old',title:'Old',kind:'task'}];palette.node={querySelector:s=>s==='[role=status]'?status:list};
await palette.search();if(palette.results.length||list.innerHTML||!status.textContent.includes('could not be loaded'))throw Error('Old results remained actionable after failure');
let reply;palette.client.call=()=>new Promise(resolve=>reply=resolve);const pending=palette.search();palette.sequence++;palette.node=null;reply({results:[{id:'late'}]});await pending;if(palette.results.length)throw Error('Closed palette accepted late search');''')


def test_owner_dialog_escape_only_cancels_and_restores_original_focus_and_inert():
    js('''const {ownerDialog}=await import(ROOT_URI+'/dialog.js');
let removed=0,focus=0,hashRemoved=0;const handlers={},previous={isConnected:true,focus(){focus++;}},app={inert:false};
const control={focus(){},closest:()=>null,getClientRects:()=>[1]},panel={ownerDocument:null,querySelectorAll:()=>[control]},root={querySelector:s=>s==='[role=dialog]'?panel:null,querySelectorAll:()=>[control],addEventListener:(k,v)=>handlers[k]=v,remove(){removed++;}};
globalThis.document={activeElement:previous,createElement:()=>root,getElementById:()=>app,body:{append(){}}};panel.ownerDocument=document;globalThis.window={addEventListener(){},removeEventListener(){hashRemoved++;}};
const result=ownerDialog({title:'Safe decision',message:'No operation starts by viewing'});if(!app.inert)throw Error('Owner decision background remained active');
let prevented=false;handlers.keydown({key:'Escape',preventDefault(){prevented=true;}});if(await result!==null||!prevented||removed!==1||focus!==1||app.inert||hashRemoved!==1)throw Error('Escape changed data or failed cleanup');''')
