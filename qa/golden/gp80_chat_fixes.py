#!/usr/bin/env python3
"""Stop proof and full-window conversation geometry in three browser engines."""

from contextlib import ExitStack
from pathlib import Path
from http.server import ThreadingHTTPServer
from threading import Thread
import os
import subprocess
import sys
from playwright.sync_api import sync_playwright, expect
from support import Personal, main, wait
from task_models_support import setup, note
from gp59_composer_focus import Stream
from gp53_remote_conversation import KEY
from spl.personal.desktop import handoff

ROOT = Path(__file__).resolve().parents[2]
SIZES = [(2560, 1440), (1920, 1080), (1366, 768), (1280, 720), (1024, 768), (900, 700), (683, 768), (390, 844)]


def check():
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "pythonpath=",
            "-q",
            "tests/personal/test_runtime_recovery.py",
            "tests/personal/test_agent_soft_pin.py",
            "tests/core/test_chat_settings_ux.py",
        ],
        cwd=ROOT,
        check=True,
    )
    Stream.turns = []
    Stream.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stream)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    observations = []
    targets = []
    try:
        with Personal() as app, sync_playwright() as pw, ExitStack() as stack:
            app.request("/experience/setup", {"step": 5, "action": "finish"})
            setup(app, "qwen3.5-4b")
            provider = app.request(
                "/chat-providers",
                {"name": "Geometry fixture", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": KEY},
            )
            local = app.request("/chats", {"backend": "local", "model": "qwen3.5-4b"})
            chats = []
            for title, text in [
                ("Short", "Brief question."),
                (
                    "A long conversation title that must wrap without changing the workspace width " * 2,
                    "A very long question. " * 100,
                ),
                ("Empty", ""),
            ]:
                c = app.request("/chats", {"backend": "remote", "provider_id": provider["id"], "model": "fixture"})
                c = app.request("/chats/" + c["id"], {"title": title}, method="PATCH")
                if text:
                    app.request("/chats/" + c["id"] + "/send", {"text": text})
                    wait(lambda: len(Stream.turns), lambda n: n > len(chats), seconds=5)
                    Stream.turns[-1].set()
                    wait(lambda: app.request("/chats/" + c["id"]), lambda c: not c["active"], seconds=10)
                chats.append(c)
            for engine in ["chrome", "firefox", "webkit"]:
                print("GP80 checking", engine, flush=True)
                browser = stack.enter_context(
                    (pw.chromium if engine == "chrome" else getattr(pw, engine)).launch(
                        headless=True,
                        **(
                            {"executable_path": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}
                            if engine == "chrome"
                            else {}
                        ),
                    )
                )
                context = browser.new_context(viewport={"width": 1440, "height": 1000}, color_scheme="dark")
                stack.callback(context.close)
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(handoff(app.home))
                page.get_by_role("heading", name="Home", exact=True).wait_for()

                def go(c=None):
                    page.goto(app.origin + "/#chat" + ("/" + c["id"] if c else ""))
                    page.locator('[data-render-key="conversation-' + c["id"] + '"]' if c else "#chat-create").wait_for()
                    page.wait_for_timeout(70)
                    if c is None and not page.locator(".personal-chat.is-creating").count():
                        page.get_by_role("button", name="New chat", exact=True).click()

                def geometry(label, width, height):
                    facts = page.evaluate(
                        """()=>{const p=document.querySelector('.personal-chat').getBoundingClientRect(),w=document.querySelector('.workspace').getBoundingClientRect(),s=getComputedStyle(document.querySelector('.workspace')),c=document.querySelector('#chat-message')?.getBoundingClientRect();return {width:p.width,available:w.width-parseFloat(s.paddingLeft)-parseFloat(s.paddingRight),overflow:document.documentElement.scrollWidth>innerWidth,composer:c?{top:c.top,bottom:c.bottom}:null}}"""
                    )
                    assert abs(facts["width"] - facts["available"]) <= 2, (engine, label, width, height, facts)
                    assert not facts["overflow"], (engine, label, width, height, facts)
                    if facts["composer"]:
                        assert facts["composer"]["top"] >= 0 and facts["composer"]["bottom"] <= height, (
                            engine,
                            label,
                            width,
                            height,
                            facts,
                        )
                    if width == 683:
                        assert page.locator(".local-sidebar").evaluate("(n)=>getComputedStyle(n).position") != "fixed"
                    return facts["width"]

                for width, height in SIZES:
                    print("GP80 geometry", engine, width, height, flush=True)
                    page.set_viewport_size({"width": width, "height": height})
                    widths = []
                    for c in [*chats, None]:
                        go(c)
                        widths.append(geometry("conversation" if c else "New chat", width, height))
                    assert max(widths) - min(widths) <= 2, (engine, width, widths)
                    observations.append(
                        {"browser": engine, "width": width, "height": height, "four_states_same_width": True}
                    )
                # Expanded New chat remains scrollable with the primary action reachable.
                page.set_viewport_size({"width": 900, "height": 600})
                go()
                page.get_by_label("Where to run").select_option("remote")
                page.locator("input[name=model]").fill("fixture")
                page.locator("textarea[name=system_prompt]").fill("A system prompt. " * 50)
                start = page.get_by_role("button", name="Start chat", exact=True)
                start.scroll_into_view_if_needed()
                box = start.bounding_box()
                assert box and 0 <= box["y"] and box["y"] + box["height"] <= 600
                page.set_viewport_size({"width": 1440, "height": 1000})
                go(local)
                page.get_by_role("button", name="Model settings", exact=True).click()
                panel = page.locator("#chat-model-settings")
                panel.locator("[data-chat-setting=context_tokens]").fill("16384")
                panel.locator("[data-chat-setting=run_on]").select_option("cpu")
                panel.get_by_role("button", name="Precise", exact=True).click()
                assert (
                    panel.locator("[data-chat-setting=context_tokens]").input_value() == "16384"
                    and panel.locator("[data-chat-setting=run_on]").input_value() == "cpu"
                )
                expect(panel.get_by_role("button", name="Precise", exact=True)).to_have_attribute(
                    "aria-pressed", "true"
                )
                panel.locator("[data-chat=settings-save]").click()
                expect(panel).not_to_be_visible()
                expect(page.get_by_text("Settings saved · applies to the next message", exact=True)).to_be_visible()
                expect(page.get_by_role("button", name="Model settings", exact=True)).to_be_focused()
                page.get_by_role("button", name="Model settings", exact=True).click()
                panel.locator("[data-chat-setting=temperature]").fill("3")
                panel.locator("[data-chat=settings-save]").click()
                expect(panel.get_by_role("alert")).to_be_visible()
                assert panel.locator("[data-chat-setting=temperature]").input_value() == "3"
                panel.locator("[data-chat-setting=temperature]").fill(".3")
                panel.locator("[data-chat=settings-save]").click()
                expect(panel).not_to_be_visible()
                menu = page.locator(".chat-menu")
                summary = menu.locator("summary")
                summary.click()
                expect(summary).to_have_attribute("aria-expanded", "true")
                page.locator("#route-title").click()
                assert not menu.evaluate("(n)=>n.open")
                summary.click()
                page.keyboard.press("Escape")
                assert not menu.evaluate("(n)=>n.open")
                summary.click()
                menu.get_by_role("menuitem", name="Rename", exact=True).click()
                assert not menu.evaluate("(n)=>n.open")
                page.get_by_role("dialog").get_by_role("button", name="Cancel", exact=True).click()
                expect(summary).to_be_focused()
                # Resize while a genuine local SSE provider holds a remote response open.
                go(chats[0])
                before = len(Stream.turns)
                c = app.request("/chats/" + chats[0]["id"] + "/send", {"text": "Stream during resize."})
                wait(lambda: len(Stream.turns), lambda n: n > before, seconds=5)
                go(chats[0])
                box = page.locator("#chat-message")
                box.fill("Unsaved draft")
                box.evaluate("n=>n.style.height='120px'")
                page.locator(".chat-menu summary").click()
                page.wait_for_timeout(800)
                preserved = {
                    "menu": page.locator(".chat-menu").evaluate("(n)=>n.open"),
                    "draft": box.input_value(),
                    "height": box.evaluate("n=>n.style.height"),
                }
                assert preserved == {"menu": True, "draft": "Unsaved draft", "height": "120px"}, (engine, preserved)
                for width, height in SIZES:
                    page.set_viewport_size({"width": width, "height": height})
                    page.wait_for_timeout(80)
                    geometry("streaming", width, height)
                    assert box.input_value() == "Unsaved draft"
                Stream.turns[-1].set()
                wait(lambda: app.request("/chats/" + chats[0]["id"]), lambda c: not c["active"], seconds=10)
                page.keyboard.press("Escape")
                page.evaluate(
                    Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js")).read_text()
                )
                assert not page.evaluate(
                    "async()=> (await axe.run(document)).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)}))"
                )
                assert not errors, (engine, errors)
                if engine == "chrome":
                    for width, theme in [(1440, "dark"), (375, "light")]:
                        page.set_viewport_size({"width": width, "height": 1000})
                        page.evaluate("(t)=>document.documentElement.dataset.theme=t", theme)
                        targets.append((f"gp80-chat-{width}-{theme}.png", page.screenshot()))
            output = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
            if os.environ.get("SPL_BROWSER_SCREENSHOTS", "1") == "1":
                for name, raw in targets:
                    if not (output / name).exists():
                        (output / name).write_bytes(raw)
    finally:
        for release in Stream.turns:
            release.set()
        server.shutdown()
        server.server_close()
        thread.join(3)
    note(
        80,
        {
            "geometry": observations,
            "streaming_resize": "PASS",
            "settings_and_menus": "PASS",
            "delayed_TERM_seconds": 10,
            "force_stop_and_end": "PASS",
            "soft_pin_and_recovery": "PASS",
            "axe_critical_serious": 0,
        },
    )


if __name__ == "__main__":
    main(80, check)
