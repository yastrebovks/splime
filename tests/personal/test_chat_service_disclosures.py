from .test_chat_ui2 import js


def test_completed_service_activity_is_closed_but_model_prose_and_created_function_remain_visible():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const row={agent_run_id:'r',state:'succeeded',end_confirmed:true,model_responses:[{generation_id:'g',state:'succeeded',request_end_confirmed:true,text:'**The actual answer**'}],trace:[{seq:1,type:'tool_start',name:'list'},{seq:2,type:'tool_result',name:'list',tool_view:{is_error:true,content:{code:'not_found',message:'No matching operation'}}},{seq:3,type:'invalid_call',message:'Missing required input'},{seq:4,type:'function_draft',name:'Dataset report',solution_id:'01a285e8-b037-7000-8000-000000000000'}]};const before=JSON.stringify(row),view=agentResponseProgress(row,{key:'turn'});
assert.match(view.html,/<details[^>]*class="[^"]*chat-service-disclosure[^>]*><summary[^>]*>/);assert.doesNotMatch(view.html,/<details[^>]*chat-service-disclosure[^>]*\sopen(?:\s|>)/);assert.match(view.html,/<strong>The actual answer<\/strong>/);assert.match(view.html,/Function draft created · not executed/);assert.ok(view.html.indexOf('Open Function')>view.html.indexOf('</details>'));assert.equal(JSON.stringify(row),before);''')


def test_in_flight_tool_stays_expanded_and_completed_tool_cannot_be_left_looking_active():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const row={agent_run_id:'r',state:'running',end_confirmed:false,model_responses:[],trace:[{seq:1,type:'tool_start',name:'calculate'}]};let html=agentResponseProgress(row,{key:'turn'}).html;assert.match(html,/Function call · calculate/);assert.doesNotMatch(html,/<details[^>]*chat-service-disclosure/);
row.trace.push({seq:2,type:'tool_result',name:'calculate',tool_view:{is_error:false}});html=agentResponseProgress(row,{key:'turn'}).html;assert.match(html,/<details[^>]*chat-service-disclosure/);assert.match(html,/Function completed · calculate/);''')


def test_saved_questions_and_user_answers_are_not_hidden_with_technical_activity():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const row={agent_run_id:'r',state:'succeeded',end_confirmed:true,trace:[{seq:1,type:'question_requested',pending_id:'q',question:'Which **target**?'},{seq:2,type:'question_answered',pending_id:'q',text:'Use **Amount**.'}],model_responses:[]};const html=agentResponseProgress(row,{key:'turn'}).html;assert.match(html,/Which <strong>target<\/strong>/);assert.match(html,/Use <strong>Amount<\/strong>/);assert.doesNotMatch(html,/<details[^>]*chat-service-disclosure/);''')


def test_routine_file_sizing_accounting_and_context_notices_start_closed():
    js(r'''import assert from 'node:assert/strict';const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');const {automaticSizing,tokenUsage}=await import(ROOT_URI+'/token-limits.js');const {contextNotice}=await import(ROOT_URI+'/context-memory-ui.js');
const items=[fileDelivery({id:'m',state:'succeeded',attachment_delivery:[{filename:'report.csv',delivery:'bounded_preview',media_type:'text/csv'}]},{id:'c'}),automaticSizing({id:'m',automatic_sizing:{context_tokens:4096,max_tokens:512}}),tokenUsage({input_tokens:500,output_tokens:100,confirmed_tokens:600},{chat:true}),contextNotice({notice:'Saved memory',compaction:{compressed_groups:4,method:'semantic'}})];
for(const html of items){assert.match(html,/<details[^>]*chat-service-disclosure/);assert.doesNotMatch(html,/<details[^>]*chat-service-disclosure[^>]*\sopen(?:\s|>)/);}assert.match(items[0],/report.csv/);assert.match(items[0],/not a complete-file analysis/);''')


def test_succeeded_turn_with_saved_failed_tool_does_not_claim_whole_action_failed():
    js(r'''import assert from 'node:assert/strict';const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');
const row={id:'m',agent_run_id:'r',state:'succeeded',end_confirmed:true,trace:[{seq:1,type:'tool_result',name:'lookup',tool_view:{is_error:true,content:{code:'not_found',message:'No matching operation'}}}],action_outcome:{failed_calls:1,completed_calls:0},usage:{steps:2},budgets:{steps:8}};const html=agentTurn(row,{}, {includeResponses:false});assert.doesNotMatch(html,/<summary[^>]*>Tool failed/);assert.match(html,/Completed/);assert.match(html,/No matching operation/);assert.doesNotMatch(html,/Function approval does not grant model placement consent/);assert.match(html,/<details[^>]*chat-service-disclosure/);''')


def test_current_model_preparation_is_open_without_an_optional_active_flag():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
for(const state of ['queued','loading','generating']){const row={agent_run_id:'r',state:'running',end_confirmed:false,trace:[],model_responses:[{generation_id:'g',state,request_end_confirmed:false,text:''}]};const html=agentResponseProgress(row,{key:'turn'}).html;assert.doesNotMatch(html,/<details[^>]*chat-service-disclosure/);assert.match(html,/Preparing response|Writing response/);assert.match(html,/Waiting for model text/);assert.doesNotMatch(html,/No model text was returned/);}
''')


def test_budget_stop_keeps_actual_decision_visible_and_technical_numbers_collapsed():
    js(r'''import assert from 'node:assert/strict';const {tokenLimit}=await import(ROOT_URI+'/token-limits.js');
const row={id:'m',state:'budget_tokens',limit_reason:{kind:'agent_budget',budget_scope:'chat_turn',conversation_id:'c',message:'Original detailed reason: input 5228 exceeds remaining 837.',total_limit:32768,approved_total_limit:32768,next_input_tokens:5228,response_tokens:0,context_tokens:32768}};const html=tokenLimit(row,{chat:true});const beforeDetails=html.slice(0,html.indexOf('<details'));
assert.match(beforeDetails,/Agent total token budget reached/);assert.match(beforeDetails,/Saved answers and created drafts remain available/);assert.match(beforeDetails,/data-chat-limit-focus="budget"/);assert.match(html,/<details[^>]*chat-service-disclosure/);assert.doesNotMatch(beforeDetails,/Original detailed reason|5228|837/);assert.match(html,/Original detailed reason: input 5228 exceeds remaining 837/);''')


def test_saved_tool_error_text_is_escaped_and_never_relabelled_as_placement_failure():
    js(r'''import assert from 'node:assert/strict';const {traceStep,toolFailureReason}=await import(ROOT_URI+'/agent-trace.js');
const event={type:'tool_result',seq:1,name:'calculate',tool_view:{is_error:true,content:JSON.stringify({code:'invalid_argument',message:'Missing <script>input</script>'})}};const before=JSON.stringify(event),html=traceStep(event,'r',{chat:true});assert.equal(toolFailureReason(event),'Missing <script>input</script>');assert.match(html,/Missing &lt;script&gt;input&lt;\/script&gt;/);assert.doesNotMatch(html,/<script>|Function approval does not grant model placement consent/);assert.equal(JSON.stringify(event),before);''')


def test_catalog_results_are_not_presented_as_function_execution():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');const {actionOutcome}=await import(ROOT_URI+'/agent-trace.js');
const row={agent_run_id:'r',state:'budget_tokens',end_confirmed:true,action_outcome:{failed_calls:1,completed_calls:2},trace:[{seq:1,type:'tool_start',name:'splime_catalog'},{seq:2,type:'tool_result',name:'splime_catalog',tool_view:{is_error:false}}],model_responses:[]};const html=agentResponseProgress(row).html+actionOutcome(row,{chat:true});assert.match(html,/SPLIME action completed/);assert.match(html,/2 completed tool result/);assert.doesNotMatch(html,/Function completed|completed Function result|Action failed ·/);''')


def test_unconfirmed_end_is_visible_even_without_model_text_and_terminal_memory_is_not_active():
    js(r'''import assert from 'node:assert/strict';const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');const {contextPreparation}=await import(ROOT_URI+'/context-memory-ui.js');
const row={agent_run_id:'r',state:'unknown',end_confirmed:false,trace:[],model_responses:[{generation_id:'g',state:'unknown',request_end_confirmed:false,text:''}]};const html=agentResponseProgress(row).html;assert.match(html,/End not confirmed/);assert.match(html,/runtime has not confirmed the end/);assert.doesNotMatch(html,/<details[^>]*chat-service-disclosure/);
const preparation={state:'generating',native_model_requests:1};assert.match(contextPreparation(preparation,{parentState:'loading'}),/Preparing conversation memory/);for(const parentState of ['failed','unknown','cancelled','budget_tokens'])assert.doesNotMatch(contextPreparation(preparation,{parentState}),/Preparing conversation memory/);''')


def test_approval_decisions_preserve_host_approval_and_unknown_decisions_are_neutral():
    js(r'''import assert from 'node:assert/strict';const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');
for(const [decision,label] of [['approve','Approved by you'],['approve_host','Approved by you · On this computer'],['deny','Denied by you'],['future_decision','Decision recorded'],['toString','Decision recorded']]){
 const row={id:'m',agent_run_id:'r',state:'succeeded',end_confirmed:true,trace:[{seq:1,type:'approval_decision',decision}],usage:{steps:1},budgets:{steps:8}},before=JSON.stringify(row);const html=agentTurn(row,{}, {includeResponses:false}),visible=html.slice(0,html.indexOf('<details class="chat-turn"'));
 assert.ok(visible.includes(label),decision+' must retain its actual decision');if(decision!=='deny')assert.doesNotMatch(visible,/Denied by you/);if(!['approve','approve_host'].includes(decision))assert.doesNotMatch(visible,/Approved by you/);assert.equal(JSON.stringify(row),before);
}''')
