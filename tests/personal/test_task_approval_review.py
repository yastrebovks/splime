from .test_chat_ui2 import js


def test_agent_review_shows_exact_function_mode_and_effective_task_scope():
    js("""const {toolReview}=await import(ROOT_URI+'/task-access.js');
const f={id:'function-version',name:'Read text',version:3,trust_mode:'docker_sandbox',source_digest:'source-digest',function_ref:{version_id:'pinned-version'},model_access:{max_calls:8,max_tokens:8192,tasks:{'ocr.document':{profiles:['auto'],max_calls:4,max_pages:50,max_tokens:8192}}}};
const t={name:'read_pdf',engine:'native',approval:'ask',function_ref:{version_id:'pinned-version'},task_profile:'ocr-profile',task_limits:{max_calls:2,max_pages:10,max_tokens:4096}};
const html=toolReview([t],[f],[{id:'ocr-profile',title:'OCR <profile>'}]);
for(const expected of ['Version 3','Docker sandbox','Ask each time','OCR &lt;profile&gt;','Calls: 2','Pages: 10','Tokens: 4096','pinned-version','source-digest'])if(!html.includes(expected))throw Error('Missing approval fact: '+expected);
if(html.includes('owner Function')||html.includes('Pages: 50'))throw Error('Review overstates mode or effective access');
t.task_profile='auto';if(!toolReview([t],[f],[]).includes('resolved and pinned when the run starts'))throw Error('Auto pinning is hidden');
if(!toolReview([t],[],[]).includes('version is unavailable'))throw Error('Missing version is silently replaced');""")


def test_agent_memory_preview_counts_shared_once_and_largest_on_demand():
    js("""const {agentModelMemory,agentMemoryView,taskToolFields,accessFields}=await import(ROOT_URI+'/task-access.js');
const model=(id,bytes,tasks,state='ready')=>({id,title:'Model '+id,state,tasks,fit:{terms:{resident_bytes:bytes}}});
const models=[model('agent',100,{chat:{}}),model('small',20,{'asr.transcribe':{}}),model('large',70,{'asr.transcribe':{}}),model('not-ready',999,{'asr.transcribe':{}},'not_downloaded')];
const fn={id:'f',name:'Speech',version:1,function_ref:{version_id:'version'},model_access:{profiles:['agent'],tasks:{'asr.transcribe':{profiles:['auto'],max_calls:1,max_audio_seconds:120}}}};
const definition={model_profile:'agent',tools:[{function_ref:{version_id:'version'},task_profile:'auto'}]};
let result=agentModelMemory(definition,[fn],models);
if(result.total_bytes!==170||result.largest_on_demand_bytes!==70||result.profiles.includes('agent')||result.profiles.includes('not-ready'))throw Error('Shared model double counted or wrong Auto candidates');
definition.tools[0].task_profile='small';if(agentModelMemory(definition,[fn],models).total_bytes!==120)throw Error('Exact profile ignored');
if(!agentMemoryView(definition,[fn],models).includes('largest additional on-demand tool model'))throw Error('No readable estimate');
models[1].fit={};if(!agentModelMemory(definition,[fn],models).unknown)throw Error('Unknown memory claimed as zero');
const controls=taskToolFields([fn],models,definition,true);if(!controls.includes('Model small')||!controls.includes('Calls')||!controls.includes('Audio seconds'))throw Error('Technical labels leaked');
const access=accessFields({},models);for(const name of ['Create image','Edit image','Upscale','Rerank'])if(!access.includes(name))throw Error('Missing official task permission '+name);""")


def test_task_trace_has_actual_input_model_placement_accelerator_time_and_result_link():
    from spl.personal.agents import task_observation

    row = {
        "id": "saved",
        "task": "ocr.document",
        "profile_id": "ocr",
        "profile_title": "OCR <model>",
        "profile_revision": "exact-revision",
        "placement": "docker",
        "accelerator": "cpu",
        "timings": {"run_ms": 2400},
        "input": {"document": "private"},
        "input_media": [
            {
                "media_ref": "media:input",
                "filename": "input.pdf",
                "media_type": "application/pdf",
                "path": "/private/path",
            }
        ]
        * 8,
        "page_previews": [{"index": 1, "media_ref": "media:page", "path": "/private/preview"}] * 3,
    }
    observation = task_observation(row)
    assert observation["profile_revision"] == "exact-revision"
    assert "input" not in observation and observation["input_count"] == 8
    assert len(observation["input_media"]) == 4 and len(observation["page_previews"]) == 2
    assert "/private/" not in str(observation)
    js("""const {traceStep}=await import(ROOT_URI+'/agent-trace.js');
const html=traceStep({seq:1,type:'task_models',at:1,models:[{id:'saved',task:'ocr.document',profile_id:'ocr',profile_title:'OCR <model>',profile_revision:'exact-revision',placement:'docker',accelerator:'cpu',timings:{run_ms:2400},input_media:[{filename:'input.pdf',media_type:'application/pdf'}],page_previews:[{index:1,media_ref:'media:page'}]}]},'run');
for(const text of ['exact-revision','Task models','Read text','OCR &lt;model&gt;','Docker','CPU','2.40 s','Input: input.pdf','Input page 1','#studio/ocr.document?run=saved','Open saved task result'])if(!html.includes(text))throw Error('Missing trace fact '+text);
if(html.includes('OCR <model>'))throw Error('Unescaped profile title');""")
