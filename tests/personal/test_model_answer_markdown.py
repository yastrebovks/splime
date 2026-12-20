from .test_chat_ui2 import js


def test_vision_answer_uses_the_chat_renderer_and_keeps_the_accepted_result():
    js(r'''import assert from 'node:assert/strict';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {markdown}=await import(ROOT_URI+'/markdown.js');
const text='# Findings\n**Two** images\n\n| Image | Detail |\n| --- | --- |\n| First | Blue |\n\n```python\nprint("<safe>")\n```\n[Reference](https://example.org/notes)\n<script>alert(1)</script>\n[Unsafe](javascript:alert(1))';
const row={id:'accepted',task:'vision.describe',state:'succeeded',end_confirmed:true,result:{text},profile_title:'Accepted model'};const before=JSON.stringify(row);const w=new TaskWorkspace({},{}),html=w.result(row);
assert.ok(html.includes('<div class="chat-markdown">'+markdown(text,{key:'task:accepted:result'})+'</div>'));assert.match(html,/<table>/);assert.match(html,/<strong>Two<\/strong>/);assert.match(html,/data-copy-key="task:accepted:result:code:1"/);assert.doesNotMatch(html,/<script>|href="javascript:/);assert.match(html,/&lt;script&gt;/);assert.equal(JSON.stringify(row),before);w.retire();''')


def test_partial_vision_stream_keeps_safe_markdown_and_never_claims_completion():
    js(r'''import assert from 'node:assert/strict';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {markdown}=await import(ROOT_URI+'/markdown.js');const w=new TaskWorkspace({},{});
for(const text of ['## Partial\n**Still working**','```html\n<img src=x onerror=alert(1)>','[Safe](https://example.org)\n<svg onload=alert(1)>']){const row={id:'stream',task:'vision.describe',state:'running',end_confirmed:false,stream_text:text},before=JSON.stringify(row),html=w.result(row);assert.ok(html.includes('<div class="chat-markdown">'+markdown(text,{key:'task:stream:stream'})+'</div>'));assert.match(html,/Receiving text/);assert.doesNotMatch(html,/<img src=x|<svg onload/);assert.equal(JSON.stringify(row),before);}w.retire();''')


def test_structured_vision_result_is_json_and_does_not_turn_fields_into_prose():
    js(r'''import assert from 'node:assert/strict';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const w=new TaskWorkspace({},{}),row={id:'structured',task:'vision.describe',state:'succeeded',end_confirmed:true,result:{object:{text:'# Literal value',html:'<script>literal</script>',count:2},text:'**Not a prose answer**'}};const before=JSON.stringify(row),html=w.result(row);assert.match(html,/&quot;object&quot;/);assert.match(html,/# Literal value/);assert.doesNotMatch(html,/<h3>Literal value|<script>|<strong>Not a prose answer/);assert.equal(JSON.stringify(row),before);w.retire();''')


def test_model_refusal_and_partial_error_answer_are_kept_as_model_prose():
    js(r'''import assert from 'node:assert/strict';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const w=new TaskWorkspace({},{}),text='## Cannot determine\n**I cannot read the second image reliably.**\nPlease provide a clearer image.';
for(const [state,error]of [['succeeded',null],['partial','The request stopped after this saved partial answer.']]){const row={id:'refusal',task:'vision.describe',state,end_confirmed:true,result:{text},error},before=JSON.stringify(row),html=w.result(row);assert.match(html,/<h4>Cannot determine<\/h4>/);assert.match(html,/<strong>I cannot read the second image reliably\.<\/strong>/);if(error)assert.match(html,/The request stopped after this saved partial answer/);assert.equal(JSON.stringify(row),before);}w.retire();''')


def test_all_ocr_human_text_is_markdown_and_layout_metadata_stays_literal():
    js(r'''import assert from 'node:assert/strict';const {ocrPageText}=await import(ROOT_URI+'/task-transcript.js');const {markdown}=await import(ROOT_URI+'/markdown.js');const page={index:2,text:'# Literal\n**Words**',markdown:'# Recognized\n**Words**\n```txt\n<safe>\n```',blocks:[{text:'**Literal block** <img>',bbox:[1,2,3,4]}]},before=JSON.stringify(page);
assert.equal(ocrPageText(page,'markdown',{key:'task:ocr:page:2'}),'<div class="chat-markdown">'+markdown(page.markdown,{key:'task:ocr:page:2'})+'</div>');assert.match(ocrPageText(page,'text'),/<h3>Literal<\/h3>/);assert.match(ocrPageText(page,'text'),/<strong>Words<\/strong>/);assert.match(ocrPageText(page,'blocks'),/<strong>Literal block<\/strong>/);assert.match(ocrPageText(page,'blocks'),/&lt;img&gt;/);assert.match(ocrPageText(page,'blocks'),/Page pixels/);assert.equal(JSON.stringify(page),before);''')


def test_saved_native_answer_and_previous_attempt_share_markdown_without_rewriting_json():
    js(r'''import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');const {markdown}=await import(ROOT_URI+'/markdown.js');const s=new StudioPresets({client:{},h:{}}),text='## Accepted\n**Answer**\n```txt\nsafe\n```';
s.run={id:'parent',name:'Saved result',state:'succeeded',end_confirmed:true,usage:{tokens:0,calls:1},snapshot:{version:1,config:{kind:'native',task:'vision.describe',budgets:{tokens:1024,calls:2}}},steps:[{state:'succeeded',end_confirmed:true,child_id:'current',result:{text},attempts:[{state:'failed',end_confirmed:true,child_id:'prior',result:{text:'**Earlier partial**'}}]}]};
const before=JSON.stringify(s.run),html=s.runPage();assert.ok(html.includes(markdown(text,{key:'studio:parent:step:0:current'})));assert.match(html,/<strong>Earlier partial<\/strong>/);assert.match(html,/data-copy-key="studio:parent:step:0:current:code:1"/);assert.equal(JSON.stringify(s.run),before);
const structured=s.result({object:{text:'**Literal**'}},{step:{kind:'native',task:'vision.describe'},key:'structured'});assert.match(structured,/&quot;object&quot;/);assert.doesNotMatch(structured,/<strong>Literal/);
const functionText=s.result({text:'**Function answer**'},{step:{kind:'function'},key:'function'});assert.match(functionText,/<strong>Function answer<\/strong>/);const arbitrary=s.result({source:'**Function data**',count:2},{step:{kind:'function'},key:'data'});assert.match(arbitrary,/&quot;source&quot;/);assert.doesNotMatch(arbitrary,/<strong>Function data/);''')


def test_saved_ocr_pages_keep_distinct_code_copy_keys_and_chat_table_rendering():
    js(r'''import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');const s=new StudioPresets({client:{},h:{}}),page=index=>({index,markdown:'| Value |\n| --- |\n| **Found** |\n```txt\npage '+index+'\n```'}),html=s.result({pages:[page(1),page(2)]},{step:{kind:'native',task:'ocr.document'},key:'saved'});assert.equal((html.match(/<table>/g)||[]).length,2);assert.match(html,/saved:page:1:code:1/);assert.match(html,/saved:page:2:code:1/);''')


def test_agent_model_and_returned_prose_events_render_markdown_but_structured_and_owner_data_stay_literal():
    js(r'''import assert from 'node:assert/strict';const {traceStep}=await import(ROOT_URI+'/agent-trace.js');const text='**Model answer**\n```txt\n<safe>\n```';for(const type of ['model','answer']){const event={seq:1,at:0,type,text},before=JSON.stringify(event),html=traceStep(event,'run');assert.match(html,/<strong>Model answer<\/strong>/);assert.match(html,/data-copy-key="agent:run:event:1:text:code:1"/);assert.equal(JSON.stringify(event),before);}
const returned=traceStep({seq:2,at:0,type:'tool_result',tool_view:{content:'**Returned answer** <script>'}},'run');assert.match(returned,/<strong>Returned answer<\/strong>/);assert.doesNotMatch(returned,/<script>/);
for(const event of [{seq:2,at:0,type:'tool_result',tool_view:{content:{data:'**Tool data** <script>'}}},{seq:3,at:0,type:'question_answered',text:'**Owner text** <script>'},{seq:4,at:0,type:'model',structured:true,text:'{"text":"**Structured data**"}'}]){const html=traceStep(event,'run');assert.doesNotMatch(html,/<strong>(Tool data|Owner text|Structured data)<\/strong>|<script>/);assert.match(html,/<p class="agent-step-result local-text">/);}
''')


def test_agent_answer_and_native_quick_test_have_scoped_chat_copy_actions():
    js(r'''import assert from 'node:assert/strict';const {AgentScreen}=await import(ROOT_URI+'/agents.js');const {NativeModelScreen}=await import(ROOT_URI+'/native-models.js');const text='**Answer**\n```txt\ncopy exactly\n```';const a=new AgentScreen({},{});a.run={id:'agent',name:'Agent',state:'succeeded',end_confirmed:true,answer:text,usage:{},budgets:{seconds:120},trace:[],children:[]};assert.match(a.runDetail(),/data-copy-key="agent:agent:answer:code:1"/);a.run.result={text:'**Structured data**'};assert.doesNotMatch(a.runDetail(),/<strong>Structured data<\/strong>/);
const n=new NativeModelScreen({},{});n.selected='model';n.entries=[{id:'model',title:'Model',state:'ready',modern:true,bytes:1,languages:[],license:'MIT',files:[]}];n.generation={id:'quick',profile_id:'model',state:'succeeded',text};const html=n.page();assert.match(html,/<strong>Answer<\/strong>/);assert.match(html,/data-copy-key="native:quick:answer:code:1"/);assert.doesNotMatch(html,/<pre class="local-text" aria-live="polite">/);''')


def test_model_code_copy_uses_the_existing_chat_action_without_model_or_file_calls():
    js(r'''import assert from 'node:assert/strict';const {ChatScreen}=await import(ROOT_URI+'/chat.js');let copied='',renders=0;Object.defineProperty(globalThis,'navigator',{value:{clipboard:{writeText:async text=>{copied=text;}}},configurable:true});const s=new ChatScreen({call(){assert.fail('Copy must not send a model or file request.');}},{owner:()=>1,owns:()=>true,render:()=>{renders++;}});const code='<script>literal</script>\n';await s.action('copy-code',null,{dataset:{copyKey:'task:accepted:result:code:1'},closest:selector=>{assert.equal(selector,'.chat-code');return {querySelector:selector=>{assert.equal(selector,'code');return {textContent:code};}};}});assert.equal(copied,code);assert.equal(renders,1);s.feedback.retire();s.retire();''')
