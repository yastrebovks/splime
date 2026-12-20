from .test_chat_ui2 import js


def test_successive_model_steps_keep_visible_text_and_generation_identity():
    js(r'''import assert from 'node:assert/strict';
const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const first={id:'g-one',generation_id:'g-one',model_step:1,seq:1,state:'generating',active:true,request_end_confirmed:false,text:'**First plan**',reasoning:''};
const m={id:'message',agent_run_id:'run',state:'running',end_confirmed:false,agent_phase:'model',content:'',trace:[],model_responses:[first]};
const stages=[structuredClone(m)];
m.agent_phase='tools';m.model_responses[0]={...first,state:'succeeded',active:false,request_end_confirmed:true,tool_calls:[{name:'calculate'}]};m.trace=[{type:'model',seq:1,generation_id:'g-one',text:'**First plan**'},{type:'tool_start',seq:2,name:'calculate'}];stages.push(structuredClone(m));
m.agent_phase='model';m.trace.push({type:'tool_result',seq:3,name:'calculate',tool_view:{content:{value:4},is_error:false}});m.model_responses.push({id:'g-two',generation_id:'g-two',model_step:2,seq:4,state:'loading',active:true,request_end_confirmed:false,text:'',reasoning:''});stages.push(structuredClone(m));
m.model_responses[1].text='**Second answer**';m.model_responses[1].state='failed';m.model_responses[1].active=false;m.model_responses[1].request_end_confirmed=true;m.model_responses[1].error='Connection failed';m.state='failed';m.end_confirmed=true;m.error='Connection failed';stages.push(structuredClone(m));
for(const stage of stages){const before=JSON.stringify(stage),view=agentResponseProgress(stage,{key:'chat:c:message'});assert.match(view.html,/<strong>First plan<\/strong>/);assert.match(view.html,/data-render-key="chat:c:message:response:g-one"/);assert.equal(JSON.stringify(stage),before);assert.match(view.html,/class="agent-model-response local-card"/);assert.ok(!view.html.includes('<details')||view.html.indexOf('<strong>First plan</strong>')<view.html.indexOf('<details'),'Model prose must be visible before optional details');}
const html=agentResponseProgress(stages.at(-1),{key:'chat:c:message'}).html;
assert.ok(html.indexOf('First plan')<html.indexOf('Function call · calculate'));assert.ok(html.indexOf('Function completed · calculate')<html.indexOf('Second answer'));assert.match(html,/chat-service-error/);assert.match(html,/Connection failed/);assert.equal((html.match(/data-render-key="chat:c:message:response:g-one"/g)||[]).length,1);''')


def test_full_response_markdown_is_safe_and_code_copy_keys_are_generation_scoped():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const text='# Result\n| Item | Value |\n| --- | --- |\n| **Safe** | 4 |\n```html\n<script>literal</script>\n```\n<script>alert(1)</script>\n'+('word '.repeat(1900))+'LAST RESPONSE BYTE';
const m={agent_run_id:'run',state:'succeeded',end_confirmed:true,content:text,model_responses:[{generation_id:'one',model_step:1,state:'succeeded',request_end_confirmed:true,text,reasoning:'**Reasoning**\n```txt\none\n```'},{generation_id:'two',model_step:2,state:'succeeded',request_end_confirmed:true,text:'```txt\ntwo\n```'}],trace:[]};
const html=agentResponseProgress(m,{key:'agent:run'}).html;assert.match(html,/LAST RESPONSE BYTE/);assert.match(html,/<table>/);assert.match(html,/<strong>Safe<\/strong>/);assert.match(html,/&lt;script&gt;/);assert.doesNotMatch(html,/<script>/);assert.match(html,/data-copy-key="agent:run:response:one:text:code:1"/);assert.match(html,/data-copy-key="agent:run:response:one:reasoning:code:1"/);assert.match(html,/data-copy-key="agent:run:response:two:text:code:1"/);''')


def test_final_answer_is_not_duplicated_in_chat_and_prior_steps_remain_visible():
    js(r'''import assert from 'node:assert/strict';const {messageView}=await import(ROOT_URI+'/chat-message-view.js');const {markdown}=await import(ROOT_URI+'/markdown.js');
const m={id:'message',role:'assistant',agent_run_id:'run',request_id:'run',state:'succeeded',end_confirmed:true,content:'**Final result**',reasoning:'Saved final reasoning',trace:[{type:'model',seq:1,generation_id:'first',text:'**Earlier plan**'},{type:'tool_start',seq:2,name:'calculate'},{type:'tool_result',seq:3,name:'calculate',tool_view:{is_error:false}},{type:'model',seq:4,generation_id:'last',text:'**Final result**'}],model_responses:[{generation_id:'first',model_step:1,seq:1,state:'succeeded',request_end_confirmed:true,text:'**Earlier plan**',tool_calls:[{name:'calculate'}]},{generation_id:'last',model_step:2,seq:4,state:'succeeded',request_end_confirmed:true,text:'**Final result**',reasoning:'Saved final reasoning'}]};
const c={id:'chat',agent_id:'agent',agent_name:'My Agent',messages:[m],active:null};const html=messageView(m,c,{markdown}),flow=html.slice(0,html.indexOf('<details class="chat-turn"'));
assert.equal((flow.match(/<strong>Final result<\/strong>/g)||[]).length,1);assert.equal((flow.match(/Saved final reasoning/g)||[]).length,1);assert.equal((flow.match(/<strong>Earlier plan<\/strong>/g)||[]).length,1);assert.ok(flow.indexOf('Earlier plan')<flow.indexOf('Final result'));assert.match(flow,/Final response/);assert.match(flow,/<h3>My Agent<\/h3>/);assert.match(html,/data-chat="copy"/);assert.match(html,/data-chat="message-details"/);''')


def test_error_cancel_and_unconfirmed_end_never_replace_saved_model_text():
    js(r'''import assert from 'node:assert/strict';const {messageView}=await import(ROOT_URI+'/chat-message-view.js');const {markdown}=await import(ROOT_URI+'/markdown.js');
for(const state of ['failed','cancelled','unknown']){const m={id:'m',role:'assistant',agent_run_id:'run',request_id:'run',state,end_confirmed:state!=='unknown',content:'',error:'Service could not finish',model_responses:[{generation_id:'g',model_step:1,state,request_end_confirmed:state!=='unknown',text:'**Saved model words**',error:'Service could not finish'}],trace:[]};const c={id:'c',agent_id:'agent',agent_name:'Agent',messages:[m],active:state==='unknown'?'run':null};const html=messageView(m,c,{markdown});assert.match(html,/<h3>Agent<\/h3>/);assert.match(html,/<strong>Saved model words<\/strong>/);assert.match(html,/chat-service-(error|warning)/);assert.match(html,/Service could not finish/);assert.doesNotMatch(html,/data-chat="retry"|data-chat="regenerate"|data-chat="continue"/);if(state==='unknown'){assert.match(html,/End not confirmed/);assert.match(html,/data-chat="stop-check"/);}}''')


def test_completed_generation_with_tool_calls_is_not_the_final_agent_answer():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const m={agent_run_id:'r',state:'running',agent_phase:'tools',end_confirmed:false,content:'',model_responses:[{generation_id:'g',model_step:1,state:'succeeded',request_end_confirmed:true,text:'I will calculate.',tool_calls:[{name:'calculate'}]}],trace:[]};let html=agentResponseProgress(m).html;assert.doesNotMatch(html,/Final response|Agent completed/);assert.match(html,/I will calculate/);assert.match(html,/Function call requested/);
m.state='succeeded';m.end_confirmed=true;html=agentResponseProgress(m).html;assert.doesNotMatch(html,/Final response/);''')


def test_legacy_model_trace_is_visible_and_live_identity_does_not_duplicate_it():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const m={agent_run_id:'legacy',state:'running',content:'**Current**',active:{kind:'model',id:'new'},trace:[{type:'model',seq:1,generation_id:'old',model_step:1,state:'succeeded',text:'**Saved legacy**',reasoning:'Saved reasoning'},{type:'tool_start',seq:2,name:'read'},{type:'tool_result',seq:3,name:'read',tool_view:{is_error:false}}]};let view=agentResponseProgress(m,{key:'legacy'});assert.match(view.html,/<strong>Saved legacy<\/strong>/);assert.match(view.html,/<strong>Current<\/strong>/);assert.match(view.html,/response:new/);assert.equal(view.coversContent,true);
m.model_responses=[{generation_id:'old',seq:1,model_step:1,state:'succeeded',request_end_confirmed:true,text:'**Full saved legacy**',reasoning:'Full reasoning'},{generation_id:'new',model_step:2,state:'generating',request_end_confirmed:false,text:'**Current**',active:true}];view=agentResponseProgress(m,{key:'legacy'});assert.equal((view.html.match(/Full saved legacy/g)||[]).length,1);assert.doesNotMatch(view.html,/<strong>Saved legacy<\/strong>/);assert.equal((view.html.match(/response:new"/g)||[]).length,1);
assert.equal(agentResponseProgress({id:'plain',role:'assistant',state:'succeeded',content:'Ordinary Chat',trace:m.trace}).html,'');''')


def test_markers_are_safe_human_status_and_function_draft_is_not_execution():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const m={agent_run_id:'run',state:'failed',model_responses:[],trace:[{type:'tool_start',seq:1,name:'<script>bad</script>',arguments:{secret:'DO NOT DISPLAY RAW ARGUMENTS'}},{type:'invalid_call',seq:2,message:'Invalid <script>call</script>'},{type:'function_draft',seq:3,solution_id:'01a285e8-b037-7000-8000-000000000000',name:'Draft <svg>',source_digest:'DO NOT DISPLAY DIGEST',state:'draft'},{type:'stop',seq:4,message:'Stopped safely'}]};const html=agentResponseProgress(m).html;
assert.match(html,/Function call · &lt;script&gt;bad&lt;\/script&gt;/);assert.match(html,/Tool call needs correction/);assert.match(html,/Function draft created · not executed/);assert.match(html,/href="#function\/01a285e8-b037-7000-8000-000000000000"/);assert.match(html,/class="button secondary"/);assert.doesNotMatch(html,/<script>|<svg>|DO NOT DISPLAY RAW ARGUMENTS|DO NOT DISPLAY DIGEST|Function completed/);assert.match(html,/Stopped safely/);''')


def test_source_presentation_preparation_is_visible_without_implying_execution_or_exposing_source():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const id='01a285e8-b037-7000-8000-000000000000',m={agent_run_id:'r',state:'running',model_responses:[],trace:[{type:'function_source_prepared',seq:1,solution_id:id,source_preparation:{version:1,removed:['markdown_fence','duplicate_xml_tail'],original_bytes:80,prepared_bytes:40},source:'DO NOT DISPLAY SOURCE <script>bad</script>'},{type:'function_draft',seq:2,solution_id:id,name:'Report',state:'draft'}]},before=JSON.stringify(m);
globalThis.fetch=()=>assert.fail('Rendering cannot execute a Function');const html=agentResponseProgress(m).html;
assert.match(html,/class="chat-service-notice chat-service-info agent-progress-marker"/);assert.match(html,/Code formatting prepared for review/);assert.match(html,/Only presentation wrappers were removed; review the saved source before running it\./);assert.ok(html.indexOf('Code formatting prepared for review')<html.indexOf('Function draft created · not executed'));assert.doesNotMatch(html,/DO NOT DISPLAY SOURCE|<script>|markdown_fence|duplicate_xml_tail|Function completed/);assert.equal(JSON.stringify(m),before);''')


def test_structured_responses_keep_json_literal_and_content_only_matches_exact_text():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const m={agent_run_id:'run',state:'succeeded',end_confirmed:true,content:'Different final answer',reasoning:'Different reasoning',trace:[],model_responses:[{generation_id:'g',model_step:1,state:'succeeded',request_end_confirmed:true,text:'{"answer":"**Literal**"}',structured:true,result:{answer:'**Literal**'},reasoning:'**Saved reasoning**'}]};let view=agentResponseProgress(m);assert.match(view.html,/&quot;answer&quot;/);assert.doesNotMatch(view.html,/<strong>Literal<\/strong>/);assert.match(view.html,/<strong>Saved reasoning<\/strong>/);assert.equal(view.coversContent,false);assert.equal(view.coversReasoning,false);
m.content=m.model_responses[0].text;m.reasoning=m.model_responses[0].reasoning;view=agentResponseProgress(m);assert.equal(view.coversContent,true);assert.equal(view.coversReasoning,true);''')


def test_rendering_and_reading_progress_never_send_requests_or_mutate_controller_data():
    js(r'''import assert from 'node:assert/strict';const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');const {messageView}=await import(ROOT_URI+'/chat-message-view.js');const {markdown}=await import(ROOT_URI+'/markdown.js');
globalThis.fetch=()=>assert.fail('Rendering must not dispatch a request');const m={id:'m',role:'assistant',agent_run_id:'r',state:'running',end_confirmed:false,agent_phase:'model',content:'',model_responses:[{generation_id:'g',model_step:1,state:'generating',request_end_confirmed:false,active:true,text:'Visible intermediate'}],trace:[],usage:{steps:1},budgets:{steps:8}};const c={id:'c',agent_id:'a',agent_name:'Agent',messages:[m],active:'r'},before=JSON.stringify(m),screen={markdown,current:c,client:{call:()=>assert.fail('No lifecycle call')},h:{render:()=>assert.fail('No render recursion')}};
assert.match(agentTurn(m,screen),/Visible intermediate/);const html=messageView(m,c,screen);assert.equal((html.match(/Visible intermediate/g)||[]).length,1);assert.equal(JSON.stringify(m),before);assert.doesNotMatch(html,/data-chat="retry"|data-chat="regenerate"/);''')


def test_durable_response_without_model_trace_precedes_later_stop_and_active_stays_last():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const m={agent_run_id:'r',state:'failed',end_confirmed:true,content:'Full response beyond trace limit',model_responses:[{generation_id:'one',model_step:1,seq:1,state:'succeeded',request_end_confirmed:true,text:'Earlier response'},{generation_id:'two',model_step:2,seq:4,state:'succeeded',request_end_confirmed:true,text:'Full response beyond trace limit'}],trace:[{type:'model',generation_id:'one',seq:1,text:'Earlier response'},{type:'tool_start',seq:2,name:'calculate'},{type:'tool_result',seq:3,name:'calculate',tool_view:{is_error:false}},{type:'stop',seq:4,message:'Trace budget reached'}]};let before=JSON.stringify(m),view=agentResponseProgress(m);assert.ok(view.html.indexOf('Earlier response')<view.html.indexOf('Function call · calculate'));assert.ok(view.html.indexOf('Function completed · calculate')<view.html.indexOf('Full response beyond trace limit'));assert.ok(view.html.indexOf('Full response beyond trace limit')<view.html.indexOf('Agent stopped'));assert.equal(view.coversContent,true);assert.equal(JSON.stringify(m),before);
m.model_responses.push({generation_id:'live',model_step:3,seq:1,state:'generating',active:true,request_end_confirmed:false,text:'Live last card'});view=agentResponseProgress(m);assert.ok(view.html.indexOf('Live last card')>view.html.indexOf('Agent stopped'));assert.equal((view.html.match(/Full response beyond trace limit/g)||[]).length,1);assert.equal(view.coversContent,false);''')


def test_legacy_incomplete_preview_is_honest_and_does_not_offer_replay():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const record={generation_id:'legacy',model_step:1,seq:1,state:'succeeded',request_end_confirmed:true,text:'**Saved preview**',legacy_output_may_be_truncated:true},m={agent_run_id:'r',state:'failed',end_confirmed:true,model_responses:[record],trace:[]},before=JSON.stringify(m);let html=agentResponseProgress(m).html;assert.match(html,/<strong>Saved preview<\/strong>/);assert.match(html,/Saved preview may be incomplete/);assert.match(html,/The original full response is unavailable/);assert.match(html,/chat-service-warning/);assert.doesNotMatch(html,/data-chat="retry"|Try again|data-agent-action|data-chat="continue"/);assert.equal(JSON.stringify(m),before);delete record.legacy_output_may_be_truncated;html=agentResponseProgress(m).html;assert.doesNotMatch(html,/Saved preview may be incomplete/);''')
