from .test_chat_ui2 import js
from .test_local_python import python_service as python_service


def test_native_home_does_not_claim_advanced_schedule_execution_ready(python_service):
    service = python_service.service
    assert service.engine is None
    execution = service.scheduler.settings()["execution"]
    assert execution["available"] is False and execution["mode"] == "advanced_vm"
    assert execution["setup_url"] == "#settings/advanced"
    assert "Functions and Agents run from Home" in execution["message"]


def test_schedule_form_refuses_unprepared_save_without_any_request():
    js("""const {ScheduleScreen}=await import(ROOT_URI+'/schedules10.js');
globalThis.document={querySelectorAll:()=>[]};let calls=0;
const s=new ScheduleScreen({session:{},call:async()=>{calls++;}},{route:()=> 'schedules',owner:()=> 'owner',owns:()=>true,render:()=>{}});
s.data={settings:{execution:{available:false,message:'Review the Advanced VM profile.',setup_url:'#settings/advanced'}},schedules:[],inbox:{questions:[]},drafts:[]};
const html=s.page();if(!html.includes('disabled>Save schedule')||!html.includes('Review schedule execution setup'))throw Error('Missing precondition before Save');
await s.action('schedule-save10');if(calls||s.error!=='Review the Advanced VM profile.')throw Error('Unprepared save submitted work or lost its reason');""")


def test_context_unprepared_index_explains_prerequisite_and_keeps_real_next_actions():
    js("""const {ContextScreen}=await import(ROOT_URI+'/context09.js');const s=new ContextScreen({},()=>{},()=> 'rules',{});
s.corpus={available:false,blocked_reason:'xerj_component_not_prepared',manifest:{sources:[{}]}};let html=s.corpusReview();
for(const text of ['component is not registered','source snapshots are saved','#diagnostics','#settings/advanced','#studio/ocr.document','disabled>Prepare this corpus','Advanced index preparation details'])if(!html.includes(text))throw Error('Missing unprepared state '+text);
s.corpus={available:false,blocked_reason:'context_component_disabled'};if(!s.corpusReview().includes('Enable it in Advanced components'))throw Error('Disabled component has no action');
s.corpus={available:true};html=s.corpusReview();if(html.includes('disabled>Prepare this corpus')||!html.includes('No model or network request is started'))throw Error('Ready preview lost its explicit action');""")


def test_calendar_preview_is_readable_and_does_not_claim_execution_ready():
    js("""const {ScheduleScreen}=await import(ROOT_URI+'/schedules10.js');const s=new ScheduleScreen({session:{}},{route:()=> 'schedules',owner:()=> 'owner',owns:()=>true,render:()=>{}});
s.data={settings:{execution:{available:false,message:'Review the Advanced VM profile.',setup_url:'#settings/advanced'}},schedules:[],inbox:{questions:[]},drafts:[]};s.preview=[{local:'2026-12-06T10:00+03:00',nominal_utc:'2026-12-06T07:00:00Z',offset:'+0300',timezone:'Europe/Moscow'}];
const html=s.page();for(const text of ['Calendar preview','No task or schedule was created','2026-12-06T10:00+03:00','Europe/Moscow','Advanced calendar details','disabled>Save schedule'])if(!html.includes(text))throw Error('Missing calendar/precondition fact '+text);""")
