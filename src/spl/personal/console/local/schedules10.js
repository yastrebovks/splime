import {ui} from './ui-copy.js';
import {NativeScheduleEditor} from './native-schedules.js';
import { escapeText as e,operationKey } from './client.js';
// Text editors expose selection/partial input to the existing continuity layer.
// Native date/time segments cannot survive whole-frame replacement.
const datePattern60='(?:19[7-9][0-9]|20[0-9]{2}|21[0-9]{2})-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])';
const timePattern60='(?:[01][0-9]|2[0-3]):[0-5][0-9]';
function calendarDate60(value){
  if(typeof value!=='string'||!new RegExp('^'+datePattern60+'$').test(value))return false;
  const [year,month,day]=value.split('-').map(Number),leap=year%4===0&&(year%100!==0||year%400===0);
  return day<=[31,leap?29:28,31,30,31,30,31,31,30,31,30,31][month-1];
}
function calendarField60(field,value,required){
  const time=field==='time',pattern=time?timePattern60:datePattern60,valid=time?new RegExp('^'+pattern+'$').test(value??''):calendarDate60(value);
  const invalid=value!==undefined&&!valid&&(field!=='last_date'||required),help='schedule-'+field+'-format60';
  return {attrs:`inputmode="numeric" value="${e(value??'')}" placeholder="${time?"HH:MM":"YYYY-MM-DD"}" pattern="${pattern}" minlength="${time?5:10}" maxlength="${time?5:10}" ${required?'required':''} ${field==='last_date'&&!required?'disabled':''} aria-describedby="${help}" aria-invalid="${invalid}"`,help:`<small id="${help}">${time?"HH:MM, 24-hour time (00:00–23:59).":"YYYY-MM-DD, a valid date between 1970 and 2199."}${invalid?" Complete or correct this value.":''}</small>`};
}
// All input persistence is acknowledged by the local private store. Browser
// storage contains no message text, grant, or session token.
export class ScheduleScreen {
  constructor(client,hooks){this.client=client;this.h=hooks;this.native=new NativeScheduleEditor(this);this.buffers=new Map();this.data=null;this.error='';this.busy=false;this.timers=new Map();this.pending=null;this.readSequence=0;this.commandOwner=null;this.poll=null;}
  clearSessionView(){this.readSequence++;this.data=null;this.preview=null;this.error='';this.busy=false;this.commandOwner=null;clearTimeout(this.poll);this.poll=null;for(const timer of this.timers.values())clearTimeout(timer);this.timers.clear();}
  scope(){return this.h.route()==='inbox'?'inbox-compose':'schedule-compose';}
  key(scope){return `${this.client.session?.installation_id}/${this.client.session?.project_id}/${scope}`;}
  buffer(scope=this.scope()){const key=this.key(scope);if(!this.buffers.has(key))this.buffers.set(key,{revision:0,text:'',dirty:false});return this.buffers.get(key);}
  async enter(){if(this.lastRoute!==this.h.route()){this.data=null;this.lastRoute=this.h.route();}if(this.busy&&this.commandOwner&&!this.h.owns(this.commandOwner))this.busy=false;const owner=this.h.owner(),read=++this.readSequence;const scope=this.scope();const [listed,inbox,settings,saved,drafts,choice,queue,detail]=await Promise.all([this.client.call('/schedules'),this.client.call('/inbox'),this.client.call('/schedule-settings'),this.client.call(`/input-drafts/${scope}`),this.client.call('/drafts'),this.client.call('/input-drafts/inbox-choice'),this.client.call('/input-drafts/inbox-queue'),this.h.route().startsWith('schedule/')?this.client.call('/schedules/'+this.h.route().slice(9)):Promise.resolve(null)]);const schedules=detail?[detail]:listed;await this.native.enter();if(!this.h.owns(owner)||read!==this.readSequence)return;this.data={schedules,inbox,settings,drafts};const selection=this.buffer('inbox-choice');if(!selection.dirty&&!selection.saving&&choice.revision>=selection.revision)Object.assign(selection,choice);const consent=this.buffer('inbox-queue');if(!consent.dirty&&!consent.saving&&queue.revision>=consent.revision)Object.assign(consent,queue);const b=this.buffer(scope);if(!b.dirty&&!b.saving&&saved.revision>=b.revision)Object.assign(b,saved);for(const q of inbox.questions){const saved=await this.client.call(`/input-drafts/${q.id}`);if(!this.h.owns(owner)||read!==this.readSequence)return;const v=this.buffer(q.id);if(!v.dirty&&!v.saving&&saved.revision>=v.revision)Object.assign(v,saved);}this.h.render();clearTimeout(this.poll);this.poll=setTimeout(()=>{if(this.h.owns(owner)&&!this.busy)this.enter().catch(err=>this.fail(err,owner));},1200);}
  form(){try{return JSON.parse(this.buffer().text||'{}');}catch{return {};}}
  remember(field,value,scope=this.scope()){const b=this.buffer(scope);if(scope==='schedule-compose'){const v=this.form();v[field]=value;if(field==='text')delete v.template;b.text=JSON.stringify(v);}else b.text=typeof value==='boolean'?String(value):value;b.dirty=true;const key=this.key(scope);clearTimeout(this.timers.get(key));const owner=this.h.owner();this.timers.set(key,setTimeout(()=>{this.timers.delete(key);if(this.h.owns(owner))this.persist(scope).catch(err=>this.fail(err,owner));},400));this.h.render();}
  async persist(scope=this.scope()){const b=this.buffer(scope),text=b.text,owner=this.h.owner();if(b.saving){b.again=true;return;}b.saving=true;try{const saved=await this.client.call(`/input-drafts/${scope}`,{method:'PUT',body:{expected_revision:b.revision,text}});if(!this.h.owns(owner))return;b.revision=saved.revision;if(b.text===text)b.dirty=false;}finally{b.saving=false;if(b.again&&this.h.owns(owner)){b.again=false;await this.persist(scope);}if(this.h.owns(owner))this.h.render();}}
  fail(err,owner){if(this.h.auth(err,owner)||!this.h.owns(owner))return;this.error=`${err.code||'receipt_unknown'}: action unconfirmed. Your input is kept. If versions conflict, check the saved state.`;this.h.render();}
  calendar(v){const timezone=v.timezone??this.data?.settings.timezone;if(!timezone)throw {code:'timezone_required'};const time=v.time??'10:00';if(typeof time!=='string'||!new RegExp('^'+timePattern60+'$').test(time))throw {code:'invalid_calendar_time'};if(!calendarDate60(v.date))throw {code:'invalid_calendar_date'};const c={kind:v.kind||'once',timezone,local_time:time};if(c.kind==='once')c.local_date=v.date;else{c.start_date=v.date;if(v.end==='date'&&!calendarDate60(v.last_date))throw {code:'invalid_calendar_last_date'};c.end=v.end==='date'?{kind:'date',last_local_date:v.last_date}:v.end==='never'?{kind:'never'}:{kind:'count',max_occurrences:Number(v.count??3)};}return c;}
  page(){if(!this.data)return "<p role=\"status\">Reading local storage…</p>";const b=this.buffer(),v=this.form(),date60=calendarField60('date',v.date,true),time60=calendarField60('time',v.time??'10:00',true),last60=calendarField60('last_date',v.last_date,v.kind==='daily'&&v.end==='date');const notices=`${this.error?`<p role="alert" class="local-message local-error">${e(this.error)}</p>`:''}<p role="status">${this.busy?"Waiting for confirmation…":[...this.buffers.entries()].some(([key,v])=>key.startsWith(this.key(''))&&(v.dirty||v.saving))?"Some input is not saved yet. Wait for all fields to finish saving":ui("Input saved locally and restored after refresh. ")}</p>`;
    if(this.h.route()==='inbox')return `${notices}<section class="local-card"><h2>${ui('Advanced VM message')}</h2><p>${e(this.data.settings.execution?.available?'Submit messages using the selected Advanced VM execution profile. Each start rechecks resources and permissions.':'Review and select the Advanced VM execution profile before submitting a message. Your input is kept.')}</p>${!this.data.settings.execution?.available?'<p><a href="#settings/advanced">Set up the Advanced VM execution profile</a>. Native Functions and Agents remain available on Home.</p>':''}<p>Messages here create Advanced VM tasks. Use an existing draft for attachments. Email and push channels are unavailable.</p><label>Saved draft with attachments<select data-input10="draft" data-scope10="inbox-choice" id="inbox-draft"><option value="">New text message below</option>${(this.data.drafts||[]).filter(x=>x.summary).map(x=>`<option value="${e(x.draft.id)}" ${this.buffer('inbox-choice').text===x.draft.id?'selected':''}>${e(x.draft.payload.text.slice(0,70))} · revision ${x.draft.revision} · attachments ${x.draft.payload.input_refs.length}</option>`).join('')}</select></label><p>A selected draft uses its exact attachments and launch details. Text below is used only for a new message.</p><label>Message<textarea id="inbox-text" data-input10="text" maxlength="4096">${e(b.text)}</textarea></label><label><input type="checkbox" id="inbox-queue" data-input10="queue" data-scope10="inbox-queue" ${this.buffer('inbox-queue').text==='true'?'checked':''}> Allow queuing while execution is stopped</label><button class="button primary" data-action="inbox-send10" ${this.busy||!this.data.settings.execution?.available?'disabled':''}>Submit VM message</button><button class="button secondary" data-action="inbox-new10">Create a separate message</button><button class="button secondary" data-action="input-save10">Save input</button></section><section class="local-card"><h2>Questions</h2>${this.data.inbox.questions.map(q=>`<article><h3><a href="#task/${e(q.task_id)}">Task · ${e(q.task_id.slice(0,8))}</a></h3><p>${e(q.text)}</p><label>Answer<textarea id="question10-${e(q.id)}" data-question10="${e(q.id)}" maxlength="4096">${e(this.buffer(q.id).text)}</textarea></label><button class="button secondary" data-action="inbox-answer10" data-question="${e(q.id)}" ${this.busy?'disabled':''}>Answer this question</button><p>Your answer continues the same task with its existing total budget.</p></article>`).join('')||"<p>No open questions.</p>"}</section><section class="local-card"><h2>Message history</h2>${this.data.inbox.entries.map(x=>`<p>${e(x.source_id)} · ${e(x.state)} · ${e(x.reason||'')} ${x.can_close_unaccepted?`<button class="button secondary" data-action="inbox-close10" data-source="${e(x.source_id)}">Close confirmed unaccepted message</button>`:''} ${x.task_id?`<a href="#task/${e(x.task_id)}">Task</a>`:''}</p>`).join('')||"<p>No history yet.</p>"}</section>`;
    return `${notices}${this.native.view()}<details><summary>Advanced VM schedules</summary><section class="local-card"><h2>${v.id?"Edit schedule":"New schedule"}</h2>${this.data.settings.execution?`<p role="status">${e(this.data.settings.execution.message)}</p>${!this.data.settings.execution.available?`<a class="button secondary" href="${e(this.data.settings.execution.setup_url)}">Review schedule execution setup</a>`:''}`:''}<p>Once or daily, one-minute precision. More than five minutes late is skipped; no overlap. Missing DST times are skipped; repeated times use the first fold. Preview is a plan; resources are checked at each start.</p><form id="schedule-form10" class="local-form"><label>Request<textarea data-input10="text" id="schedule-text" maxlength="4096">${e(v.text||'')}</textarea></label><label>Timezone<input data-input10="timezone" id="schedule-zone" value="${e(v.timezone||this.data.settings.timezone||Intl.DateTimeFormat("en-US").resolvedOptions().timeZone||'')}" required></label><label>Repeat<select data-input10="kind" id="schedule-kind"><option value="once" ${v.kind!=='daily'?'selected':''}>Once</option><option value="daily" ${v.kind==='daily'?'selected':''}>Daily</option></select></label><label>Local start date<input type="text" id="schedule-date10" data-input10="date" ${date60.attrs}>${date60.help}</label><label>Local time<input type="text" id="schedule-time10" data-input10="time" ${time60.attrs}>${time60.help}</label><label>Daily end condition<select id="schedule-end10" data-input10="end"><option value="count" ${(!v.end||v.end==='count')?'selected':''}>Number of scheduled times</option><option value="date" ${v.end==='date'?'selected':''}>Last date, inclusive</option><option value="never" ${v.end==='never'?'selected':''}>Until access expires</option></select></label><label>Number of times (0–100000)<input type="text" inputmode="numeric" pattern="0*(?:[0-9]{1,5}|100000)" maxlength="6" required id="schedule-count10" data-input10="count" value="${e(v.count??3)}" ${v.kind==='daily'&&(!v.end||v.end==='count')?'':'disabled'}></label><label>Last date<input type="text" id="schedule-last_date10" data-input10="last_date" ${last60.attrs}>${last60.help}</label><p>Allows the local owner to start tasks using only selected inputs and exact policy, object, model and context versions. Each task writes a new result with up to 12 actions, 8,192 tokens, 600,000 active ms and 24 hours. Permission lasts 30 days. Signing out does not revoke it; Revoke blocks new starts. Prepared occurrences keep their original versions.</p><label><input type="checkbox" id="schedule-grant" data-input10="grant" ${v.grant?'checked':''} required> Allow these scheduled tasks to run with the selected inputs and limits</label><div class="local-actions"><button type="button" class="button secondary" data-action="schedule-preview10">Preview</button><button class="button primary" type="submit" ${this.busy||this.data.settings.execution?.available===false?'disabled':''}>Save schedule</button><button type="button" class="button secondary" data-action="input-save10">Save input</button><button type="button" class="button secondary" data-action="schedule-new10">Create separate schedule</button></div></form>${this.preview?`<section aria-label="Calendar preview"><h3>Calendar preview</h3><p>These are calendar times only. No task or schedule was created. Saving requires the execution setup shown above.</p><ul>${this.preview.map(p=>`<li><time datetime="${e(p.nominal_utc)}">${e(p.local)}</time> · ${e(p.timezone)} · UTC${e(p.offset)}</li>`).join('')||'<li>No future times in this calendar.</li>'}</ul><details><summary>Advanced calendar details</summary><pre>${e(JSON.stringify(this.preview,null,2))}</pre></details></section>`:''}</section><section class="local-card"><h2>Schedules and history</h2>${this.data.schedules.map(x=>{const s=x.schedule;return `<article><h3><a href="#schedule/${e(s.id)}">${e(s.payload.text)}</a></h3><p>${e(s.id)} · revision ${s.revision} · ${x.deleted?"deleted":s.paused?"paused":"enabled"} · ${e(s.calendar.timezone)}</p><p>Active permission: ${e(x.authorization_status|| (x.authorization.revoked?'revoked':'active'))}. Historical scope: ${e((x.authorization_pinned||x.authorization).id)} / revision ${e((x.authorization_pinned||x.authorization).revision)}. Grant up to ${e(x.authorization.expires_at)} · ${x.authorization.revoked?"revoked":"new starts check expiry, revocation and current limits"}</p><p>Time rules: ${x.calendar_rules?.status==='pinned'?"fixed in this installation · "+e(x.calendar_rules.tzdata):"historical version without a confirmed time-zone database; save a new version explicitly. Automatic and new manual starts are held"}. History and accepted results are kept.</p><p>Preview: ${x.preview.length?x.preview.map(p=>e(`${p.local} ${p.timezone} UTC${p.offset}`)).join(' · '):"no future times (finished, expired or zero count)"}</p><div class="local-actions">${x.deleted?'':['edit',s.paused?'resume':'pause','run','run-new','revoke','delete'].map(action=>`<button class="button secondary" data-action="schedule-${action}10" data-schedule="${e(s.id)}" ${this.busy?'disabled':''}>${({edit:"Edit",pause:"Pause",resume:"Continue",run:"Check current manual start",'run-new':"Start a new task (keep schedule paused)",revoke:"Revoke",delete:"Delete"})[action]}</button>`).join('')}</div><label><input type="checkbox" id="queue10-${e(s.id)}" data-queue10="${e(s.id)}" data-input10="queue" data-scope10="queue-${e(s.id)}" ${this.buffer('queue-'+s.id).text==='true'?'checked':''}> For manual starts: allow queuing while stopped</label><details><summary>Advanced history and permissions</summary>${x.deliveries.map(d=>`<p>revision ${d.revision} · ${e(d.kind)} · ${e(d.state)} / ${e(d.reason)} ${d.task_id?`<a href="#task/${e(d.task_id)}">Task</a>`:''}</p>`).join('')||"<p>No deliveries yet.</p>"}</details></article>`;}).join('')||"<p>No schedules yet. → New schedule</p>"}</section></details>`;
  }
  async command(scope,build,owner,fresh=false){
    const key='command-'+scope, buffer=this.buffer(key);
    const saved=await this.client.call(`/input-drafts/${key}`);
    if(!this.h.owns(owner))throw {code:'stale_response'};
    Object.assign(buffer,saved);
    if(saved.text){const previous=JSON.parse(saved.text);const changed=['schedule-save','inbox-initial'].includes(scope)&&previous.input_snapshot!==this.buffer().text;if((scope==='inbox-initial'&&previous.state==='rejected'&&!fresh)||(previous.state!=='rejected'&&!(previous.state==='completed'&&(fresh||changed))))return previous;}
    const envelope={state:'pending',request:await build(),input_snapshot:this.buffer().text};
    if(!this.h.owns(owner))throw {code:'stale_response'};
    const receipt=await this.client.call(`/input-drafts/${key}`,{method:'PUT',body:{expected_revision:saved.revision,text:JSON.stringify(envelope)}});
    if(!this.h.owns(owner))throw {code:'stale_response'};
    Object.assign(buffer,receipt);return envelope;
  }
  async settle(scope,owner,state='completed'){
    const key='command-'+scope,b=this.buffer(key);
    const saved=await this.client.call(`/input-drafts/${key}`,{method:'PUT',body:{expected_revision:b.revision,text:JSON.stringify({...JSON.parse(b.text),state})}});
    if(this.h.owns(owner))Object.assign(b,saved);
  }
  async action(action,element){
    const owner=this.h.owner();if(this.busy)return;this.busy=true;this.commandOwner=owner;this.readSequence++;this.error='';let commandScope=null,issued=false;
    try{
      if(action.startsWith('native-')){
        if(action==='native-preview10'){const d=this.native.draft;this.native.preview=(await this.client.call('/calendar-preview',{method:'POST',body:{calendar:{kind:d.repeat,timezone:d.zone,local_time:d.time,...(d.repeat==='once'?{local_date:d.date}:{start_date:d.date,end:{kind:'count',max_occurrences:Number(d.count)}})}}})).preview;}
        else await this.native.action(action.slice(7,-2),element?.dataset.schedule);
        return;
      }
      const id=element?.dataset.schedule,selected=this.data?.schedules.find(x=>x.schedule.id===id),b=this.buffer(),v=this.form();
      if(this.h.route()==='schedules')for(const field of document.querySelectorAll('#schedule-form10 [data-input10]'))v[field.dataset.input10]=field.value;
      if(action==='input-save10'){await Promise.all([...this.buffers.entries()].filter(([key,v])=>key.startsWith(this.key(''))&&v.dirty).map(([key])=>this.persist(key.slice(this.key('').length))));return;}
      if(action==='schedule-new10'){b.text='{}';b.dirty=true;this.preview=null;await this.persist();return;}
      if(action==='schedule-preview10'){const result=await this.client.call('/calendar-preview',{method:'POST',body:{calendar:this.calendar(v)}});if(this.h.owns(owner))this.preview=result.preview;return;}
      if(action==='schedule-edit10'){
        const x=selected.schedule,c=x.calendar;
        b.text=JSON.stringify({id:x.id,revision:x.revision,text:x.payload.text,kind:c.kind,timezone:c.timezone,time:c.local_time,date:c.local_date||c.start_date,template:selected.template,input_refs:x.payload.input_refs,end:c.end?.kind,count:c.end?.max_occurrences,last_date:c.end?.last_local_date});b.dirty=true;await this.persist();return;
      }
      if(action==='schedule-save10'){
        if(this.data?.settings.execution?.available===false){this.error=this.data.settings.execution.message;return;}
        commandScope='schedule-save';
        const envelope=await this.command(commandScope,async()=>{
          const cal=this.calendar(v),saved=v.template?{draft:{id:v.template.draft_id,revision:v.template.draft_revision}}:await this.client.call('/task-drafts',{method:'POST',body:{id:null,expected_revision:0,text:v.text||'',route:'deterministic',input_refs:v.input_refs||[],lineage:null}});
          return {operation_id:operationKey(),id:v.id||operationKey(),expected_revision:v.revision||0,draft_id:saved.draft.id,draft_revision:saved.draft.revision,calendar:cal,paused:false,expires_at:new Date(Date.now()+30*86400000-10000).toISOString()};
        },owner);
        if(!this.h.owns(owner))return;
        await this.client.call('/schedule-settings',{method:'PUT',body:{timezone:envelope.request.calendar.timezone}});
        if(!this.h.owns(owner))return;
        issued=true;await this.client.call('/schedules',{method:'POST',body:envelope.request});
        if(!this.h.owns(owner))return;
        await this.settle(commandScope,owner);commandScope=null;
        if(b.text===envelope.input_snapshot){b.text='{}';b.dirty=true;await this.persist();}
      }else if(action.startsWith('schedule-')&&selected){
        commandScope=(action.startsWith('schedule-run')?'run-':'change-')+id;
        const envelope=await this.command(commandScope,async()=>action.startsWith('schedule-run')?{operation_id:operationKey(),expected_revision:selected.schedule.revision,queue_consent:!!document.querySelector(`[data-queue10="${id}"]`)?.checked}:{operation_id:operationKey(),expected_revision:selected.schedule.revision,action:action.slice(9,-2)},owner,!action.startsWith('schedule-run')||action==='schedule-run-new10');
        if(!this.h.owns(owner))return;
        issued=true;const result=await this.client.call(`/schedules/${id}/${action.startsWith('schedule-run')?'run-now':'change'}`,{method:'POST',body:envelope.request});
        if(!this.h.owns(owner))return;
        if(result.state!=='pending'){await this.settle(commandScope,owner);commandScope=null;}
      }else if(action==='inbox-close10'){
        const result=await this.client.call(`/inbox/${element.dataset.source}/close-unaccepted`,{method:'POST',body:{}});
        if(!this.h.owns(owner))return;
        if(['accepted','rejected'].includes(result.state)){
          const saved=await this.client.call('/input-drafts/command-inbox-initial');
          if(!this.h.owns(owner))return;
          if(saved.text){const envelope=JSON.parse(saved.text);if(envelope.request?.source_id===element.dataset.source&&envelope.state==='pending'){
            Object.assign(this.buffer('command-inbox-initial'),saved);
            await this.settle('inbox-initial',owner,result.state==='rejected'?'rejected':'completed');
          }}
        }
      }else if(['inbox-send10','inbox-new10'].includes(action)){
        if(!this.data.settings.execution?.available)throw {publicMessage:'Set up the Advanced VM execution profile before submitting a message. Your input is kept.'};
        commandScope='inbox-initial';
        const envelope=await this.command(commandScope,async()=>{
          const consent=document.getElementById('inbox-queue').checked,selected=this.data.drafts?.find(d=>d.draft.id===document.getElementById('inbox-draft')?.value),saved=selected||await this.client.call('/task-drafts',{method:'POST',body:{id:null,expected_revision:0,text:b.text,route:'deterministic',input_refs:[],lineage:null}});
          return {kind:'initial',source_id:operationKey(),draft_id:saved.draft.id,draft_revision:saved.draft.revision,queue_consent:consent};
        },owner,action==='inbox-new10');
        if(!this.h.owns(owner))return;
        issued=true;const result=await this.client.call('/inbox',{method:'POST',body:envelope.request});
        if(!this.h.owns(owner))return;
        if(result.state==='rejected'){await this.settle(commandScope,owner,'rejected');commandScope=null;this.error=`Rejected before execution: ${result.reason}. Your input is kept. After fixing the reason, create a separate message explicitly.`;}else if(result.state==='accepted'){await this.settle(commandScope,owner);commandScope=null;}else{this.error=`${result.reason||'receipt_pending'}: outcome pending; the original key is retained.`;}
      }else if(action==='inbox-answer10'){
        const q=this.data.inbox.questions.find(x=>x.id===element.dataset.question),buffer=this.buffer(q.id);commandScope='answer-'+q.id;
        const envelope=await this.command(commandScope,async()=>({kind:'answer',source_id:operationKey(),task_id:q.task_id,expected_revision:q.task_revision,question_id:q.id,question_revision:q.revision,text:buffer.text}),owner);
        if(!this.h.owns(owner))return;
        issued=true;await this.client.call('/inbox',{method:'POST',body:envelope.request});
        if(!this.h.owns(owner))return;
        await this.settle(commandScope,owner);commandScope=null;
      }
      if(this.h.owns(owner))await this.enter();
    }catch(err){
      if(this.h.owns(owner)&&issued&&commandScope&&commandScope!=='inbox-initial'&&['invalid_schema','scope_denied','missing_entity','idempotency_conflict','summary_changed','revoked','revision_conflict','stale_question','pin_missing','budget_exhausted'].includes(err.code)&&[400,403,404,409,410,412,422,429].includes(err.status)){
        try{await this.settle(commandScope,owner,'rejected');}catch{/* Original rejection stays visible; no automatic execution. */}
      }
      if(!issued&&!this.h.auth(err,owner)&&this.h.owns(owner)){this.error=`${err.publicMessage||err.code||'Preparation failed'}: the ${this.h.route()==='inbox'?'VM message':'schedule request'} was not submitted. Your input is kept.`;this.h.render();}else this.fail(err,owner);
    }finally{if(this.h.owns(owner)){this.busy=false;this.h.render();}}
  }
}
