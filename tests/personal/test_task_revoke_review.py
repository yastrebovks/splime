"""A revocation review describes the exact current scope without changing it."""

from copy import deepcopy
from .test_local_python import python_service as python_service
from .test_task_saved_results import saved
from .test_chat_ui2 import js


def test_review_distinguishes_engine_and_profile_decisions_and_keeps_work(python_service):
    service = python_service.service
    placements = service.placements
    value = {"placement": "host", "risk_tier": "B", "confirmations": ["host_not_isolated"], "engine_version": "v1.9.6"}
    engine = placements.choose("whisper.cpp", value)
    exact = placements.choose("whisper.cpp", {**value, "scope": "profile:whisper-base"})
    task = saved(service, placement_id=exact["id"], end_confirmed=False, state="unknown")
    # This legacy B decision cannot launch the native A runtime; it still
    # identifies the unfinished work that the owner is about to revoke.
    assert placements.resolve(service.local_ai.profile("whisper-base")) is None
    before = deepcopy(placements.list())
    broad = placements.review_revoke(engine["id"])
    narrow = placements.review_revoke(exact["id"])
    assert "whisper-base" not in {p["id"] for p in broad["profiles"]}
    assert [p["id"] for p in narrow["profiles"]] == ["whisper-base"]
    assert narrow["runs"] == [
        {"id": task["id"], "name": task["name"], "task": "asr.transcribe", "state": "unknown", "end_confirmed": False}
    ]
    assert not broad["runs"] and placements.list() == before
    assert service.task_models.status(task["id"])["state"] == "unknown"
    # This fixture has no dispatch: settle explicitly so teardown keeps its END invariant.
    service.task_models.cancel(task["id"])


def test_revoke_ui_requires_review_and_exact_confirm_and_discards_late_review():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
let calls=[],current=true,resolve;const owner={};
const plan={consent:{id:'exact',decided_at:0,engine:'whisper.cpp',scope:'profile:whisper-base',placement:'host',risk_tier:'B'},profiles:[],runs:[],generations:[],residents:[],setup:null,notice:'Saved results are kept.'};
const s=new TaskWorkspace({call:async(p,o)=>{calls.push([p,o]);return plan;}},{owner:()=>owner,owns:()=>current,render:()=>{}});
s.enter=async()=>{};await s.action('revoke','exact');
if(calls.length!==1||calls[0][1]||!s.revokeReview().includes('Revoke and stop affected work'))throw Error('Revocation happened before review');
await s.action('revoke-confirm','another');if(calls.length!==1)throw Error('A different consent was revoked');
await s.action('revoke-confirm','exact');if(calls.length!==2||calls[1][0]!=='/local-ai/runtimes/consents/exact/revoke')throw Error('Exact reviewed consent not revoked');
s.client.call=()=>new Promise(r=>resolve=r);const late=s.action('revoke','exact');current=false;resolve(plan);await late;
if(s.revokePlan)throw Error('Stale review replaced the current screen');""")
