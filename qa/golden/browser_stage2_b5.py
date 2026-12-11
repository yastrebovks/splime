"""Real question form: live polling keeps the typed text, focus and selection."""

import json
import os
import secrets
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal
from model_support import prepare
from agent_support import pending, finish
from gp36_agent_questions import question_agent
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def main():
    with Personal() as app, sync_playwright() as p:
        prepare(app)
        a = question_agent(app)
        from support import operation

        task = app.request(
            "/agents/runs",
            {"operation_id": operation(), "agent_id": a["id"], "prompt": "Ask for my complete confirmation code."},
        )
        pending(app, task)
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        signin(page, app)
        page.goto(app.origin + "/#agent-run/" + task["id"])
        answer = page.get_by_label("Your answer", exact=True)
        value = "violet-" + secrets.token_hex(4)
        answer.fill(value)
        answer.focus()
        answer.evaluate("e=>{window.answerNode=e;e.setSelectionRange(2,6)}")
        page.wait_for_timeout(1200)
        assert answer.evaluate(
            "e=>e===window.answerNode&&document.activeElement===e&&e.selectionStart===2&&e.selectionEnd===6"
        )
        expect(answer).to_have_value(value)
        check(page, "question-live-form-1440")
        page.screenshot(path=str(OUT / "after-question-1440.png"))
        assert page.get_by_role("button", name="Approve", exact=True).count() == 0
        page.get_by_role("button", name="Send answer", exact=True).click()
        done = finish(app, task)
        assert value in done["answer"] and done["usage"]["tool_calls"] == 1
        touch = browser.new_page(
            viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True, color_scheme="dark"
        )
        signin(touch, app)
        second = app.request(
            "/agents/runs",
            {"operation_id": operation(), "agent_id": a["id"], "prompt": "Ask for my complete confirmation code."},
        )
        pending(app, second)
        touch.goto(app.origin + "/#agent-run/" + second["id"])
        field = touch.get_by_label("Your answer", exact=True)
        expect(field).to_be_visible()
        assert field.bounding_box()["height"] >= 44
        assert touch.get_by_role("button", name="Send answer", exact=True).bounding_box()["height"] >= 44
        check(touch, "question-form-375")
        touch.get_by_role("button", name="Cancel", exact=True).click()
        stopped = finish(app, second, "cancelled", seconds=5)
        assert stopped["end_confirmed"]
        assert not errors, errors
        browser.close()
    (OUT / "browser.json").write_text(
        json.dumps(
            {"checks": checks, "errors": errors, "draft_focus_selection_retained": True, "screenshots": 1}, indent=2
        )
    )
    print("B5 browser PASS:1440/375, axe critical/serious0; one PNG")


if __name__ == "__main__":
    main()
