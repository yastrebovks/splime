import {answerView} from './answer-view.js';
import {chatService,serviceDisclosure} from './chat-controls.js';
import {managementLinks,isManagementTool} from './agent-management.js';
import {escapeText as e} from './client.js';

const text=value=>typeof value==='string'?value:'';
const terminal=new Set(['succeeded','failed','cancelled','unknown','interrupted','length_limit','budget_tokens','budget_steps','budget_time','budget_tool_calls','budget_depth','budget_fanout','revoked','denied','timed_out']);
const callName=call=>text(call?.display_name)||text(call?.name)||'Function';
const responseId=row=>text(row?.generation_id)||text(row?.id);
const eventId=event=>responseId(event)||'legacy-event-'+String(event.seq);
const responseActive=record=>record.active===true||(['queued','loading','running','generating','cancelling'].includes(record.state)&&record.request_end_confirmed!==true);
const serviceContent=row=>[row.error,row.limit_reason?.message,row.memory_assessment?.message].includes(row.content);

/** Presentation only: durable full responses take precedence over old trace previews. */
function responses(row){
 const records=[],byId=new Map(),trace=Array.isArray(row.trace)?row.trace:[];
 for(const record of Array.isArray(row.model_responses)?row.model_responses:[]){
  if(!record||typeof record!=='object'||!responseId(record))continue;
  const id=responseId(record),saved={...record,id,text:text(record.text),reasoning:text(record.reasoning)};
  if(byId.has(id))records[records.indexOf(byId.get(id))]=saved;else records.push(saved);
  byId.set(id,saved);
 }
 // Old saved turns have model events but no durable response array. Never guess
 // unavailable bytes, END, or a current generation from the message's run ID.
 for(const event of trace){
  if(event.type!=='model')continue;
  const id=eventId(event);if(byId.has(id))continue;
  const saved={...event,id,text:text(event.text),reasoning:text(event.reasoning),active:false};
  records.push(saved);byId.set(id,saved);
 }
 const active=row.active_model_response||row.model_response_current||(['model','remote_model'].includes(row.active?.kind)?row.active:null);
 if(active&&responseId(active)&&!byId.has(responseId(active))){
  const currentText=text(active.text)||(!serviceContent(row)?text(row.content):'');
  const current={...active,id:responseId(active),text:currentText,reasoning:text(active.reasoning)||text(row.reasoning),state:active.state||'generating',active:true,request_end_confirmed:active.request_end_confirmed===true};
  records.push(current);byId.set(current.id,current);
 }
 return {records,byId,trace};
}

function responseState(record,row,isLast){
 const calls=Array.isArray(record.tool_calls)?record.tool_calls:[];
 if(record.request_end_confirmed!==true&&terminal.has(record.state))return 'End not confirmed';
 if(record.state==='failed')return record.text?'Partial response · Failed':'Response failed';
 if(['cancelled','interrupted'].includes(record.state))return record.text?'Partial response · Stopped':'Response stopped';
 if(record.state==='unknown')return 'End not confirmed';
 if(responseActive(record)&&!terminal.has(record.state))return ['queued','loading'].includes(record.state)?'Preparing response':'Writing response';
 if(record.state==='succeeded'){
  if(calls.length)return calls.every(call=>call.name==='ask_user')?'Question requested':calls.every(call=>call.name==='propose_function')?'Function draft requested':calls.some(call=>isManagementTool(call.name))?'SPLIME action requested':'Function call requested';
  if(isLast&&row.state==='succeeded'&&row.end_confirmed===true)return 'Final response';
  return 'Response received';
 }
 return 'Saved response';
}

function responseCard(record,row,index,lastId,options){
 const key=options.key+':response:'+record.id,status=responseState(record,row,record.id===lastId);
 const calls=Array.isArray(record.tool_calls)?record.tool_calls:[];
 const body=record.structured?`<pre class="local-text" tabindex="0" aria-label="Structured model response">${e(record.text||(record.result===undefined?'':JSON.stringify(record.result,null,2)))}</pre>`:answerView(record.text,{key:key+':text',feedback:options.feedback});
 const empty=!record.text&&!record.structured?`<p class="local-muted">${responseActive(record)?'Waiting for model text.':calls.length?'Requested '+calls.map(callName).map(e).join(', ')+'.':'No model text was returned.'}</p>`:'';
 const failed=['failed','cancelled','unknown','interrupted'].includes(record.state),uncertain=record.request_end_confirmed!==true&&terminal.has(record.state);
 const notice=(failed||uncertain)?chatService(`<p>${e(status)}</p>${record.error?`<p>${e(text(record.error))}</p>`:''}${uncertain?'<p>The runtime has not confirmed the end of this request.</p>':''}`,{level:record.state==='failed'?'error':'warning',key:key+':status'}):'';
 const legacy=record.legacy_output_may_be_truncated===true?chatService('<p><strong>Saved preview may be incomplete</strong></p><p>The original full response is unavailable for this older run.</p>',{level:'warning',key:key+':legacy-preview'}):'';
 const card=`<section class="agent-model-response local-card" aria-label="Model response ${e(index+1)}" data-render-key="${e(key)}"><div class="agent-step-heading"><h4>Model response ${e(record.model_step??index+1)}</h4><span class="local-muted">${e(status)}</span></div>${body}${empty}${record.reasoning?`<details data-render-key="${e(key+':reasoning')}"><summary>Model reasoning</summary>${answerView(record.reasoning,{key:key+':reasoning',feedback:options.feedback})}</details>`:''}${legacy}${notice}</section>`;
 return empty&&!record.reasoning&&!responseActive(record)&&!uncertain?serviceDisclosure(card,{summary:status,key:key+':empty'}):card;
}

function marker(event,key){
 const name=text(event.display_name)||text(event.name)||'Function',error=event.tool_view?.is_error;
 let label='',detail='',level='info',link='';
 if(event.type==='tool_start')label=(isManagementTool(event.name)?'SPLIME action · ':'Function call · ')+name;
 else if(event.type==='tool_result'){label=(isManagementTool(event.name)?error?'SPLIME action failed · ':'SPLIME action completed · ':error?'Function failed · ':'Function completed · ')+name;level=error?'error':'info';}
 else if(event.type==='invalid_call'){label='Tool call needs correction';detail=text(event.message)||text(event.error);level='warning';}
 else if(event.type==='stop'){label='Agent stopped';detail=text(event.message)||text(event.error)||text(event.limit_reason?.message);level='warning';}
 else if(event.type==='function_source_prepared'){label='Code formatting prepared for review';detail='Only presentation wrappers were removed; review the saved source before running it.';}
 else if(event.type==='context_summary'){label=event.method==='extractive'?'Conversation memory fallback':'Conversation memory prepared';detail=event.method==='extractive'?'A model-written memory was unavailable; exact excerpts were used. Service tokens and steps count toward this Agent budget. Full history remains saved.':'A local service request condensed earlier completed work. Its tokens and steps count toward this Agent budget. Full history remains saved; the memory may omit details.';}
 else if(event.type==='context_compacted'){label='Context kept compact';detail=text(event.notice)||'Earlier completed work is represented by selected excerpts. Exact history and original files remain saved; no extra model request was made.';}
 else if(event.type==='function_draft'){
  label='Function draft created · not executed';detail=text(event.name);
  if(typeof event.solution_id==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(event.solution_id))link=`<div class="local-actions"><a class="button secondary" href="#function/${e(event.solution_id)}">Open Function</a></div>`;
 }
 if(event.type==='question_requested'||event.type==='question_answered'){
  const question=event.type==='question_requested';
  return chatService(`<h4>${question?'Question from the Agent':'Your answer'}</h4>${answerView(question?text(event.question):text(event.text),{key:key+':question:'+event.seq})}`,{className:question?'chat-question-history':'chat-answer-history',key:key+':event:'+event.seq});
 }
 const entity=managementLinks(event);
 if(entity&&!link){label='Saved SPLIME object';link=`<div class="local-actions">${entity}</div>`;}
 if(!label)return '';
 return chatService(`<p><strong>${e(label)}</strong></p>${detail?`<p>${e(detail)}</p>`:''}${link}`,{className:'agent-progress-marker',level,key:key+':event:'+event.seq});
}

/** Stable, visible conversation flow; no lifecycle calls or client-side replay. */
export function agentResponseProgress(row,{runId=row.agent_run_id,key,feedback}={}){
 if(!runId)return {html:'',responseCount:0,hasText:false,coversContent:false,coversReasoning:false};
 key=key||'agent:'+runId;
 const {records,byId,trace}=responses(row),rendered=new Set(),items=[];
 const tracedIds=new Set(trace.filter(event=>event.type==='model').map(eventId));
 const missing=records.filter(record=>!record.active&&!tracedIds.has(record.id)&&Number.isFinite(record.seq)).sort((a,b)=>a.seq-b.seq);
 const add=record=>{if(record&&!rendered.has(record.id)){items.push({record});rendered.add(record.id);}};
 for(const event of trace){
  // A response is durably saved before its full trace event. If the trace
  // budget rejects that event, its original seq still places it before stop.
  for(const record of missing)if(Number.isFinite(event.seq)&&record.seq<=event.seq)add(record);
  if(event.type==='model'){
   const id=eventId(event),record=byId.get(id);
   if(record&&!record.active)add(record);
  }else items.push({event});
 }
 // The in-flight response has no completed model trace yet. Keep it last with
 // the exact generation key that its final saved card will use.
 for(const record of records)if(!record.active)add(record);
 for(const record of records)if(record.active)add(record);
 const ordered=items.filter(item=>item.record).map(item=>item.record),last=ordered.at(-1);
 let index=0;
 const fragments=[];let group=[];
 const flush=()=>{if(!group.length)return;fragments.push(serviceDisclosure(group.map(item=>item.html).join(''),{summary:'Activity · '+group.length+' event'+(group.length===1?'':'s'),key:key+':activity:'+group[0].seq}));group=[];};
 const live=!terminal.has(row.state)&&row.end_confirmed!==true;
 for(let at=0;at<items.length;at++){
  const item=items[at];
  if(item.record){flush();fragments.push(responseCard(item.record,row,index++,last?.id,{key,feedback}));continue;}
  const event=item.event;
  if(event.type==='question_requested'&&row.approval_run?.pending?.id===event.pending_id)continue;
  const html=marker(event,key);if(!html)continue;
  const later=items.slice(at+1).filter(next=>next.event).map(next=>next.event);
  const running=live&&event.type==='tool_start'&&!later.some(next=>['tool_result','stop'].includes(next.type)&&(next.type==='stop'||(event.call_id&&next.call_id?next.call_id===event.call_id:next.name===event.name)));
  const interactive=['function_draft','question_requested','question_answered'].includes(event.type)||!!managementLinks(event);
  if(running||interactive){flush();fragments.push(html);}else group.push({html,seq:event.seq});
 }
 flush();const html=fragments.join('');
 return {html:html?`<div class="agent-response-progress" aria-label="Agent responses and progress" data-render-key="${e(key+':responses')}">${html}</div>`:'',responseCount:records.length,hasText:records.some(record=>record.text||record.reasoning),coversContent:!!text(row.content)&&last?.text===row.content,coversReasoning:!!text(row.reasoning)&&records.some(record=>record.reasoning===row.reasoning)};
}

/** One disclosure per planning attempt. Raw model output stays private. */
export function taskActions(m,ru){
 const labels=ru?{model:'Обращение к модели',task_search:'Поиск операций',stop:'Попытка завершена',question_answered:'Ответ получен',question_requested:'Уточнение'}:
 {model:'Model request',task_search:'Operation search',stop:'Attempt ended',question_answered:'Answer received',question_requested:'Clarification'};
 const entries=(m.trace||[]).filter(v=>Object.hasOwn(labels,v.type));
 if(!entries.length)return '';
 const duration=v=>Number.isFinite(v)?' · '+v.toLocaleString(ru?'ru':'en',{maximumFractionDigits:1})+(ru?' с':' s'):'';
 return `<details class="task-events" data-render-key="events-${e(m.id)}"><summary>${ru?'Действия':'Actions'} · ${entries.length}${duration(m.duration_seconds)}</summary>
 <ol>${entries.map(v=>`<li>${labels[v.type]}${v.count!=null?' · '+e(v.count):''}${duration(v.elapsed_seconds)}</li>`).join('')}</ol></details>`;
}
