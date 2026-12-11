#!/usr/bin/env python3
"""Iteration 2 screens and actual keyboard/approval actions, no external requests."""

from pathlib import Path
from threading import Thread
from http.server import ThreadingHTTPServer
import json
import os
import time
from playwright.sync_api import sync_playwright, expect
from support import Personal, wait
from model_support import prepare, PROFILE
from agent_support import publish, tool
from gp53_remote_conversation import Stub, KEY
from spl.personal.desktop import handoff

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"]).resolve()
AXE = Path(os.environ["SPL_AXE_MODULE"]).read_text()


def open_settings(page):
    expect(
        page.locator('#chat-transcript[data-chat-id="' + page.url.split("#chat/")[1].split("?")[0] + '"]')
    ).to_be_visible()
    expect(
        page.locator('#chat-transcript[data-chat-id="' + page.url.split("#chat/")[1].split("?")[0] + '"]')
    ).to_be_visible()
    if not page.locator("#chat-model-settings").count():
        page.get_by_role("button", name="Model settings", exact=True).click()


def check():
    start = time.monotonic()
    checks = []
    with Personal() as app, sync_playwright() as p:
        app.setup()
        prepare(app)
        app.request("/experience/setup", {"step": 5, "action": "finish"})
        fn = app.approve(app.solution("def add(a: int, b: int) -> int:\n    return a + b\n"))
        agent = publish(
            app,
            [tool(fn, "ask")],
            name="Inline approval",
            instructions="Use add for arithmetic. If its call is denied, explain why the action was not performed. Do not request it again.",
        )
        a = app.request("/chats", {"backend": "local", "model": PROFILE, "agent_id": agent["id"]})
        app.request("/chats/" + a["id"] + "/send", {"text": "Use add to calculate 17 + 25."})
        wait(
            lambda: app.request("/chats/" + a["id"]),
            lambda x: x["messages"][-1]["state"] == "waiting_for_answer",
            seconds=60,
        )
        c = app.request("/chats", {"backend": "local", "model": PROFILE})
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            provider = app.request(
                "/chat-providers",
                {"name": "Fixture provider", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": KEY},
            )
            browser = p.chromium.launch(
                executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", headless=True
            )
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="ru-RU")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(handoff(app.home))
            expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
            assert page.get_by_text("Setup needed", exact=False).count() == 0
            page.reload()
            expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
            assert page.get_by_text("Setup needed", exact=False).count() == 0
            page.goto(app.origin + "/#chat")
            page.get_by_role("button", name="New chat", exact=True).click()
            page.get_by_label("Chat with", exact=True).select_option("agent")
            expect(page.get_by_label("Approved Agent", exact=True)).to_have_value(agent["id"])
            page.goto(app.origin + "/#chat/" + c["id"])
            open_settings(page)
            page.locator("#chat-model-settings").get_by_text("Advanced", exact=True).click()
            page.get_by_label("Temperature", exact=True).fill("0,2")
            page.get_by_label("Seed", exact=True).fill("42")
            page.get_by_label("Max output tokens", exact=True).fill("32")
            page.get_by_role("button", name="Save settings", exact=True).click()
            expect(page.get_by_label("Temperature", exact=True)).to_have_value("0.2")
            page.get_by_role("button", name="Close model settings", exact=True).click()
            page.get_by_label("Message", exact=True).fill("Reply hello")
            page.get_by_label("Message", exact=True).press("Shift+Enter")
            expect(page.get_by_label("Message", exact=True)).to_have_value("Reply hello\n")
            page.get_by_label("Message", exact=True).press("Enter")
            expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible(timeout=30000)
            assert len(app.request("/chats/" + c["id"])["messages"]) == 2
            # A context/backend change cannot displace the Agent waiting above.
            open_settings(page)
            page.get_by_label("Context size (tokens)", exact=True).fill("16384")
            page.get_by_role("button", name="Save settings", exact=True).click()
            expect(page.get_by_role("region", name="Confirm model reload")).to_be_visible()
            expect(page.get_by_role("button", name="Apply · reload on next message", exact=True)).to_be_disabled()
            page.get_by_role("button", name="Cancel changes", exact=True).click()
            for width, height in [(1440, 900), (375, 812)]:
                page.set_viewport_size({"width": width, "height": height})
                for theme in ["dark", "light"]:
                    page.evaluate(
                        '(theme)=>{document.documentElement.dataset.theme=theme;localStorage.setItem("splime.theme",theme)}',
                        theme,
                    )
                    for screen in ["settings", "run-on", "agent-approval", "provider-removal"]:
                        if screen == "settings":
                            page.goto(app.origin + "/#chat/" + c["id"])
                            open_settings(page)
                            expect(page.get_by_label("Temperature", exact=True)).to_have_value("0.2")
                        elif screen == "run-on":
                            page.goto(app.origin + "/#models")
                            expect(
                                page.locator('[data-native-model="select"][data-native-model-id="' + PROFILE + '"]')
                            ).to_be_attached()
                            back = page.get_by_role("button", name="Back to models", exact=True)
                            if back.count() and back.is_visible():
                                back.click()
                            page.locator('[data-native-model="select"][data-native-model-id="' + PROFILE + '"]').click()
                            if page.locator(".model-quick-test").get_attribute("open") is None:
                                page.get_by_text("Quick test", exact=True).click()
                            expect(page.get_by_label("Run on", exact=True)).to_be_visible()
                            page.get_by_label("Run on", exact=True).select_option("cpu")
                            page.get_by_label("Prompt", exact=True).fill("Reply hello")
                            page.get_by_role("button", name="Send", exact=True).click()
                            expect(page.get_by_role("alert")).to_contain_text("An Agent or another conversation")
                            page.get_by_label("Run on", exact=True).scroll_into_view_if_needed()
                        elif screen == "agent-approval":
                            page.goto(app.origin + "/#chat/" + a["id"])
                            expect(page.get_by_role("region", name="Agent approval")).to_be_visible()
                            expect(page.get_by_role("button", name="Approve", exact=True)).to_be_visible()
                            page.get_by_role("region", name="Agent approval").scroll_into_view_if_needed()
                        else:
                            page.goto(app.origin + "/#settings/integrations?tab=remote")
                            row = page.locator("article").filter(
                                has=page.get_by_role("heading", name="Fixture provider", exact=True)
                            )
                            row.get_by_role("button", name="Test connection", exact=True).click()
                            expect(row.get_by_role("status")).to_contain_text("Connection works")
                            row.get_by_role("button", name="Remove provider", exact=True).click()
                            expect(row.get_by_role("group", name="Confirm provider removal")).to_be_visible()
                            assert len(app.request("/chat-providers")) == 1
                        page.evaluate("(theme)=>document.documentElement.dataset.theme=theme", theme)
                        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (screen, width, theme)
                        page.evaluate(AXE)
                        bad = page.evaluate(
                            "async()=> (await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}})).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)}))"
                        )
                        assert not bad, (screen, width, theme, bad)
                        checks.append(
                            {
                                "screen": screen,
                                "width": width,
                                "theme": theme,
                                "axe_critical_serious": 0,
                                "overflow": False,
                            }
                        )
                        if os.environ.get("SPL_BROWSER_SCREENSHOTS", "1") != "0" and (
                            (width == 1440 and theme == "dark") or (width == 375 and theme == "light")
                        ):
                            if screen == "agent-approval":
                                page.get_by_role("button", name="Approve", exact=True).scroll_into_view_if_needed()
                                page.evaluate("window.scrollBy(0,120)")
                            page.evaluate("document.activeElement?.blur()")
                            page.screenshot(
                                path=str(OUT / f"{screen}-{width}-{theme}.png"), full_page=screen == "settings"
                            )
            page.get_by_role("button", name="Remove provider and key", exact=True).click()
            expect(page.get_by_role("heading", name="Fixture provider", exact=True)).to_have_count(0)
            assert not app.request("/chat-providers")
            page.goto(app.origin + "/#chat/" + a["id"])
            page.get_by_role("button", name="Deny", exact=True).click()
            expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible(timeout=90000)
            assert app.request("/chats/" + a["id"])["messages"][-1]["state"] == "succeeded"
            page.goto(app.origin + "/#home")
            calls = []
            page.on("request", lambda r: calls.append(r.url))
            page.wait_for_timeout(1600)
            assert not any("/chats" in u for u in calls)
            assert not errors, errors
            context.close()
            browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)
    (OUT / "browser-iter2.json").write_text(
        json.dumps({"checks": checks, "seconds": time.monotonic() - start}, indent=2) + "\n"
    )
    print(f"Iteration 2 browser PASS: {len(checks)} cells, axe critical/serious 0 ({time.monotonic() - start:.1f}s)")


if __name__ == "__main__":
    check()
