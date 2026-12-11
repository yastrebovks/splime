"""Changed Agent screens, real owner APIs; six screenshots maximum."""

import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, operation
from model_support import prepare
from agent_support import publish, tool, run, pending
from browser_registry import signin

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def capture(page, name):
    if not (OUT / name).exists():
        page.screenshot(path=str(OUT / name))


def check():
    OUT.mkdir(parents=True, exist_ok=True)
    with Personal() as app, sync_playwright() as p:
        app.setup()
        prepare(app)
        fn = app.approve(app.solution("def add(a: int, b: int) -> int:\n    return a+b\n"))
        browser = p.chromium.launch(
            executable_path=os.environ.get("SPL_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        )
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        signin(page, app)
        page.goto(app.origin + "/#library/agents?new=1")
        page.get_by_label("Name", exact=True).fill("Calculator")
        page.get_by_label("Model", exact=True).select_option("qwen3.5-4b")
        page.get_by_label("Instructions", exact=True).fill(
            "Always use add for arithmetic. Report its result accurately. /no_think"
        )
        page.get_by_label("add · Version 1", exact=True).check()
        capture(page, "agent-editor-1440.png")
        page.get_by_role("button", name="Create version", exact=True).click()
        page.get_by_role("button", name="Approve Agent", exact=True).wait_for()
        page.get_by_role("button", name="Approve Agent", exact=True).click()
        page.get_by_role("link", name="Run on Home", exact=True).click()
        expect(page.get_by_label("Task", exact=True)).to_be_visible()
        page.get_by_label("Task", exact=True).fill("Use add to calculate 17 + 25.")
        page.get_by_role("button", name="Run", exact=True).click()
        page.get_by_role("heading", name="Waiting for your answer", exact=True).wait_for()
        task_url = page.url
        capture(page, "agent-pending-1440.png")
        page.goto(app.origin + "/#home")
        expect(page.get_by_role("heading", name="Needs attention", exact=True)).to_be_visible()
        expect(page.locator(".personal-attention").get_by_text("Waiting for your answer", exact=True)).to_be_visible()
        capture(page, "agent-home-attention-1440.png")
        page.goto(task_url)
        page.get_by_role("button", name="Approve", exact=True).click()
        page.get_by_role("heading", name="Answer", exact=True).wait_for()
        expect(page.get_by_text("42", exact=False).first).to_be_visible()
        capture(page, "agent-answer-1440.png")
        page.goto(app.origin + "/#library/agents")
        page.get_by_role("table", name="Agents", exact=True).wait_for()
        capture(page, "agent-library-1440.png")
        small = browser.new_page(
            viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True, color_scheme="dark"
        )
        signin(small, app)
        small.goto(task_url)
        small.get_by_role("heading", name="Answer", exact=True).wait_for()
        assert small.evaluate("document.documentElement.scrollWidth<=innerWidth")
        small.get_by_role("link", name="Full Function result", exact=True).focus()
        assert small.get_by_role("link", name="Full Function result", exact=True).evaluate(
            "(e)=>e===document.activeElement"
        )
        capture(small, "agent-answer-375.png")
        assert not errors, errors
        browser.close()
    print(
        "Agent browser PASS: create/approve, Home run/attention, exact decision, answer/trace, keyboard, mobile overflow"
    )


if __name__ == "__main__":
    check()
