from .test_chat_ui2 import js


def test_rerank_has_a_real_route_and_text_inputs_without_media():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {routeInfo13}=await import(ROOT_URI+'/console13.js');
if(routeInfo13('#studio/text.rerank').route!=='studio/text.rerank')throw Error('Missing rerank route');
globalThis.document={visibilityState:'hidden',getElementById:()=>null,querySelector:()=>null};globalThis.location={hash:'#studio/text.rerank'};globalThis.history={replaceState:()=>{}};
let posted;const owner={},s=new TaskWorkspace({call:async(path,options)=>{posted=options.body;return {id:'rank',task:'text.rerank',end_confirmed:false};}},{owner:()=>owner,owns:()=>true,route:()=> 'studio/text.rerank',render:()=>{}});s.selectTask('text.rerank');s.definitions=[{id:'text.rerank',ready_profiles:['reranker'],profile_titles:{reranker:'Rank model'}}];s.input({dataset:{tmOption:'query'},value:'capital',type:'text'});s.input({dataset:{tmDocument:'0'},value:'Bananas'});s.input({dataset:{tmDocument:'1'},value:'Paris is the capital of France.'});
if(s.runDisabled('text.rerank'))throw Error('Rerank incorrectly requires a file');const html=s.executor('text.rerank');if(html.includes('id="studio-files"')||!html.includes('Document 2'))throw Error('Wrong rerank input controls');await s.run(owner);if(posted.input.documents.length!==2||posted.input.query!=='capital'||posted.task!=='text.rerank')throw Error('Wrong rerank request');s.retire();""")


def test_rerank_results_keep_original_document_mapping_and_escape_text():
    js("""const {rerankResult}=await import(ROOT_URI+'/task-rerank-ui.js');const {functionInputSchema,parseArgument}=await import(ROOT_URI+'/inputs.js');
const html=rerankResult({input:{documents:['irrelevant','<script>private</script>']},result:{results:[{index:1,score:.9},{index:0,score:1e-8}]}});
if(html.indexOf('Document 2')>html.indexOf('Document 1')||html.includes('<script>')||!html.includes('1.00e-8'))throw Error('Result mapping or precision lost');
const schema=functionInputSchema({generated_by:{name:'splime-official',recipe_id:'rerank'},input_schema:{properties:{documents:{type:'array',minItems:1,maxItems:64,items:{type:'string',minLength:1,maxLength:8192}}}}});
const docs=parseArgument('one document\\n\\nsecond document',schema.properties.documents);if(docs.length!==2||docs[1]!=='second document')throw Error('Function requires hand-written JSON');""")
