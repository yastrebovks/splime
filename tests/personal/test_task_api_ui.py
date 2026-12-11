from .test_chat_ui2 import js


def test_api_form_separates_chat_embedding_and_explicit_task_profile_pairs():
    js("""const {ModelAPIScreen}=await import(ROOT_URI+'/model-api.js');let sent;
const owner={},s=new ModelAPIScreen({call:async(path,options)=>{if(path==='/model-api/connections'){sent=options.body;return {id:'new'};}return {}; }},{owner:()=>owner,owns:()=>true,render:()=>{}});
s.models=[{id:'chat',title:'Chat',kind:'chat',ready_tasks:['chat']},{id:'embed',title:'Embedding',kind:'embedding',ready_tasks:['text.embed']},{id:'rank',title:'Reranker',kind:'task',ready_tasks:['text.rerank']}];
let html=s.page();if(!html.includes('name="task-profile:text.rerank" value="rank"')||html.includes('name="profile" value="rank"')||html.includes('name="profile" value="embed"'))throw Error('Operation filters mixed task/embedding/chat authority');
const target={closest:()=>({id:'model-api-create'}),name:'operation',value:'embeddings',checked:true};s.input(target);html=s.page();if(!html.includes('name="profile" value="embed"'))throw Error('Embedding operation has no matching selector');
s.input({...target,name:'task-profile:text.rerank',value:'rank'});if(s.draft.tasks['text.rerank'][0]!=='rank')throw Error('Task selection was not retained');
globalThis.FormData=class{get(k){return {name:'Scoped tasks',expires:'3600',mcp:''}[k];}getAll(k){return k==='task-profile:text.rerank'?['rank']:[];}};s.enter=async()=>{};await s.create({});
if(sent.operations.length||sent.profiles.length||JSON.stringify(sent.tasks)!==JSON.stringify({'text.rerank':['rank']}))throw Error('Task API scope expanded beyond selected pair');""")


def test_semantic_setting_stays_off_and_requires_explicit_ready_selection():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models'};
const s=new TaskWorkspace({},{});s.catalog={profiles:[],semantic_profiles:[{id:'embed',title:'Ready embedding'}]};s.preferences={};let html=s.models();
if(!html.includes('Use the embedding model to improve search')||!html.includes('id="task-semantic" type="checkbox"  disabled'))throw Error('Search is enabled implicitly');
s.preferences={semantic_profile:'embed',semantic_search:true,semantic_allow_load:false};html=s.models();if(!html.includes('value="embed" selected')||!html.includes('id="task-semantic" type="checkbox" checked'))throw Error('Saved explicit search model lost');""")
