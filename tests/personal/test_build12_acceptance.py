"""Regressions for owner-observed transitions, not CSS string snapshots."""

import json
from types import SimpleNamespace
import sys
from .test_chat_ui2 import js
from .test_local_python import python_service as python_service


def test_new_agent_after_version_list_is_distinct_and_version_reentry_keeps_parent():
    js("""const {AgentScreen}=await import(ROOT_URI+'/agents.js');
globalThis.document={visibilityState:'hidden'};let query=new URLSearchParams(),route='agents';const calls=[];
const original={id:'old-version',definition:{name:'Existing',instructions:'Keep old instructions',model_profile:'model',tools:[],delegates:[],budgets:{steps:8,tokens:65536,seconds:300,tool_calls:6,depth:2,fanout:2},repair_attempts:1}};
const client={call:async(p,o)=>{calls.push([p,o]);return p==='/agents'?[]:p==='/functions'?[]:p==='/function-tasks?view=summary'?[]:p==='/local-ai/catalog'?{profiles:[{id:'model',kind:'chat',state:'ready'}]}:p==='/agents/old-version'?original:{id:'new-entity'}},isSessionLoss:()=>false};
const s=new AgentScreen(client,{owner:()=>1,owns:()=>true,query:()=>query,route:()=>route,render:()=>{},open:()=>{}});
query=new URLSearchParams({new:'1',version_of:'old-version'});await s.enter(route);if(s.edit.agent_id!=='old-version'||s.edit.budgets.tokens!==65536)throw Error('Version parent lost');
s.edit.instructions='Unsaved edited version';await s.enter(route);if(s.edit.instructions!=='Unsaved edited version')throw Error('Render erased version draft');
query=new URLSearchParams();await s.enter(route);query=new URLSearchParams({new:'1'});await s.enter(route);if(s.edit.agent_id!==null||s.edit.name||s.edit.instructions||s.edit.tools.length||s.edit.budgets.tokens!==32768||s.edit.budgets.seconds!==120)throw Error('Explicit New inherited old version');
const values=new Map([['name','Separate'],['instructions','New instructions'],['model_profile','model'],['steps','8'],['tokens','32768'],['max_output_tokens','2048'],['seconds','120'],['tool_calls','6'],['depth','2'],['fanout','2'],['repair_attempts','1']]);globalThis.FormData=class{get(k){return values.get(k)||null}getAll(){return []}has(k){return values.has(k)}};
await s.save({});const posted=calls.find(([p,o])=>p==='/agents'&&o?.method==='POST');if(!posted||posted[1].body.agent_id!==null||posted[1].body.definition.name!=='Separate')throw Error('Save reused old entity');
query=new URLSearchParams({new:'1',version_of:'old-version'});await s.enter(route);if(s.edit.agent_id!=='old-version'||s.edit.name!=='Existing')throw Error('Intentional version no longer works');s.retire();""")


def test_native_pages_preserve_server_order_and_do_not_offer_local_sort_or_vm_drafts():
    js("""const {PythonScreen}=await import(ROOT_URI+'/python.js');const query=new URLSearchParams({filter:'running',sort:'oldest'}),s=new PythonScreen({}, {query:()=>query,supported:()=>true,sort:()=>({key:'name',direction:1})});
s.tasks=[{id:'early-z',kind:'studio',name:'Z',state:'waiting_docker',created_at:1},{id:'late-a',kind:'studio',name:'A',state:'running',created_at:2}];s.historyNext='cursor';const html=s.page('tasks');if(html.indexOf('early-z')>html.indexOf('late-a')||html.includes('data-task-sort=')||!html.includes('Z')||!html.includes('Next page'))throw Error('Native page re-sorted or locally filtered');
query.set('filter','drafts');if(s.handles('tasks'))throw Error('Native history hijacks VM drafts');s.retire();""")


def test_approval_and_question_keep_distinct_labels_without_changing_execution_state():
    js("""const {AgentScreen,agentLabel}=await import(ROOT_URI+'/agents.js');const s=new AgentScreen({},{});s.run={id:'r',name:'Local Agent',state:'waiting_for_answer',wait_kind:'approval',pending:{id:'p',name:'create_image',arguments:{}},usage:{},budgets:{},waiting_seconds:{answer:2},duration_seconds:0,trace:[],children:[]};let html=s.runDetail();if(!html.includes('Waiting for approval')||html.includes('Waiting for your answer')||!html.includes('placement consent is separate'))throw Error('Approval called question');
s.run.wait_kind='answer';s.run.pending_question={id:'q',question:'Which colour?',options:[]};html=s.runDetail();if(!html.includes('Waiting for your answer')||!html.includes('Send answer')||html.includes('data-agent-action="allow"'))throw Error('Question shows approval controls');if(agentLabel('succeeded',{})!=='Succeeded')throw Error('Agent contract changed');s.retire();""")


def test_saved_word_transcript_uses_coherent_speaker_passages_without_losing_timing(monkeypatch):
    from spl.personal.recipes.meeting_notes import meeting_notes

    words = [
        ("S1", 0, 0.2, "We"),
        ("S1", 0.25, 0.5, "will"),
        ("S1", 0.55, 0.8, "review."),
        ("S2", 1, 1.3, "Meet"),
        ("S2", 1.4, 1.6, "after"),
        ("S2", 1.7, 2, "review."),
        ("S2", 4, 4.2, "Agreed."),
    ]
    transcript = {
        "language": "en",
        "speakers": [{"id": "S1", "label": "Chair"}, {"id": "S2", "label": "Reviewer"}],
        "segments": [
            {"start": a, "end": b, "speaker": s, "text": t, "words": [{"start": a, "end": b, "text": t}]}
            for s, a, b, t in words
        ],
    }
    original = json.loads(json.dumps(transcript))
    calls = []

    def schema_action(schema):
        item = schema["properties"]["facts"]["items"]
        return (
            set(schema["required"]) == {"unclear_sources", "facts"}
            and item["additionalProperties"] is False
            and set(item["required"]) == {"kind", "text", "source", "quote"}
            and set(item["properties"]) == {"kind", "text", "source", "quote", "owner", "owner_quote", "deadline"}
            and all(
                item["properties"][field] == {"type": "string", "maxLength": 256}
                for field in ("owner", "owner_quote", "deadline")
            )
        )

    def generate(prompt, **kwargs):
        calls.append(prompt)
        assert "[00:00] Chair (S1): We will review." in prompt
        assert "[00:01] Reviewer (S2): Meet after review." in prompt
        assert "[00:04] Reviewer (S2): Agreed." in prompt
        assert "follow-up plan" in prompt and "conditions" in prompt
        assert schema_action(kwargs["schema"])
        return {
            "unclear_sources": [],
            "facts": [
                {"kind": "event", "text": "Review planned.", "source": 1, "quote": "We will review."},
                {"kind": "decision", "text": "Meet after review.", "source": 2, "quote": "Meet after review."},
                {
                    "kind": "action",
                    "text": "Schedule the follow-up",
                    "source": 2,
                    "quote": "Meet after review.",
                    "owner": "Reviewer",
                    "owner_quote": "Reviewer",
                    "deadline": "after review",
                },
            ],
        }

    models = SimpleNamespace(
        chat_info=lambda: {"profile_id": "pinned", "configuration": {"context_tokens": 8192}, "max_prompt_bytes": 8192},
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    result = meeting_notes(transcript=transcript, notes_language="en")
    assert len(calls) == 1 and transcript == original and result["transcript"] == original
    assert result["notes"]["actions"] == ["Reviewer: Schedule the follow-up (source timing: «after review»)"]
    assert len(result["passages"]) == 3 and result["passages"][1]["speaker"] == "S2"
    assert result["passages"][1]["words"] == [s["words"][0] for s in original["segments"][3:6]]
    js(
        """const {readableResult}=await import(ROOT_URI+'/task-result.js');const result="""
        + json.dumps({"notes": result["notes"], "transcript": original, "speakers": original["speakers"]})
        + """;const html=readableResult(result);if(!html.includes('Meet after review.')||html.includes('Reviewer</strong> Meet</p>'))throw Error('Notes still show one-word paragraphs');"""
    )


def test_owner_media_projection_checks_function_binding_and_task_scope(python_service):
    from .test_task_saved_results import saved
    from importlib.resources import files
    from spl.personal.database import encode

    s = python_service.service
    row = saved(s, task="image.generate", input={"prompt": "A shape"}, input_scope=["function", "accepted-function"])
    ref = s.media.ingest_output(files("spl.personal").joinpath("task_fixtures/foreground.png"), ("task", row["id"]))
    s.task_models._update(row["id"], output_media=[ref], model_license={"name": "MIT"}, profile_revision="exact")
    with s.store.transaction() as conn:
        conn.execute(
            "INSERT INTO python_tasks VALUES(?,?)",
            ("accepted-function", encode({"id": "accepted-function", "model_calls": [{"task_model_id": row["id"]}]})),
        )
    run = {"trace": [{"type": "tool_result", "task_id": "accepted-function"}]}
    result = s.agents.owner_results(run)
    assert len(result) == 1 and result[0]["media"][0]["media_ref"] == ref and result[0]["profile_revision"] == "exact"
    with s.agents.transaction():
        assert s.agents.owner_results(run) == result
    assert s.agents.owner_results({"trace": [{"type": "tool_result", "task_id": "other-function"}]}) == []
    s.task_models._update(row["id"], input_scope=["function", "other-function"])
    assert s.agents.owner_results(run) == []


def test_scoped_generation_requires_explicit_acceptance_and_never_grants_media(python_service, monkeypatch):
    import pytest
    from .test_task_saved_results import saved
    from spl.personal.database import encode
    from spl.personal.local_python.service import PythonFailure

    s = python_service.service
    row = saved(
        s,
        task="image.generate",
        input={"prompt": "Visible"},
        options={"seed": 42, "width": 512, "height": 512},
        input_scope=["function", "accepted-function"],
    )
    with s.store.transaction() as c:
        c.execute(
            "INSERT INTO python_tasks VALUES(?,?)",
            ("accepted-function", encode({"id": "accepted-function", "model_calls": [{"task_model_id": row["id"]}]})),
        )
    monkeypatch.setattr(s.media, "grant", lambda *a, **kw: pytest.fail("Settings reuse granted media"))
    with pytest.raises(PythonFailure):
        s.task_models.continue_input(row["id"], "image.generate")
    result = s.task_models.continue_input(row["id"], "image.generate", accept_scoped_settings=True)
    assert (
        result["input"] == {"prompt": "Visible"}
        and result["profile"] == row["profile_id"]
        and result["options"]["seed"] == 42
        and not result["media"]
    )
    s.task_models._update(row["id"], input_scope=["mcp", "connection"])
    with pytest.raises(PythonFailure):
        s.task_models.continue_input(row["id"], "image.generate", accept_scoped_settings=True)


def test_placement_never_recommends_an_unfit_or_unsupported_docker_option():
    js(
        """const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const s=new TaskWorkspace({},{});s.wizard={step:2,placement:'docker',scope:true,profile:{id:'birefnet',title:'BiRefNet Lite',tasks:{'image.remove_background':{}},engine:{id:'onnxruntime',min_release:'locked'},risk:{engine_tier:'B'},license_details:{commercial:'allowed'},placement:{host:{cpu:true}}},docker:{available:true,memory_bytes:8*2**30},plan:{runtime_memory_bytes:12.5*2**30,runtime_support:{docker:true,host:true}}};let html=s.installWizard();if(html.includes('In Docker · Recommended')||!html.includes('Does not fit this VM')||!html.includes('disabled'))throw Error('Unfit VM recommended');s.wizard.plan.runtime_memory_bytes=2**30;s.wizard.plan.runtime_support.docker=false;html=s.installWizard();if(html.includes('In Docker · Recommended')||!html.includes('Unavailable on this architecture'))throw Error('Unsupported runtime recommended');s.wizard.plan.runtime_support.docker=true;html=s.installWizard();if(!html.includes('In Docker · Recommended')||s.wizard.placement!=='docker')throw Error('Fit Docker lost or host silently selected');s.retire();"""
    )


def test_generate_only_import_does_not_inherit_edit_marketing():
    from spl.personal.task_catalog import profile_v2

    result = profile_v2(
        {
            "id": "import-custom",
            "title": "Custom",
            "kind": "task",
            "origin": "imported",
            "tasks": {"image.generate": {}},
            "good_for": ["Reference editing", "Protected-area mask"],
        }
    )
    assert result["good_for"] == ["Image generation"] and list(result["tasks"]) == ["image.generate"]


def test_inbox_and_scoped_image_actions_match_the_object_and_permissions():
    js("""const {ScheduleScreen}=await import(ROOT_URI+'/schedules10.js');const {imageResult}=await import(ROOT_URI+'/task-images.js');const s=new ScheduleScreen({session:{}},{route:()=> 'inbox'});s.data={settings:{execution:{available:false,message:'This page schedules Advanced VM requests'}},drafts:[],inbox:{questions:[],entries:[]}};const html=s.page();if(html.includes('saving a schedule')||html.includes('This page schedules')||!html.includes('before submitting a message'))throw Error('Inbox still schedules');
const row={id:'saved',task:'image.generate',source:'Function',input_scope:['function','f'],input:{prompt:'Visible saved prompt'},options:{seed:42},end_confirmed:true,result:{images:[{media:'media:image',width:512,height:512}]}};let result=imageResult(row);if(!result.includes('Reuse visible settings in a new owner task')||!result.includes('Visible saved prompt')||result.includes('data-tm="image-next"'))throw Error('Scoped result offers inaccessible continuation');row.input_scope=['mcp','connection'];result=imageResult(row);if(result.includes('data-tm="accept-settings"')||!result.includes('API-scoped settings cannot be copied'))throw Error('MCP settings silently promoted');""")


def test_text_file_source_survives_navigation_replace_remove_and_never_uploads_as_audio():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};const s=new TaskWorkspace({}, {owner:()=>1,owns:()=>true,render:()=>{}});s.selectTask('tts.speak');
const file={name:'Очень длинное русское имя заметки.md',size:24,arrayBuffer:async()=>new TextEncoder().encode('Первая заметка.').buffer};await s.change({id:'studio-files',dataset:{},files:[file]});if(s.files.length||s.options.text!=='Первая заметка.'||!s.inputSummary().includes(file.name))throw Error('Text source lost or became upload');s.saveDraft();s.selectTask('ocr.document');s.selectTask('tts.speak');if(!s.inputSummary().includes(file.name)||s.options.text!=='Первая заметка.')throw Error('Navigation lost source');await s.change({id:'studio-files',dataset:{},files:[{...file,name:'replacement.txt',arrayBuffer:async()=>new TextEncoder().encode('Replacement.').buffer}]});if(s.options.text!=='Replacement.'||s.inputSummary().includes(file.name))throw Error('Replace failed');await s.action('remove-text-source');if(s.options.text||s.options.textFile||s.inputSummary())throw Error('Remove left stale source');s.retire();""")


def test_chat_tool_failure_is_visible_before_expanding_trace_without_changing_agent_state():
    js(
        """const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');const m={id:'message',agent_run_id:'run',state:'succeeded',trace:[{type:'tool_start',name:'create_image'},{type:'tool_result',name:'create_image',task_id:'function-task',model_profiles:['exact-profile'],tool_view:{is_error:true,content:'Needs setup'}}]};const html=agentTurn(m,{}),fold=html.indexOf('<details class="chat-turn"');if(!html.slice(0,fold).includes('Tool failed · create_image')||!html.slice(0,fold).includes('#library/models?model=exact-profile')||!html.slice(0,fold).includes('#task/function-task')||m.state!=='succeeded')throw Error('Failed tool hidden by completed Agent');m.approval_run={pending:{id:'next',kind:'question',question:'Continue?'}};if(!agentTurn(m,{}).includes('Waiting for your answer · 0 approvals'))throw Error('Earlier tool hides current question');"""
    )
