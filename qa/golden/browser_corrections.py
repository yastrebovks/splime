"""Correction-round changed-screen smoke. Real APIs, bounded screenshots."""

import os
import sys
import json
import subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, operation
from model_support import prepare
from agent_support import run, finish
from browser_registry import signin
from cluster_support import Services, port

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
OUT.mkdir(parents=True, exist_ok=True)
BEFORE = "--before" in sys.argv
ROOT = Path(__file__).resolve().parents[3]
AXE = Path(os.environ["SPL_AXE_MODULE"]).read_text()
checks = []


def capture(page, name):
    page.screenshot(path=str(OUT / name))


def check(page, name):
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), name
    page.evaluate(AXE)
    violations = page.evaluate(
        "async()=> (await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}})).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>v.id)"
    )
    assert not violations, (name, violations)
    checks.append({"screen": name, "axe_critical_serious": 0, "overflow": False})


def main():
    with Personal() as app, sync_playwright() as p:
        app.setup()
        fn = app.approve(app.solution('def read_note() -> str:\n    return "Meeting at 10"\n'))
        if not BEFORE:
            prepare(app)
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        errors = []
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#library/agents?new=1")
        page.get_by_label("Name", exact=True).fill("Note reader")
        page.get_by_label("Instructions", exact=True).fill("Use read_note once and report the meeting time. /no_think")
        choice = page.get_by_label("read_note · Version 1", exact=True)
        choice.check()
        capture(page, ("before" if BEFORE else "after") + "-editor-1440.png")
        if BEFORE:
            page.goto(app.origin + "/#library/models")
            page.get_by_role("button", name="Qwen/Qwen3.5-4B", exact=True).click()
            capture(page, "before-models-1440.png")
            browser.close()
            return
        assert page.get_by_label("Model", exact=True).input_value() == "qwen3.5-4b"
        assert all("Not ready" not in t for t in page.locator("#agent-model option").all_text_contents())
        assert choice.locator("..").evaluate("(e)=>getComputedStyle(e).display") == "flex"
        choice.focus()
        page.keyboard.press("Space")
        expect(choice).not_to_be_checked()
        page.keyboard.press("Space")
        expect(choice).to_be_checked()
        page.get_by_label("Approval for read_note", exact=True).select_option("auto")
        page.get_by_role("button", name="Create version", exact=True).click()
        expect(page.get_by_role("alert")).to_contain_text("Confirm automatic access")
        assert not app.request("/agents")
        page.get_by_label(
            "I confirm that read_note · Version 1 may cause side effects and may run automatically.", exact=True
        ).check()
        check(page, "editor-1440")
        page.get_by_role("button", name="Create version", exact=True).click()
        page.get_by_role("button", name="Approve Agent", exact=True).click()
        page.get_by_role("link", name="Run on Home", exact=True).wait_for()
        agent = app.request("/agents")[0]
        task = finish(app, run(app, agent, "Read the note and report the meeting time."))
        page.goto(app.origin + "/#tasks")
        expect(page.get_by_text("Note reader · Version 1", exact=True)).to_be_visible()
        page.goto(app.origin + "/#agent-run/" + task["id"])
        page.get_by_role("heading", name="Answer", exact=True).wait_for()
        check(page, "task-1440")
        capture(page, "after-task-1440.png")
        page.goto(app.origin + "/#library/models")
        page.get_by_role("button", name="Qwen/Qwen3.5-4B", exact=True).click()
        page.get_by_text("Compatibility details", exact=True).click()
        expect(page.get_by_text("Available memory", exact=True)).to_be_visible()
        check(page, "models-1440")
        capture(page, "after-models-1440.png")
        page.get_by_role("button", name="Back to models", exact=True).click()
        cached = page.locator("tr", has=page.get_by_role("button", name="openai/gpt-oss-20b", exact=True))
        # Cached catalog state becomes verified Ready through polling, without navigation/reload.
        catalog = app.request("/local-ai/catalog")
        app.request(
            "/local-ai/models/download",
            {"profile_id": "gpt-oss-20b", "catalog_digest": catalog["digest"], "consent": True},
        )
        expect(cached.get_by_text("Verifying", exact=True)).to_be_visible(timeout=15000)
        expect(cached.get_by_text("Ready", exact=True)).to_be_visible(timeout=30000)
        page.goto(app.origin + "/#setup")
        expect(page.get_by_text("Metal available", exact=False)).to_be_visible()
        check(page, "setup-1440")
        capture(page, "after-setup-1440.png")
        touch = browser.new_page(
            viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True, color_scheme="dark"
        )
        signin(touch, app)
        for route, name in [("library/agents?new=1", "editor"), ("library/models", "models")]:
            touch.goto(app.origin + "/#" + route)
            touch.get_by_role(
                "heading", name="New Agent", exact=True
            ).wait_for() if name == "editor" else touch.get_by_role("table", name="Models", exact=True).wait_for()
            check(touch, name + "-375")
            capture(touch, "after-" + name + "-375.png")
        assert not errors, errors
        browser.close()
    # Console auth against a real disposable server, not a mocked response.
    with Services() as cluster, sync_playwright() as p:
        cluster.central()
        frontport = port()
        log = (cluster.root / "console.log").open("w")
        proc = subprocess.Popen(
            [
                os.environ["SPL_NODE"],
                str(ROOT / "spl-frontend/server.js"),
                "--port",
                str(frontport),
                "--api-target",
                cluster.server,
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            import urllib.request

            def ready():
                try:
                    urllib.request.urlopen("http://127.0.0.1:" + str(frontport), timeout=1)
                    return True
                except OSError:
                    return False

            cluster.ready(ready, proc)
            browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
            page = browser.new_page(
                viewport={"width": 375, "height": 812}, color_scheme="dark", has_touch=True, is_mobile=True
            )
            page.goto("http://127.0.0.1:" + str(frontport))
            page.get_by_label("Bootstrap session token", exact=True).wait_for(state="attached")
            if not page.get_by_label("Bootstrap session token", exact=True).is_visible():
                page.get_by_text("Host bootstrap or recovery", exact=True).click()
            page.get_by_label("Bootstrap session token", exact=True).fill("invalid-expired-token")
            page.get_by_role("button", name="Use bootstrap session", exact=True).click()
            expect(page.get_by_text("Sign-in token is invalid or expired.", exact=False).first).to_be_visible()
            expect(page.get_by_text("spl-server bootstrap-admin --home", exact=False).first).to_be_visible()
            check(page, "console-login-375")
            capture(page, "after-console-login-375.png")
            browser.close()
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            log.close()
    (OUT / "browser.json").write_text(json.dumps({"checks": checks, "errors": errors}, indent=2))
    print(
        "Correction browser PASS:",
        len(checks),
        "screens; accessibility, keyboard, status polling and real invalid-token login",
    )


if __name__ == "__main__":
    main()
