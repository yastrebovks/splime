"""Regression contracts for the local settings and external approval views."""
from .test_chat_ui2 import js


def test_external_secret_belongs_to_the_displayed_destination_only():
    js("""
const {Network}=await import(ROOT_URI+'/network.js');
const controls={};
for(const [key,value] of Object.entries({url:'https://one.invalid/mcp',name:'A',token:'private'}))
  controls[key]={dataset:{networkField:key},value,focus(){this.focused=true}};
globalThis.document={querySelector:()=>null,querySelectorAll:()=>[]};
let calls=[];
const editor=new Network({call:async(url,req)=>{calls.push(req.body);return {revision:2,servers:[]}}},()=>{});
editor.route='mcp';editor.current={revision:1,servers:[]};editor.control=key=>controls[key];
editor.input(controls.token);
if('token' in editor.draft)throw Error('token persisted');
controls.url.value='https://two.invalid/mcp';editor.input(controls.url);
if(controls.token.value)throw Error('token still visible');
await editor.action('add');
if(calls.length!==1||calls[0].token)throw Error('stale token');
controls.token.value='temporary';editor.input(controls.token);
await editor.action('review-remove','a');
if(controls.token.value||editor.tokenTarget!==null)throw Error('stale after another action');
controls.token.value='not-for-three';editor.input(controls.token);
controls.url.value='https://three.invalid/mcp'; // autofill with no input event
await editor.action('add');
if(calls.length!==1||controls.token.value||!controls.token.focused)throw Error('target changed before submit');
controls.token.value='for-three';editor.input(controls.token);
await editor.action('add');
if(calls.length!==2||calls[1].token!=='for-three'||calls[1].url!==controls.url.value||controls.token.value)
  throw Error('explicit consent not respected');
""")


def test_external_review_shows_destination_and_escaped_arguments_once():
    js("""
const {AgentScreen}=await import(ROOT_URI+'/agents.js');
const pending={engine:'mcp',name:'fetch',review:{name:'fetch',destination:'https://example.invalid/mcp'},arguments:{q:'<unsafe>'}};
const run={id:'a',state:'waiting_for_answer',kind:'agent',pending,name:'Agent',model_profile:'model',events:[],usage:{},budgets:{seconds:60},steps:[],trace:[],children:[]};
const html=AgentScreen.prototype.runDetail.call({run,busy:false});
if(!html.includes(pending.review.destination)||html.includes('<unsafe>')||html.split('&lt;unsafe&gt;').length!==2||
 !html.includes('Send once')||html.includes('exact Function call')||html.includes('Allow fetch'))throw Error(html);
""")


def test_resource_quantities_preserve_actual_units():
    js("""
const {resourceDisplay:fmt,resourceQuantity:parse}=await import(ROOT_URI+'/presentation.js');
const gib=2**30;
for(const bytes of [0,1,5,19,1000,gib-1,gib,gib+1,20615843020,Number.MAX_SAFE_INTEGER])
  if(parse(fmt(bytes,gib),gib)!==bytes)throw Error('byte drift '+bytes);
if(fmt(20615843020,gib)!=='19.2'||parse('19,2',gib)!==20615843020||parse('1,001',1000)!==1001)
  throw Error('decimal separator or rounding');
for(const input of ['','  ','-1','1,2.3','1e3','.','0.00000000001'])
  if(Number.isSafeInteger(parse(input,gib)))throw Error('invalid: '+input);
if(Number.isSafeInteger(parse('0.00001',1000))||Number.isSafeInteger(parse('1.5',1)))throw Error('fractional integer');
""")
