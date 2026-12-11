#!/usr/bin/env python3
"""Composer focus and drafts survive Send, streaming, Stop and regeneration."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
import json
import os
import time
from contextlib import nullcontext
from playwright.sync_api import sync_playwright, expect
from support import Personal, main, wait
from spl.personal.desktop import handoff
from gp53_remote_conversation import KEY


class Stream(BaseHTTPRequestHandler):
    turns = []
    requests = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        release = Event()
        self.requests.append(value)
        self.turns.append(release)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"A streamed answer."},"finish_reason":null}]}\n\n')
            self.wfile.flush()
            deadline = time.monotonic() + 30
            while not release.wait(0.05):
                assert time.monotonic() < deadline, "Fixture stream was not explicitly finished"
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
            reason = "length" if value["messages"][-1]["content"] == "length-test" else "stop"
            self.wfile.write(
                (
                    "data: "
                    + json.dumps({"choices": [{"delta": {}, "finish_reason": reason}]})
                    + "\n\ndata: [DONE]\n\n"
                ).encode()
            )
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def check(engine="chromium", playwright=None):
    Stream.turns = []
    Stream.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stream)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with Personal() as app, nullcontext(playwright) if playwright else sync_playwright() as p:
            app.request("/experience/setup", {"step": 5, "action": "finish"})
            provider = app.request(
                "/chat-providers",
                {"name": "Focus fixture", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": KEY},
            )
            c = app.request("/chats", {"backend": "remote", "provider_id": provider["id"], "model": "fixture"})
            browser = getattr(p, engine).launch(
                headless=True,
                **(
                    {
                        "executable_path": os.environ.get(
                            "SPL_CHROME",
                            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
                            if os.sys.platform == "darwin"
                            else "/usr/bin/chromium",
                        )
                    }
                    if engine == "chromium"
                    else {}
                ),
            )
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            from browser_engine_support import BrowserErrors

            errors = BrowserErrors(page, personal_signin=True)
            page.goto(handoff(app.home))
            expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
            errors.signed_in()
            page.goto(app.origin + "/#chat/" + c["id"])
            box = page.get_by_label("Message", exact=True)
            send = page.get_by_role("button", name="Send", exact=True)
            # Exact owner repro first: Enter -> completion -> type without another click.
            box.focus()
            page.keyboard.type("First request")
            page.keyboard.press("Enter")
            wait(lambda: len(Stream.turns), lambda n: n == 1, seconds=10)
            expect(send).to_be_disabled(timeout=10000)
            Stream.turns[0].set()
            expect(send).to_be_enabled(timeout=10000)
            expect(box).to_be_focused()
            page.keyboard.type("Next request")
            expect(box).to_have_value("Next request")
            # Hold HTTP acceptance itself: new typing must survive that await too.
            held = []
            pattern = "**/personal/v1/chats/" + c["id"] + "/send"
            page.route(pattern, lambda route: held.append(route))
            page.keyboard.press("Enter")
            wait(lambda: (page.wait_for_timeout(20), len(held))[1], lambda n: n == 1, seconds=10)
            expect(box).to_be_editable()
            expect(box).to_be_focused()
            page.keyboard.type("Draft before acceptance")
            held[0].continue_()
            page.unroute(pattern)
            wait(lambda: len(Stream.turns), lambda n: n == 2, seconds=10)
            expect(box).to_have_value("Draft before acceptance")
            expect(send).to_be_disabled()
            assert [r["messages"][-1]["content"] for r in Stream.requests[:2]] == ["First request", "Next request"]
            page.keyboard.press("Enter")
            expect(box).to_have_value("Draft before acceptance")
            assert len(Stream.turns) == 2
            expect(page.locator("#chat-send-hint")).to_contain_text("reply finishes")
            # Deliberate focus change is retained when the reply completes.
            search = page.get_by_label("Search conversations", exact=True)
            search.focus()
            Stream.turns[1].set()
            expect(send).to_be_enabled(timeout=10000)
            expect(search).to_be_focused()
            expect(box).to_have_value("Draft before acceptance")
            # Click Send, type during the stream, and Stop: retain draft/focus.
            send.click()
            wait(lambda: len(Stream.turns), lambda n: n == 3, seconds=10)
            try:
                expect(box).to_be_focused()
            except AssertionError:
                from pathlib import Path

                out = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", "/tmp"))
                out.mkdir(parents=True, exist_ok=True)
                (out / ("personal-" + engine + "-focus.json")).write_text(
                    json.dumps(
                        page.evaluate(
                            "({active:document.activeElement?.getAttribute('aria-label')||document.activeElement?.id,composerFocused:document.activeElement===document.querySelector('#chat-message')})"
                        ),
                        indent=2,
                    )
                    + "\n"
                )
                if os.environ.get("SPL_BROWSER_SCREENSHOTS", "0") == "1":
                    page.screenshot(path=str(out / ("personal-" + engine + "-focus.png")))
                raise
            page.keyboard.type("Draft while streaming")
            page.get_by_role("button", name="Stop", exact=True).click()
            expect(send).to_be_enabled(timeout=10000)
            expect(box).to_be_focused()
            expect(box).to_have_value("Draft while streaming")
            Stream.turns[2].set()
            page.locator(".chat-message.assistant").last.hover()
            page.get_by_role("button", name="Regenerate", exact=True).click()
            wait(lambda: len(Stream.turns), lambda n: n == 4, seconds=10)
            expect(box).to_be_focused()
            expect(box).to_have_value("Draft while streaming")
            page.keyboard.type(" and after regenerate")
            Stream.turns[3].set()
            expect(send).to_be_enabled(timeout=10000)
            expect(box).to_be_focused()
            expect(box).to_have_value("Draft while streaming and after regenerate")
            # A length-limited turn exposes Continue through the real wire API.
            limited = app.request("/chats", {"backend": "remote", "provider_id": provider["id"], "model": "fixture"})
            app.request("/chats/" + limited["id"] + "/send", {"text": "length-test"})
            wait(lambda: len(Stream.turns), lambda n: n == 5, seconds=10)
            Stream.turns[4].set()
            wait(lambda: app.request("/chats/" + limited["id"]), lambda x: not x["active"], seconds=10)
            page.goto(app.origin + "/#chat/" + limited["id"])
            expect(page.locator("#chat-transcript")).to_have_attribute("data-chat-id", limited["id"])
            page.locator(".chat-message.assistant").last.hover()
            expect(page.get_by_role("button", name="Continue", exact=True)).to_be_visible()
            box.fill("")
            page.get_by_role("button", name="Continue", exact=True).click()
            wait(lambda: len(Stream.turns), lambda n: n == 6, seconds=10)
            expect(box).to_be_focused()
            page.keyboard.type("Draft after continue")
            Stream.turns[5].set()
            expect(send).to_be_enabled(timeout=10000)
            expect(box).to_be_focused()
            expect(box).to_have_value("Draft after continue")
            errors.assert_clean()
            expected_probes = errors.expected
            browser.close()
    finally:
        for release in Stream.turns:
            release.set()
        server.shutdown()
        server.server_close()
        thread.join(3)

    return expected_probes


if __name__ == "__main__":
    main(59, check)
