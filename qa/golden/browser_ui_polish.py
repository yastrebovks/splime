#!/usr/bin/env python3
"""UI polish: actual scroll, modal keyboard, decisions and all disclosure states."""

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

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
AXE = Path(os.environ["SPL_AXE_MODULE"]).read_text()


class Stream(Stub):
    def do_POST(self):
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        limited = value["model"] == "length" and len([m for m in value["messages"] if m["role"] == "user"]) == 1
        chunks = ["Partial answer."] if limited else ["A concrete explanation with useful context. " * 8] * 16
        try:
            for content in chunks:
                self.wfile.write(
                    (
                        "data: "
                        + json.dumps({"choices": [{"delta": {"content": content}, "finish_reason": None}]})
                        + "\n\n"
                    ).encode()
                )
                self.wfile.flush()
                time.sleep(0.035)
            self.wfile.write(
                (
                    "data: "
                    + json.dumps({"choices": [{"delta": {}, "finish_reason": "length" if limited else "stop"}]})
                    + "\n\ndata: [DONE]\n\n"
                ).encode()
            )
        except (BrokenPipeError, ConnectionResetError):
            pass


def settings(page):
    expect(
        page.locator('#chat-transcript[data-chat-id="' + page.url.split("#chat/")[1].split("?")[0] + '"]')
    ).to_be_visible()
    page.get_by_role("button", name="Model settings", exact=True).click()
    expect(page.get_by_role("dialog", name="Model settings", exact=True)).to_be_visible()


def conversation(page, app, identity):
    page.goto(app.origin + "/#chat/" + identity)
    expect(page.locator('#chat-transcript[data-chat-id="' + identity + '"]')).to_be_visible()


def model(page, app):
    page.goto(app.origin + "/#models")
    row = page.locator('[data-native-model="select"][data-native-model-id="' + PROFILE + '"]')
    expect(row).to_be_attached()
    back = page.get_by_role("button", name="Back to models", exact=True)
    if back.count() and back.is_visible():
        back.click()
    row.click()
    expect(page.get_by_role("button", name="Open in Chat", exact=True)).to_be_visible()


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
            name="Calculator",
            instructions="Use add for arithmetic. If its call is denied, explain why it was not performed. Do not request it again.",
        )
        a = app.request("/chats", {"backend": "local", "model": PROFILE, "agent_id": agent["id"]})
        app.request("/chats/" + a["id"] + "/send", {"text": "Use add to calculate 17 + 25."})
        wait(
            lambda: app.request("/chats/" + a["id"]),
            lambda c: c["messages"][-1]["state"] == "waiting_for_answer",
            seconds=60,
        )
        local = app.request("/chats", {"backend": "local", "model": PROFILE})
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stream)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            provider = app.request(
                "/chat-providers",
                {"name": "Fixture provider", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": KEY},
            )
            c = app.request("/chats", {"backend": "remote", "provider_id": provider["id"], "model": "long"})
            for n in range(3):
                app.request("/chats/" + c["id"] + "/send", {"text": f"Explain example {n + 1}."})
                wait(lambda: app.request("/chats/" + c["id"]), lambda x: not x["active"], seconds=10)
            browser = p.chromium.launch(
                executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", headless=True
            )
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="de-DE")
            page = context.new_page()
            errors = []
            dialogs = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
            page.goto(handoff(app.home))
            expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
            page.goto(app.origin + "/#chat/" + c["id"])
            pane = page.get_by_role("region", name="Messages", exact=True)
            expect(pane).to_be_visible()
            assert (
                page.locator("#chat-send").bounding_box()["y"] + page.locator("#chat-send").bounding_box()["height"]
                <= 902
            )
            assert pane.evaluate("(e)=>e.scrollHeight>e.clientHeight*2")
            page.get_by_label("Message", exact=True).fill("Give another useful example.")
            page.get_by_role("button", name="Send", exact=True).click()
            expect(page.locator(".chat-message.assistant").last.locator(".chat-markdown")).not_to_be_empty()
            pane.evaluate('(e)=>{e.scrollTop=0;e.dispatchEvent(new Event("scroll"))}')
            page.wait_for_timeout(200)
            assert pane.evaluate("(e)=>e.scrollTop") < 30
            expect(page.get_by_role("button", name="Jump to latest", exact=True)).to_be_visible()
            page.get_by_role("button", name="Jump to latest", exact=True).click()
            expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible(timeout=10000)
            assert pane.evaluate("(e)=>e.scrollHeight-e.clientHeight-e.scrollTop") < 5
            page.get_by_label("Conversation actions", exact=True).click()
            page.get_by_role("button", name="Delete", exact=True).click()
            expect(page.get_by_role("dialog", name="Delete conversation?", exact=True)).to_be_visible()
            page.get_by_role("button", name="Cancel", exact=True).click()
            expect(page.get_by_label("Message", exact=True)).to_be_visible()
            page.goto(app.origin + "/#chat/" + local["id"])
            settings(page)
            expect(page.get_by_label("Seed", exact=True)).not_to_be_visible()
            page.get_by_role("button", name="Close model settings", exact=True).press("Escape")
            expect(page.get_by_role("button", name="Model settings", exact=True)).to_be_focused()
            for width, height in [(1440, 900), (375, 812)]:
                page.set_viewport_size({"width": width, "height": height})
                for theme in ["dark", "light"]:
                    for screen in ["chat", "settings", "agent", "agent-details", "home", "models", "editor"]:
                        if screen == "chat":
                            conversation(page, app, c["id"])
                            expect(page.locator(".chat-message.assistant")).to_have_count(4)
                            expect(page.get_by_label("Message", exact=True)).to_be_visible()
                        elif screen == "settings":
                            conversation(page, app, local["id"])
                            settings(page)
                        elif screen.startswith("agent"):
                            conversation(page, app, a["id"])
                            expect(page.get_by_role("region", name="Agent approval", exact=True)).to_be_visible()
                            if screen == "agent-details":
                                page.get_by_label("Agent turn details", exact=False).click()
                                expect(page.locator(".chat-turn-budget")).to_be_visible()
                            else:
                                expect(page.locator(".chat-turn-budget")).not_to_be_visible()
                            page.get_by_role("button", name="Approve", exact=True).scroll_into_view_if_needed()
                        elif screen == "home":
                            page.goto(app.origin + "/#home")
                            expect(page.get_by_role("heading", name="Recent conversations", exact=True)).to_be_visible()
                            expect(page.get_by_role("link", name="Start a chat", exact=True)).to_be_visible()
                        elif screen == "models":
                            model(page, app)
                            expect(page.get_by_text("Quick test", exact=True)).to_be_visible()
                            expect(page.get_by_label("Prompt", exact=True)).not_to_be_visible()
                        else:
                            page.goto(app.origin + "/#library/agents?new=1")
                            expect(page.get_by_role("heading", name="New Agent", exact=True)).to_be_visible()
                            expect(page.get_by_label("Model steps", exact=True)).not_to_be_visible()
                            expect(page.get_by_label("Thinking", exact=True)).not_to_be_visible()
                        page.evaluate(
                            '(theme)=>{document.documentElement.dataset.theme=theme;localStorage.setItem("splime.theme",theme)}',
                            theme,
                        )
                        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (screen, width, theme)
                        if screen == "chat":
                            box = page.locator("#chat-send").bounding_box()
                            assert box["y"] + box["height"] <= height - (60 if width == 375 else 0) + 2, (width, box)
                            expect(page.locator(".chat-message").get_by_text("Completed", exact=True)).to_have_count(0)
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
                            (screen not in {"agent", "agent-details"} and width == 1440 and theme == "dark")
                            or (screen in {"agent", "agent-details"} and width == 375 and theme == "light")
                        ):
                            if screen == "agent-details":
                                page.get_by_label("Agent turn details", exact=False).evaluate(
                                    '(e)=>e.scrollIntoView({block:"start"})'
                                )
                                expect(page.locator(".chat-turn-budget")).to_be_in_viewport()
                            page.evaluate("document.activeElement?.blur()")
                            page.screenshot(
                                path=str(OUT / f"after-{screen}-{width}-{theme}.png"), full_page=screen == "editor"
                            )
            model(page, app)
            page.get_by_text("Quick test", exact=True).click()
            page.get_by_label("Run on", exact=True).select_option("cpu")
            page.get_by_label("Prompt", exact=True).fill("Reply hello")
            page.get_by_role("button", name="Send", exact=True).click()
            expect(page.get_by_role("alert")).to_contain_text("An Agent or another conversation")
            expect(page.get_by_label("Prompt", exact=True)).to_be_visible()
            page.get_by_label("Run on", exact=True).select_option("auto")
            expect(page.get_by_label("Prompt", exact=True)).to_be_visible()
            page.get_by_text("Quick test", exact=True).click()
            page.get_by_role("button", name="Open in Chat", exact=True).click()
            expect(page.get_by_label("Message", exact=True)).to_be_visible()
            assert app.request("/chats/" + page.url.split("#chat/")[1])["model"] == PROFILE
            page.goto(app.origin + "/#library/agents?new=1")
            page.get_by_label("Name", exact=True).fill("Polished editor fixture")
            page.get_by_label("Instructions", exact=True).fill("Answer briefly with the declared Functions only.")
            page.get_by_text("Limits and timeouts", exact=True).click()
            page.get_by_label("Model steps", exact=True).fill("4")
            page.get_by_text("Limits and timeouts", exact=True).click()
            page.get_by_role("button", name="Create version", exact=True).click()
            expect(page.get_by_role("heading", name="Polished editor fixture", exact=True, level=2)).to_be_visible()
            assert (
                next(a for a in app.request("/agents") if a["name"] == "Polished editor fixture")["definition"][
                    "budgets"
                ]["steps"]
                == 4
            )
            # Continue is an action marker, not another owner-authored message.
            limited = app.request("/chats", {"backend": "remote", "provider_id": provider["id"], "model": "length"})
            app.request("/chats/" + limited["id"] + "/send", {"text": "Length fixture"})
            wait(lambda: app.request("/chats/" + limited["id"]), lambda x: not x["active"], seconds=10)
            page.goto(app.origin + "/#chat/" + limited["id"])
            page.get_by_role("button", name="Continue", exact=True).click()
            expect(page.get_by_text("Continued response", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible(timeout=10000)
            assert page.locator(".chat-message.user").count() == 1
            page.goto(app.origin + "/#chat/" + a["id"])
            page.get_by_role("button", name="Deny", exact=True).click()
            expect(page.locator(".chat-decision").get_by_text("Denied by you", exact=True)).to_be_visible(timeout=20000)
            page.goto(app.origin + "/#home")
            requests = []
            page.on("request", lambda r: requests.append(r.url))
            page.wait_for_timeout(1600)
            assert not any("/chats" in u for u in requests)
            assert not errors, errors
            assert not dialogs, dialogs
            context.close()
            browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)
    (OUT / "browser-polish.json").write_text(
        json.dumps({"checks": checks, "seconds": time.monotonic() - start}, indent=2) + "\n"
    )
    print(f"UI polish browser PASS: {len(checks)} cells; axe critical/serious 0 ({time.monotonic() - start:.1f}s)")


if __name__ == "__main__":
    check()
