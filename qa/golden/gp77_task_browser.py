#!/usr/bin/env python3
"""Bounded three-engine browser smoke; six screenshots, never media/results."""

from pathlib import Path
from contextlib import ExitStack
import json
import os
import re
from support import Personal, main, operation
from task_models_support import setup, note, FIXTURES
from spl.personal.desktop import handoff
from playwright.sync_api import sync_playwright, expect

AXE = Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js"))
MICROPHONE_SOURCE = """(() => {
 const devices=navigator.mediaDevices;if(!devices)return;
 window.__gp77MicrophoneRequests=0;window.__gp77MicrophoneFixture=true;
 Object.defineProperty(Object.getPrototypeOf(devices),'getUserMedia',{configurable:true,value:async()=>{
  window.__gp77MicrophoneRequests++;
  const context=new AudioContext(),oscillator=context.createOscillator(),destination=context.createMediaStreamDestination();
  window.__gp77MicrophoneSource={context,oscillator,stream:destination.stream};
  oscillator.connect(destination);oscillator.start();await context.resume();return destination.stream;
 }});
 const engine=__ENGINE__,supported=MediaRecorder.isTypeSupported.bind(MediaRecorder);
 if(engine==='firefox'||engine==='webkit')MediaRecorder.isTypeSupported=t=>!t.startsWith('audio/webm')&&(engine!=='webkit'||!t.startsWith('audio/ogg'))&&supported(t);
})();"""


def check(engines=None):
    engines = engines or ["chrome", "firefox", "webkit"]
    assert AXE.is_file(), "Use the existing pinned axe-core script; no automatic download."
    observations = []
    screens = []
    targets = []
    with sync_playwright() as pw, ExitStack() as stack:
        for engine_name in engines:
            browser = stack.enter_context(
                (pw.chromium if engine_name == "chrome" else getattr(pw, engine_name)).launch(
                    headless=True,
                    **(
                        {"executable_path": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}
                        if engine_name == "chrome"
                        else {}
                    ),
                )
            )
            for width, theme in [(1440, "dark"), (375, "light")]:
                print("GP77 checking", engine_name, width, theme, flush=True)
                app = stack.enter_context(Personal())
                app.request("/experience/setup", {"step": 5, "action": "finish"})
                setup(app, "qwen3.5-4b")
                setup(app, "pyannote-3.0-campplus")
                setup(app, "glm-ocr")
                chat = app.request("/chats", {"backend": "local", "model": "qwen3.5-4b"})
                context = browser.new_context(viewport={"width": width, "height": 1000}, color_scheme=theme)
                stack.callback(context.close)
                page = context.new_page()
                errors = []
                sends = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                # Bind only the microphone source before app modules load in
                # every document; keep the browser's recorder and native clicks.
                page.add_init_script(MICROPHONE_SOURCE.replace("__ENGINE__", json.dumps(engine_name)))
                page.on(
                    "request",
                    lambda request: (
                        sends.append(True) if "/chats/" in request.url and request.url.endswith("/send") else None
                    ),
                )
                page.goto(handoff(app.home))
                page.get_by_role("heading", name="Home", exact=True).wait_for()
                page.evaluate("(theme)=>document.documentElement.dataset.theme=theme", theme)

                def go(route, title):
                    page.goto(app.origin + "/#" + route)
                    heading = page.locator("#route-title")
                    expect(heading).to_have_text("Chat" if route.startswith("chat/") else title)
                    if route.startswith("chat/"):
                        expect(page.locator("#chat-transcript")).to_have_attribute(
                            "data-chat-id", route.split("/", 1)[1]
                        )
                    else:
                        expect(heading).to_be_focused()
                    page.get_by_role("heading", name=title, exact=True).first.wait_for()

                def axe(label):
                    page.evaluate(AXE.read_text())
                    violations = page.evaluate(
                        "async()=> (await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21aa']}})).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>({id:v.id,impact:v.impact,targets:v.nodes.map(n=>n.target)}))"
                    )
                    assert not violations, {
                        "browser": engine_name,
                        "width": width,
                        "screen": label,
                        "violations": violations,
                    }
                    observations.append(
                        {"browser": engine_name, "width": width, "theme": theme, "screen": label, "critical_serious": 0}
                    )

                go("chat/" + chat["id"], "New chat")
                page.locator("#chat-message").fill("Keep draft text")
                expect(page.get_by_text("Draft saved on this computer.", exact=True).first).to_be_visible(timeout=10000)
                page.reload()
                expect(page.locator("#chat-message")).to_have_value("Keep draft text")
                assert not sends, "Reloaded draft must not send a message"
                go("library/models", "Models")
                page.get_by_role("button", name="Import a model", exact=True).click()
                try:
                    expect(page.get_by_role("heading", name="Import a model", exact=True)).to_be_visible(timeout=10000)
                except AssertionError:
                    print(
                        "GP77 import state",
                        json.dumps({"errors": errors, "body": page.locator("main").inner_text()[:2500]}),
                        flush=True,
                    )
                    raise
                page.get_by_role("combobox", name="Source", exact=True).select_option("bundle")
                page.get_by_role("combobox", name="Adapter contract", exact=True).select_option("flux2-klein-4b-q4")
                bounds = page.locator("main select,main input,main textarea").evaluate_all(
                    "nodes=>nodes.filter(n=>n.getClientRects().length).map(n=>{const r=n.getBoundingClientRect(),c=n.closest('.local-card').getBoundingClientRect();return {label:n.closest('label')?.textContent.slice(0,60)||n.id,left:r.left,right:r.right,cardLeft:c.left,cardRight:c.right,fits:r.left>=c.left+12&&r.right<=c.right-12}})"
                )
                assert bounds and all(control["fits"] for control in bounds), {
                    "browser": engine_name,
                    "width": width,
                    "import_control_bounds": bounds,
                }
                axe("import-bundle-bounds")
                page.get_by_role("button", name="Back to models", exact=True).click()
                page.get_by_label("Search models and tasks").fill("расшифровать")
                page.wait_for_timeout(300)
                expect(page.locator(".task-model-card")).to_have_count(5)
                for name in [
                    "Whisper base",
                    "Whisper small",
                    "Whisper large-v3-turbo",
                    "GigaAM v3 e2e · int8",
                    "NVIDIA Parakeet TDT 0.6B v3 · int8",
                ]:
                    expect(page.get_by_role("heading", name=name, exact=True)).to_have_count(1)
                assert page.evaluate("document.activeElement.id") == "task-model-query", {
                    "browser": engine_name,
                    "width": width,
                    "focus": page.evaluate("document.activeElement.id"),
                }
                page.keyboard.press("Meta+k")
                query = page.get_by_role("combobox", name="Search Personal")
                query.fill("распознать")
                page.wait_for_timeout(300)
                assert page.get_by_role("option").count() > 0
                page.keyboard.press("ArrowDown")
                axe("command-palette")
                page.keyboard.press("Escape")
                assert page.evaluate("document.activeElement.id") == "task-model-query", {
                    "browser": engine_name,
                    "width": width,
                    "focus": page.evaluate("document.activeElement.id"),
                }
                go("library/models?task=asr.transcribe", "Models")
                card = page.locator(".task-model-card").filter(has_text="Whisper base").first
                # Attribute a missing-toolkit Docker display to a fixture, not
                # a claim about NVIDIA hardware on this Mac.
                facts = {
                    "available": False,
                    "memory_bytes": 8 << 30,
                    "nvidia_runtime": False,
                    "reason": "Docker isn't running. Start Docker Desktop, then choose Check again.",
                    "gpu_reason": "Install NVIDIA Container Toolkit, then choose Check again.",
                }

                def missing_docker(route):
                    route.fulfill(
                        headers={
                            "X-SPL-Installation": app.session["installation_id"],
                            "X-SPL-Generation": app.headers["X-SPL-Generation"],
                        },
                        json={
                            "schema_version": 1,
                            "installation_id": app.session["installation_id"],
                            "generation": app.headers["X-SPL-Generation"],
                            "revision": 1,
                            "data": facts,
                        },
                    )

                page.route("**/personal/v1/local-ai/docker", missing_docker)
                card.get_by_role("button", name="Set up", exact=True).click()
                page.get_by_role("button", name="Continue", exact=True).click()
                assert page.get_by_role("radio", name=re.compile("In Docker")).is_checked()
                assert page.get_by_role("button", name="Continue", exact=True).is_disabled()
                assert page.get_by_text(
                    "Install NVIDIA Container Toolkit, then choose Check again.", exact=True
                ).is_visible()
                axe("placement-unavailable")
                page.unroute("**/personal/v1/local-ai/docker", missing_docker)
                page.get_by_role("button", name="Check again", exact=True).click()
                page.get_by_role("radio", name=re.compile("On this computer")).check()
                page.get_by_role("button", name="Continue", exact=True).click()
                assert page.get_by_role(
                    "button", name=re.compile("^(Download and set up|Set up using cached files)$")
                ).is_disabled()
                page.get_by_label(
                    "I understand this runtime is not isolated and I accept the risk.", exact=True
                ).check()
                axe("host-confirmation")
                page.get_by_role("button", name=re.compile("^(Download and set up|Set up using cached files)$")).click()
                card = page.locator(".task-model-card").filter(has_text="Whisper base").first
                card.get_by_role("link", name="Try in Studio", exact=True).wait_for(timeout=120000)
                card.get_by_role("link", name="Try in Studio", exact=True).click()
                page.get_by_role("heading", name="Transcribe", exact=True).first.wait_for()
                page.locator("#studio-files").set_input_files(FIXTURES / "two-speakers-en.wav")
                expect(page.get_by_label("Language", exact=True).locator("option[value=ja]")).to_have_count(1)
                page.get_by_label("Language", exact=True).select_option("en")
                page.get_by_label("Find speakers", exact=True).check()
                page.get_by_role("button", name="Run transcribe", exact=True).click()
                page.get_by_text("Completed", exact=True).wait_for(timeout=120000)
                assert len(page.locator(".task-result-text").inner_text()) > 10
                player = page.locator("#studio-player")
                expectations = page.locator("[data-tm=seek]")
                assert expectations.count() > 0
                expectations.first.click()
                assert player.evaluate("n=>n.currentTime") >= 0
                page.locator("summary").filter(has_text=re.compile("^Speaker names$")).click()
                page.locator("[data-tm-speaker]").first.fill("Meeting host")
                page.get_by_role("button", name="Save speaker names", exact=True).click()
                expect(page.locator(".task-result-text")).to_contain_text("Meeting host")
                run_id = page.url.split("run=")[-1]
                assert app.request("/task-models/" + run_id)["result"]["speakers"][0]["label"] == "Meeting host"
                axe("transcription-result")
                page.locator("summary").filter(has_text=re.compile("^Export$")).click()
                with page.expect_download() as downloaded:
                    page.get_by_role("menuitem", name="SRT", exact=True).click()
                assert downloaded.value.suggested_filename.endswith(".srt")
                before = len(sends)
                page.get_by_role("button", name="Insert into Chat", exact=True).click()
                page.locator("#chat-message").wait_for()
                draft = page.locator("#chat-message").input_value()
                assert draft.startswith("Keep draft text") and len(draft) > 30 and len(sends) == before
                page.locator("#chat-message").fill("Editable result stays here")
                axe("chat-attachments")
                page.get_by_text("Attach files or dictate", exact=True).click()
                page.locator("#chat-attachment").set_input_files(FIXTURES / "kokoro-en-0.wav")
                page.get_by_role("button", name="Transcribe", exact=True).click()
                page.locator(".chat-task-card").wait_for()
                assert "#chat/" in page.url
                expect(page.locator("#chat-message")).to_have_value(
                    re.compile(r"^Editable result stays here[\s\S]{11,}$"), timeout=120000
                )
                assert (
                    len(sends) == before
                    and page.locator(".chat-task-card").get_by_role("link", name="Open in Studio", exact=True).count()
                    == 1
                )
                axe("chat-task-card")
                go("studio/asr.transcribe", "Transcribe")
                # Native MediaRecorder with a generated local tone substitutes only the microphone source.
                assert page.evaluate("window.__gp77MicrophoneFixture===true")
                page.get_by_role("button", name="Record microphone", exact=True).click()
                try:
                    expect(page.get_by_role("button", name="Stop recording", exact=True)).to_be_visible(timeout=30000)
                except AssertionError:
                    probe = page.evaluate(
                        "()=>({requests:window.__gp77MicrophoneRequests,context:window.__gp77MicrophoneSource?.context.state,tracks:window.__gp77MicrophoneSource?.stream.getTracks().map(t=>t.readyState),heading:document.querySelector('#route-title')?.textContent,focus:document.activeElement?.id,alerts:[...document.querySelectorAll('[role=alert]')].map(n=>n.textContent.slice(0,512)),types:['audio/webm;codecs=opus','audio/ogg;codecs=opus','audio/mp4'].map(t=>[t,MediaRecorder.isTypeSupported(t)])})"
                    )
                    print("GP77 microphone probe", engine_name, width, json.dumps(probe), flush=True)
                    raise
                page.wait_for_timeout(1100)
                page.get_by_role("button", name="Stop recording", exact=True).click()
                assert page.evaluate("window.__gp77MicrophoneRequests") == 1
                recorded = "microphone." + {"chrome": "webm", "firefox": "ogg", "webkit": "mp4"}[engine_name]
                page.get_by_text(recorded, exact=False).wait_for()
                assert page.evaluate(
                    "window.__gp77MicrophoneSource.stream.getAudioTracks().every(t=>t.readyState==='ended')"
                )
                page.evaluate(
                    "async()=>{const source=window.__gp77MicrophoneSource;if(source.context.state!=='closed'){source.oscillator.stop();await source.context.close();}delete window.__gp77MicrophoneSource;}"
                )
                assert page.locator("#studio-player").count() == 1
                axe("microphone-recording")
                page.get_by_label("Find speakers", exact=True).uncheck()
                page.get_by_role("button", name="Run transcribe", exact=True).click()
                page.get_by_text("Completed", exact=True).wait_for(timeout=120000)
                axe("recorded-media-result")
                go("studio/ocr.document", "Read text")
                page.locator("#studio-files").set_input_files(FIXTURES / "document.pdf")
                page.get_by_role("button", name="Run read text", exact=True).click()
                page.get_by_text("Completed", exact=True).wait_for(timeout=120000)
                page.locator(".task-page-result img").first.wait_for()
                assert page.locator(".task-page-result").count() > 0
                assert page.locator(".task-page-result img").first.evaluate("n=>n.complete&&n.naturalWidth>0")
                assert "729314" in page.locator(".task-page-results").inner_text()
                axe("ocr-pages")
                for route, title in [
                    ("studio/ocr.document", "Read text"),
                    ("studio/audio.diarize", "Find speakers"),
                    ("studio/vision.describe", "Describe image"),
                    ("library/recipes", "Recipes"),
                    ("settings/advanced/runtimes", "Model runtimes"),
                    ("library/functions?new=1", "Functions"),
                    ("library/agents?new=1", "Agents"),
                ]:
                    go(route, title)
                    if route == "library/functions?new=1":
                        page.locator("summary").filter(has_text=re.compile("^Model access$")).click()
                        page.get_by_label("Allow this Function to call local models", exact=True).check()
                        page.locator("summary").filter(has_text=re.compile("^Transcribe$")).click()
                        page.get_by_label("Allow transcribe", exact=True).check()
                    if route == "library/agents?new=1":
                        page.get_by_role("tab", name="Task tools", exact=True).click()
                    axe(route)
                # No task or attachment body is ever captured as evidence.
                final_route, final_title = ("library/models", "Models") if width == 1440 else ("studio", "Studio")
                go(final_route, final_title)
                axe(final_route)
                assert not errors, {"browser": engine_name, "width": width, "page_errors": errors}
                assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth"), {
                    "browser": engine_name,
                    "width": width,
                    "horizontal_overflow": True,
                }
                if os.environ.get("SPL_BROWSER_SCREENSHOTS", "1") == "1":
                    targets.append((f"gp77-{engine_name}-{width}-{theme}.png", page))
        output = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        output.mkdir(parents=True, exist_ok=True)
        # Capture only after the entire matrix passes; reuse unchanged round
        # evidence if a later non-UI gate failure requires a complete rerun.
        for name, page in targets:
            if not (output / name).exists():
                screens.append((name, page.screenshot(full_page=False)))
        for name, raw in screens:
            (output / name).write_bytes(raw)
    note(
        77,
        {
            "engines": engines,
            "complete_matrix": engines == ["chrome", "firefox", "webkit"],
            "checks": observations,
            "screenshots": len(screens),
            "journeys": "UJ1–UJ5; missing NVIDIA toolkit is an attributed UI fixture; actual Linux CUDA remains manual",
            "new_screens": True,
        },
    )


if __name__ == "__main__":
    main(77, check)
