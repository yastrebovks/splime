"""L2 changed-view continuity and verification through real Personal APIs."""

import json
import os
import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, wait
from model_support import prepare
from agent_support import publish, run, finish
from browser_registry import signin

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
BEFORE = "--before" in sys.argv
checks = []


def snap(page, name):
    page.screenshot(path=str(OUT / ("before-" if BEFORE else "after-") / name))


def main():
    (OUT / ("before-" if BEFORE else "after-")).mkdir(exist_ok=True)
    with Personal() as app, sync_playwright() as p:
        app.setup()
        prepare(app)
        fn = app.approve(
            app.solution('def read_note() -> str:\n    import time\n    time.sleep(3)\n    return "Meeting at 10"\n')
        )
        agent = publish(
            app,
            [{"name": "read_note", "engine": "native", "function_ref": fn["function_ref"], "approval": "auto"}],
            name="Reader",
            instructions="You MUST call read_note once and report its result. /no_think",
        )
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        signin(page, app)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app.origin + "/#library/agents?new=1")
        choice = page.get_by_role("checkbox", name="read_note · Version 1", exact=True)
        choice.check()
        policy = page.get_by_label("Approval for read_note", exact=True)
        confirmation = page.get_by_role(
            "checkbox",
            name="I confirm that read_note · Version 1 may cause side effects and may run automatically.",
            exact=True,
        )
        checks.append({"case": "Ask hides automatic confirmation", "pass": confirmation.count() == 0})
        policy.select_option("auto")
        expect(confirmation).to_be_visible()
        confirmation.check()
        snap(page, "editor-1440.png")
        task = run(app, agent, "Call read_note and report the meeting time.")
        started = wait(
            lambda: app.request("/agents/runs/" + task["id"]),
            lambda r: any(t["type"] == "tool_start" for t in r["trace"]),
            seconds=30,
        )
        page.goto(app.origin + "/#agent-run/" + task["id"])
        page.reload()
        details = page.locator("details").filter(has=page.get_by_text("Step details", exact=True)).first
        details.locator("summary").click()
        expect(details).to_have_attribute("open", "")
        pre = details.locator("pre")
        pre.evaluate(
            "e=>{const r=document.createRange();r.selectNodeContents(e);const s=getSelection();s.removeAllRanges();s.addRange(r)}"
        )
        selected = page.evaluate("getSelection().toString()")
        first = page.locator('[data-agent-action="cancel"]')
        summary = details.locator("summary")
        summary.focus()
        identity = summary.evaluate("e=>{window.followupNode=e;return true}")
        finish(app, task)
        page.get_by_role("heading", name="Answer", exact=True).wait_for()
        page.wait_for_timeout(600)
        checks.append({"case": "Step details remains open", "pass": details.get_attribute("open") is not None})
        checks.append(
            {
                "case": "Focus node survives polling",
                "pass": summary.evaluate("e=>e===window.followupNode&&document.activeElement===e"),
            }
        )
        checks.append(
            {
                "case": "Selected trace text survives polling",
                "pass": bool(selected) and page.evaluate("getSelection().toString()") == selected,
            }
        )
        snap(page, "trace-1440.png")
        page.goto(app.origin + "/#library/models")
        page.get_by_role("button", name="openai/gpt-oss-20b", exact=True).click()
        page.get_by_role("heading", name="openai/gpt-oss-20b", exact=True).wait_for()
        cached = page.get_by_role("button", name="Verify and set up", exact=True)
        checks.append({"case": "Cached model offers Verify and set up", "pass": cached.count() == 1})
        if not BEFORE:
            page.locator("#native-model-consent").check()
            cached.click()
            expect(page.get_by_role("button", name="Cancel verification", exact=True)).to_be_visible()
            progress = page.get_by_role("progressbar", name="Model verification progress", exact=True)
            expect(progress).to_be_visible()
            page.wait_for_function("()=>{const p=document.querySelector('progress');return p&&Number(p.value)>0}")
            snap(page, "verification-1440.png")
            page.get_by_role("button", name="Cancel verification", exact=True).click()
            expect(page.get_by_role("button", name="Verify and set up", exact=True)).to_be_visible()
            assert app.request("/local-ai/models/gpt-oss-20b")["state"] == "paused"
            page.get_by_role("button", name="Verify and set up", exact=True).click()
            expect(page.get_by_text("Ready. Files and hashes verified.", exact=True)).to_be_visible(timeout=60000)
            # Polling after the UI command, including selected detail and table, needs no navigation.
            expect(
                page.locator("tr", has=page.get_by_role("button", name="openai/gpt-oss-20b", exact=True)).get_by_text(
                    "Ready", exact=True
                )
            ).to_be_visible()
            checks.append({"case": "Verification detail and list poll to Ready", "pass": True})
            page.goto(app.origin + "/#library/functions?new=1")
            expect(page.get_by_role("checkbox", name="Has side effects", exact=True)).to_be_checked()
            touch = browser.new_page(
                viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True, color_scheme="dark"
            )
            signin(touch, app)
            touch.goto(app.origin + "/#library/agents?new=1")
            touch.get_by_role("heading", name="New Agent", exact=True).wait_for()
            snap(touch, "editor-375.png")
            touch.goto(app.origin + "/#library/models")
            touch.get_by_role("table", name="Models", exact=True).wait_for()
            snap(touch, "models-375.png")
            axe = os.environ.get("SPL_AXE_MODULE")
            if axe:
                for target in [page, touch]:
                    target.evaluate(Path(axe).read_text())
                    v = target.evaluate(
                        'async()=> (await axe.run()).violations.filter(v=>["serious","critical"].includes(v.impact)).map(v=>v.id)'
                    )
                    assert not v, v
            assert touch.evaluate("document.documentElement.scrollWidth<=innerWidth")
        else:
            snap(page, "models-1440.png")
        assert not errors, errors
        browser.close()
    (OUT / ("red-browser.json" if BEFORE else "browser.json")).write_text(json.dumps(checks, indent=2))
    if not BEFORE:
        assert all(c["pass"] for c in checks), checks
    print(json.dumps(checks))


if __name__ == "__main__":
    main()
