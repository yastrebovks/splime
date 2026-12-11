"""Owner-observed media, replacement, preferences and PDF retry regressions."""

from pathlib import Path
import pytest
from PIL import Image
from spl.personal.task_media_worker import images, opaque_image
from .test_chat_ui2 import js
from .test_local_python import python_service as python_service


def test_model_lookup_does_not_copy_other_imports_and_observes_snapshot_changes():
    from types import SimpleNamespace
    from copy import deepcopy
    from spl.personal.local_ai import LocalAI
    from spl.personal.local_python.service import PythonFailure

    bundled = {"id": "bundled", "title": "Bundled"}
    imported = {
        "id": "own",
        "title": "Own image model",
        "files": [],
        "tasks": {"image.generate": {}},
        "kind": "task",
        "license": "Apache-2.0",
        "languages": ["en"],
    }
    ai = object.__new__(LocalAI)
    ai.model_owner = None
    ai.snapshot = {"profiles": [bundled]}

    def enumerate_imports(**kwargs):
        raise AssertionError("Single lookup enumerated all imported bundles")

    ai.imports = SimpleNamespace(profile_snapshot={"own": deepcopy(imported)}, profiles=enumerate_imports)
    assert ai.profile("bundled") is bundled
    first = ai.profile("own")
    first["tasks"].clear()
    assert ai.profile("own")["tasks"] == {"image.generate": {}}
    ai.imports.profile_snapshot = {"own": {**deepcopy(imported), "deleted": True}}
    assert ai.profile("own")["deleted"] is True  # historical tombstone stays addressable
    ai.imports.profile_snapshot = {}
    with pytest.raises(PythonFailure) as caught:
        ai.profile("own")
    assert caught.value.code == "missing_entity"


def test_model_storage_streaming_keeps_hardlink_and_symlink_accounting(tmp_path):
    import os
    from spl.personal.local_ai import LocalAI

    cache = tmp_path / "cache"
    cache.mkdir()
    nested = cache / "nested"
    nested.mkdir()
    first = cache / "weights.gguf"
    first.write_bytes(b"a" * 19)
    os.link(first, nested / "same-weights.gguf")
    (nested / "encoder.bin").write_bytes(b"b" * 23)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.bin").write_bytes(b"x" * 1000)
    (cache / "alias-file").symlink_to(outside / "private.bin")
    (cache / "alias-folder").symlink_to(outside, target_is_directory=True)
    (cache / "broken").symlink_to(tmp_path / "missing")
    ai = object.__new__(LocalAI)
    ai.cache = cache
    assert ai.storage_bytes() == 42
    (nested / "encoder.bin").write_bytes(b"c" * 7)
    assert ai.storage_bytes() == 26  # live sizes, no stale quota/readiness cache


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_rgb_runtime_sees_composited_visible_pixels_not_hidden_colours(tmp_path, mode):
    if mode == "RGBA":
        image = Image.new(mode, (3, 2), (255, 235, 41, 0))
        image.putpixel((1, 0), (0, 0, 0, 128))
        image.putpixel((2, 0), (20, 40, 60, 255))
    elif mode == "LA":
        image = Image.new(mode, (3, 2), (10, 0))
        image.putpixel((1, 0), (0, 128))
        image.putpixel((2, 0), (60, 255))
    else:
        image = Image.new("P", (3, 2), 0)
        image.putpalette([255, 235, 41, 0, 0, 0, 20, 40, 60] + [0] * 759)
        image.info["transparency"] = bytes([0, 128, 255])
        image.putpixel((1, 0), 1)
        image.putpixel((2, 0), 2)
    source = tmp_path / "source.png"
    image.save(source)
    original = source.read_bytes()
    result = images(source, tmp_path, "image/png", {}, 4194304)
    with Image.open(result["pages"][0]["path"]) as prepared:
        assert prepared.mode == "RGB" and prepared.size == (3, 2)
        assert prepared.getpixel((0, 0)) == (255, 255, 255)
        assert prepared.getpixel((1, 0)) == (127, 127, 127)
        assert prepared.getpixel((2, 0)) == ((60, 60, 60) if mode == "LA" else (20, 40, 60))
    assert source.read_bytes() == original


def test_opaque_colour_orientation_and_pixel_resize_contract(tmp_path):
    source = Image.new("RGB", (3, 2), (21, 42, 63))
    source.putpixel((0, 0), (255, 0, 0))
    exif = source.getexif()
    exif[274] = 6
    path = tmp_path / "oriented.png"
    source.save(path, exif=exif)
    with Image.open(path) as image:
        expected = opaque_image(image)
    result = images(path, tmp_path, "image/png", {}, 4194304)
    with Image.open(result["pages"][0]["path"]) as actual:
        assert actual.size == (2, 3) and actual.tobytes() == expected.tobytes()
    result = images(path, tmp_path, "image/png", {}, 2)
    assert result["pages"][0]["width"] * result["pages"][0]["height"] <= 2


def test_fresh_runtime_view_uses_full_managed_catalog_without_visiting_models():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#settings/advanced/runtimes'};
const profiles=[{id:'one',title:'Owner Flux A'},{id:'two',title:'Owner Flux B'}], calls=[];
const client={call:async path=>{calls.push(path);return {placements:[],docker:{},profile_titles:Object.fromEntries(profiles.map(p=>[p.id,p.title]))}},isSessionLoss:()=>false};
const s=new TaskWorkspace(client,{owner:()=>1,owns:()=>true,render:()=>{},route:()=> 'runtimes'});
await s.enter('runtimes');for(const [id,title] of [['one','Owner Flux A'],['two','Owner Flux B'],['missing','Unavailable profile · missing']]){
const html=s.runtimeConsent({scope:'profile:'+id,id:'consent-'+id,engine:'stable-diffusion.cpp',decided_at:1});if(!html.includes(title))throw Error('Indistinguishable consent: '+id);}
if(calls.join(',')!=='/local-ai/runtimes')throw Error('Fresh runtime names depend on Models');s.retire();""")


def test_cancelled_file_chooser_keeps_original_source_and_busy_guard():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};
const s=new TaskWorkspace({}, {render:()=>{},owner:()=>1,owns:()=>true,route:()=> 'studio/ocr.document'});
const file={name:'Original long source.pdf',size:10,type:'application/pdf'};s.activeTask='ocr.document';s.files=[file];s.media=[{media_ref:'same',pages:2}];s.options.pages='1-2';
await s.change({id:'studio-files',dataset:{},files:[]});if(s.files[0]!==file||s.media[0].media_ref!=='same'||s.options.pages!=='1-2')throw Error('Cancel erased source');
s.busy=true;await s.change({id:'studio-files',dataset:{},files:[{name:'replacement.pdf'}]});if(s.files[0]!==file)throw Error('Busy replacement accepted');s.retire();""")


def test_leaving_loading_studio_releases_old_requests_and_keeps_current_view():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#studio/ocr.document'};
let route='studio/ocr.document',requests=[];
const client={isSessionLoss:()=>false,call:(path,{signal}={})=>new Promise((resolve,reject)=>{
const request={path,signal,resolve,aborted:false};requests.push(request);
signal?.addEventListener('abort',()=>{request.aborted=true;reject(Error('obsolete request'));},{once:true});
})};
const s=new TaskWorkspace(client,{owner:()=>1,owns:()=>true,render:()=>{},route:()=>route});
const old=s.enter(route);s.options.pages='1-2';route='studio/vision.describe';location.hash='#'+route;
const current=s.enter(route);
if(requests.slice(0,2).some(r=>!r.aborted))throw Error('Leaving a loading view retained its HTTP requests');
requests[2].resolve([{id:'vision.describe',profiles:[]}]);requests[3].resolve([]);
await Promise.all([old,current]);
if(s.error||s.activeTask!=='vision.describe'||s.definitions[0].id!=='vision.describe')throw Error('Obsolete load replaced the current view');
if(s.drafts.get('ocr.document').options.pages!=='1-2')throw Error('Navigation erased the prior input draft');
s.retire();""")


def test_pdf_range_retry_retains_uploaded_source_and_finishes_progress():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#studio/ocr.document'};globalThis.history={replaceState:()=>{}};
let uploads=0,runs=0;const media={media_ref:'media:test',pages:2,filename:'document.pdf',media_type:'application/pdf',bytes:8};
const client={isSessionLoss:()=>false,call:async(path,options)=>{if(path==='/media/uploads'){uploads++;return{id:'upload',offset:0};}if(path.includes('/chunks'))return {};if(path.endsWith('/finish'))return media;if(path==='/task-models/run'){runs++;if(options.body.options.pages!=='1-2')throw Error('Bad range dispatched');return{id:'task',end_confirmed:true};}throw Error(path);}};
const s=new TaskWorkspace(client,{owner:()=>1,owns:()=>true,render:()=>{},route:()=> 'studio/ocr.document'});s.activeTask='ocr.document';s.files=[new File(['%PDF-fix'],'document.pdf',{type:'application/pdf'})];s.options.pages='1-3';
await s.run(1);if(s.progress||s.busy||uploads!==1||runs!==0||s.media[0]!==media||!s.inputError().includes('1–2'))throw Error('Invalid PDF lost state or progress');
s.options.pages='1-2';s.pagesError='';await s.run(1);if(uploads!==1||runs!==1||s.progress||s.files.length!==1)throw Error('Retry reuploaded unchanged file');s.retire();""")


def test_theme_is_home_scoped_and_rejects_invalid_values_without_browser_storage(store):
    from types import SimpleNamespace
    from spl.personal.experience import Experience
    from spl.personal.local_python.service import PythonFailure

    service = SimpleNamespace(store=store, local_python=SimpleNamespace(_mutation=lambda: None))
    appearance = Experience(service)
    assert appearance.preferences().get("theme", "dark") == "dark"
    appearance.preferences({"theme": "light"})
    assert Experience(service).preferences()["theme"] == "light"
    for invalid in ["system-and-extra-data", [], {}, True]:
        with pytest.raises(PythonFailure):
            appearance.preferences({"theme": invalid})
    assert Experience(service).preferences()["theme"] == "light"
    appearance.preferences({"theme": "dark"})
    assert Experience(service).preferences()["theme"] == "dark"


def test_pdf_range_failure_states_exact_boundary_and_worker_checks_decoded_count(tmp_path, monkeypatch):
    from spl.personal.task_contracts import validate_pages
    from spl.personal.local_python.service import PythonFailure
    from spl.personal.task_media_worker import PageRangeError

    with pytest.raises(PythonFailure) as caught:
        validate_pages("1-3", 2)
    assert caught.value.details == {"field": "options.pages", "page_count": 2}
    assert "1–2" in caught.value.public_message
    import sys
    from types import SimpleNamespace

    class Document:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def __len__(self):
            return 2

        def __getitem__(self, index):
            assert index in (0, 1)
            return SimpleNamespace(
                get_size=lambda: (10, 10),
                close=lambda: None,
                render=lambda **k: SimpleNamespace(
                    to_pil=lambda: Image.new("RGB", (10, 10), "white"), close=lambda: None
                ),
            )

    monkeypatch.setitem(sys.modules, "pypdfium2", SimpleNamespace(PdfDocument=lambda source: Document()))
    pdf = tmp_path / "document.pdf"
    with pytest.raises(PageRangeError) as caught:
        images(pdf, tmp_path, "application/pdf", {"pages": "1-3"}, 4194304)
    assert caught.value.page_count == 2
    result = images(pdf, tmp_path, "application/pdf", {"pages": "1-2"}, 4194304)
    assert result["document_pages"] == 2 and [p["index"] for p in result["pages"]] == [1, 2]


def test_vision_preparation_is_scoped_media_work_with_end_and_zero_inference(python_service, monkeypatch, tmp_path):
    from threading import Event
    from .test_task_saved_results import saved

    s = python_service.service
    tasks = s.task_models
    path = tmp_path / "prepared.png"
    Image.new("RGB", (3, 2), "white").save(path)
    row = saved(
        s,
        task="vision.describe",
        profile_id="qwen3.5-4b",
        engine="llama.cpp",
        state="queued",
        result=None,
        end_confirmed=False,
        input_preparation=True,
        input={"images": ["scoped-source"], "prompt": "Prepare"},
        options={},
    )
    tasks.cancels[row["id"]] = Event()
    admitted = []
    monkeypatch.setattr(s.local_ai, "model", lambda _: {})
    monkeypatch.setattr(tasks, "_admit", lambda _, demand: admitted.append(demand))
    monkeypatch.setattr(
        tasks, "_prepare", lambda *a: {"pages": [{"index": 1, "path": str(path), "width": 3, "height": 2}]}
    )
    monkeypatch.setattr(tasks, "_vision", lambda *a: pytest.fail("Preparation dispatched inference"))
    tasks._run(row["id"], None)
    result = tasks.status(row["id"])
    assert result["end_confirmed"] and result["state"] == "succeeded" and result["result"] is None
    assert result["usage"] == {"images": 1} and len(result["prepared_media"]) == 1
    assert admitted[0]["memory_bytes"] == 640 << 20
    assert "no inference" in result["phase"]
    output = s.media.resolve(result["prepared_media"][0], ("task", row["id"]))
    assert output["media_type"] == "image/png" and (output["width"], output["height"]) == (3, 2)
    from spl.personal.local_python.service import PythonFailure

    with pytest.raises(PythonFailure):
        s.media.resolve(result["prepared_media"][0], ("agent", "other-run"))


def test_theme_does_not_cross_installations(store, tmp_path):
    from types import SimpleNamespace
    from spl.personal import PersonalStore, new_id
    from spl.personal.experience import Experience

    first = Experience(SimpleNamespace(store=store))
    first.preferences({"theme": "light"})
    other = PersonalStore(tmp_path / "other", *(new_id() for _ in range(3)), reserve_bytes=0)
    try:
        second = Experience(SimpleNamespace(store=other))
        assert second.preferences().get("theme", "dark") == "dark"
        second.preferences({"theme": "dark"})
        assert first.preferences()["theme"] == "light"
    finally:
        other.close()


from .test_local_control import local as local


@pytest.mark.asyncio
async def test_selected_theme_bootstraps_before_paint_without_changing_asset_identity(local):
    import json
    from html.parser import HTMLParser
    from importlib.resources import files

    class Tags(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags = []

        def handle_starttag(self, tag, attrs):
            self.tags.append((tag, dict(attrs)))

    service, auth, _, app = local
    raw = files("spl.personal").joinpath("console/local.html").read_bytes()
    for theme in ["light", "dark"]:
        service.experience.preferences({"theme": theme})
        client = app.test_client()
        headers = {"Host": "127.0.0.1:18903"}
        response = await client.get("/", headers=headers)
        assert response.status_code == 200 and await response.get_data() == raw
        tags = Tags()
        tags.feed(raw.decode())
        order = tags.tags
        first_script = next(i for i, (tag, _) in enumerate(order) if tag == "script")
        script = order[first_script][1]
        assert script["src"] == "/appearance.js" and not {"async", "defer", "type"} & script.keys()
        assert first_script < next(
            i for i, (tag, attrs) in enumerate(order) if tag == "link" and attrs.get("rel") == "stylesheet"
        )
        assert first_script < next(i for i, (tag, _) in enumerate(order) if tag == "body")
        bootstrap = await client.get(script["src"], headers=headers)
        assert bootstrap.status_code == 200 and bootstrap.mimetype == "text/javascript"
        assert bootstrap.headers["Cache-Control"] == "no-store"
        assert bootstrap.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        source = (await bootstrap.get_data()).decode()
        js(
            "globalThis.document={documentElement:{dataset:{}}};"
            + source
            + "if(document.documentElement.dataset.theme!=="
            + json.dumps(theme)
            + "||document.documentElement.dataset.installation!=="
            + json.dumps(auth.installation)
            + ')throw Error("Pre-paint preference was not restored");'
        )
        denied = await client.get(script["src"], headers={**headers, "Sec-Fetch-Site": "cross-site"})
        assert denied.status_code == 403


@pytest.mark.asyncio
async def test_overhead_counts_home_session_checks_without_polling_model_or_agent(local):
    from .test_local_control import login

    _, auth, _, app = local
    client, headers = await login(app, auth)
    first = (await (await client.get("/personal/v1/diagnostics/overhead", headers=headers)).get_json())["data"]
    for _ in range(3):
        response = await client.get("/personal/v1/session", headers=headers)
        assert response.status_code == 200
    final = (await (await client.get("/personal/v1/diagnostics/overhead", headers=headers)).get_json())["data"]
    assert final["session_checks"] - first["session_checks"] == 3
    assert final["maintenance_polls"] == first["maintenance_polls"] == {"models": 0, "agents": 0}


def test_task_thread_start_failure_has_known_end_no_holds_and_no_replay(python_service, monkeypatch):
    from spl.personal.local_python.service import PythonFailure
    from spl.personal.validation import new_id
    from .test_task_media import uploaded, wav

    s = python_service.service
    tasks = s.task_models
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready", "hash_verified": True, "placement": "host"})
    monkeypatch.setattr(s.placements, "resolve", lambda _: {"id": new_id(), "placement": "host", "accelerator": "cpu"})

    class UnavailableThread:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            raise RuntimeError("No thread available")

    monkeypatch.setattr("spl.personal.task_models.Thread", UnavailableThread)
    obj = uploaded(s.media, wav(), scope=("owner", s.store.owner_id))
    operation = new_id()
    request = {
        "task": "asr.transcribe",
        "profile": "whisper-base",
        "operation_id": operation,
        "input": {"audio": obj["media_ref"]},
    }
    with pytest.raises(PythonFailure) as caught:
        tasks.run(request)
    assert caught.value.code == "task_start_unavailable" and caught.value.status == 503
    assert not tasks.threads and not tasks.guards and not tasks.holds
    result = tasks.run(request)
    assert result["end_confirmed"] and result["state"] == "failed" and not result["dispatched"]
    assert tasks.run(request)["id"] == result["id"] and len(tasks.list()) == 1


def test_removing_one_transferred_source_preserves_other_sources():
    js(
        """const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};const s=new TaskWorkspace({isSessionLoss:()=>false},{owner:()=>1,owns:()=>true,render:()=>{},route:()=> 'studio/vision.describe'});s.activeTask='vision.describe';s.media=[{media_ref:'one',filename:'One.png',media_type:'image/png'},{media_ref:'two',filename:'Two.png',media_type:'image/png'}];await s.action('remove-input','0');if(s.media.length!==1||s.media[0].media_ref!=='two')throw Error('Removing one transferred source erased the batch');s.retire();"""
    )


def test_task_service_closing_during_acceptance_never_starts_or_joins_unstarted_thread(python_service, monkeypatch):
    from spl.personal.local_python.service import PythonFailure
    from spl.personal.validation import new_id
    from .test_task_media import uploaded, wav

    s = python_service.service
    tasks = s.task_models
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready", "hash_verified": True, "placement": "host"})
    monkeypatch.setattr(s.placements, "resolve", lambda _: {"id": new_id(), "placement": "host", "accelerator": "cpu"})

    class NeverStarted:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            pytest.fail("Task started after close")

        def join(self, *a):
            pytest.fail("Unstarted thread was joined")

    monkeypatch.setattr("spl.personal.task_models.Thread", NeverStarted)
    obj = uploaded(s.media, wav(), scope=("owner", s.store.owner_id))
    with pytest.raises(PythonFailure) as caught:
        tasks.run(
            {
                "task": "asr.transcribe",
                "profile": "whisper-base",
                "operation_id": new_id(),
                "input": {"audio": obj["media_ref"]},
            },
            on_accepted=lambda _: tasks.close(),
        )
    assert caught.value.code == "task_start_unavailable"
    assert not tasks.threads and not tasks.cancels and not tasks.holds
    assert tasks.list()[0]["end_confirmed"] and not tasks.list()[0]["dispatched"]


def test_unknown_agent_waits_for_exact_preparation_end_without_refund_or_replay(python_service, monkeypatch):
    from .test_agents import approve, publish
    from .test_task_saved_results import saved

    s = python_service.service
    a = approve(s, publish(s))
    run = s.agents._new_run(s.agents._pin(a), "image", caller={"kind": "owner"})
    child = saved(
        s,
        task="vision.describe",
        profile_id="qwen3.5-4b",
        engine="llama.cpp",
        state="unknown",
        end_confirmed=False,
        input_preparation=True,
    )
    run.update(state="unknown", end_confirmed=False, active={"kind": "task_model", "id": child["id"]})
    run["usage"]["tokens"] = 17
    s.agents._save(run)
    monkeypatch.setattr(s.agents, "_launch", lambda _: pytest.fail("Unknown work replayed"))
    s.agents._reconcile_sandbox_end()
    assert not s.agents.status(run["id"])["end_confirmed"]
    s.task_models._update(child["id"], state="interrupted", end_confirmed=True, exit_confirmed=True)
    s.agents._reconcile_sandbox_end()
    final = s.agents.status(run["id"])
    assert final["state"] == "unknown" and final["end_confirmed"] and final["active"] is None
    assert final["usage"]["tokens"] == 17


def test_partial_batch_upload_retry_includes_every_selected_file_once():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#studio/vision.describe'};globalThis.history={replaceState:()=>{}};
let failed=false;const starts=[],finishes=[],runs=[];const client={isSessionLoss:()=>false,call:async(path,o)=>{if(path==='/media/uploads'){const name=o.body.filename;starts.push(name);if(name==='two.png'&&!failed){failed=true;throw Error('Temporary connection loss');}return{id:name,offset:0};}if(path.includes('/chunks'))return {};if(path.endsWith('/finish')){const name=path.split('/')[3];finishes.push(name);return{media_ref:name,filename:name,media_type:'image/png'};}if(path==='/task-models/run'){runs.push(o.body);return{id:'accepted',end_confirmed:true};}throw Error(path);}};
const s=new TaskWorkspace(client,{owner:()=>1,owns:()=>true,render:()=>{},route:()=> 'studio/vision.describe'});s.activeTask='vision.describe';s.files=[new File(['one'],'one.png',{type:'image/png'}),new File(['two'],'two.png',{type:'image/png'})];
try{await s.run(1);throw Error('Expected interrupted upload');}catch(e){if(e.message!=='Temporary connection loss')throw e;}
if(runs.length||s.files.length!==2)throw Error('Partial upload was dispatched or input lost');await s.run(1);
if(runs.length!==1||runs[0].input.images.join(',')!=='one.png,two.png')throw Error('Retry dispatched only the uploaded prefix');if(starts.filter(n=>n==='one.png').length!==1||finishes.length!==2)throw Error('Unchanged completed upload repeated');s.retire();""")


def test_background_model_receives_visible_pixels_and_preserves_input_alpha(tmp_path, monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    from spl.personal import task_onnx_worker as worker

    source = tmp_path / "source.png"
    image = Image.new("RGBA", (2, 1), (255, 235, 41, 0))
    image.putpixel((1, 0), (20, 40, 60, 255))
    image.save(source)
    original = source.read_bytes()
    seen = []

    class Model:
        def get_inputs(self):
            return [SimpleNamespace(name="pixels")]

        def run(self, _, feed):
            seen.append(feed["pixels"])
            return [np.zeros((1, 1, 1024, 1024), dtype=np.float32)]

    monkeypatch.setattr(worker, "session", lambda *a, **k: Model())
    result = worker.remove_background(
        {
            "images": [str(source)],
            "max_pixels": 1024,
            "components": {"weights": "fixed"},
            "output_directory": str(tmp_path),
            "progress_path": str(tmp_path / "progress.json"),
        }
    )
    expected = (np.ones(3) - np.array([0.485, 0.456, 0.406])) / np.array([0.229, 0.224, 0.225])
    np.testing.assert_allclose(seen[0][0, :, 0, 0], expected, atol=1e-5)
    assert source.read_bytes() == original and result["images"][0]["checks"]["existing_transparency_preserved"]
    with Image.open(result["images"][0]["image"]) as output:
        assert output.getpixel((0, 0))[3] == 0
