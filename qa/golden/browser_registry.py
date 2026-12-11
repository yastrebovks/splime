#!/usr/bin/env python3
"""Round A changed-screen smoke against real Personal and Core Function APIs."""

import os
from pathlib import Path
import re
import subprocess
import sys

from playwright.sync_api import sync_playwright, expect
from support import Personal

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def capture(page, name):
    path = OUT / name
    if not path.exists():
        page.screenshot(path=str(path))


def signin(page, app):
    page.goto(app.origin)
    output = subprocess.check_output(
        [sys.executable, "-m", "spl.personal.launcher", "--home", str(app.home), "code"], env=app.env, text=True
    )
    page.get_by_label("One-time code").fill(re.findall(r"\b[0-9]{8}\b", output)[-1])
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.get_by_role("heading", name="Run a task", exact=True).wait_for()


def check():
    OUT.mkdir(parents=True, exist_ok=True)
    with Personal() as app, sync_playwright() as p:
        app.setup()
        original = app.approve(app.solution("def square(n: int = 7) -> int:\n    return n * n\n", filename="square.py"))
        browser = p.chromium.launch(
            executable_path=os.environ.get(
                "SPL_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            ),
            headless=True,
        )
        errors = []
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page.on("pageerror", lambda error: errors.append(str(error)))
        signin(page, app)
        if not (OUT / "before-home-1440.png").exists():
            capture(page, "before-home-1440.png")
        page.goto(app.origin + "/#solution/" + original["id"])
        expect(page).to_have_url(app.origin + "/#function/" + original["id"])
        page.get_by_text(re.compile(r"Version 1 · [a-f0-9]{7}$")).wait_for()
        expect(page.get_by_role("link", name="Functions", exact=True)).to_be_visible()
        page.get_by_role("button", name="New version", exact=True).click()
        expect(page.get_by_label("Python source", exact=True)).to_have_value(original["source"])
        page.get_by_label("Python source", exact=True).fill("def square(n: int = 7) -> int:\n    return n * n + 1\n")
        expect(page.get_by_role("button", name="Create version", exact=True)).to_be_enabled()
        capture(page, "new-version-1440.png")
        page.get_by_role("button", name="Create version", exact=True).click()
        page.get_by_text(re.compile(r"Version 2 · [a-f0-9]{7}$")).wait_for()
        expect(page.get_by_text("Status: Not approved", exact=True)).to_be_visible()
        fresh = app.request("/functions/" + page.url.rsplit("/", 1)[-1])
        assert fresh["function_id"] == original["function_id"] and fresh["state"] == "draft"
        assert fresh["function_ref"]["object_id"] == original["function_ref"]["object_id"]
        assert fresh["function_ref"]["version_id"] != original["function_ref"]["version_id"]
        page.goto(app.origin + "/#home")
        page.get_by_role("combobox", name="Function or Agent", exact=True).select_option(original["id"])
        expect(page.get_by_role("link", name="Version 2 · awaiting approval", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Run", exact=True)).to_be_enabled()
        capture(page, "home-pending-1440.png")
        page.get_by_role("button", name="Run", exact=True).click()
        page.get_by_role("heading", name="Result", exact=True).wait_for()
        assert page.locator("pre").first.inner_text().strip() == "49"
        page.goto(app.origin + "/#settings/integrations")
        page.get_by_role("heading", name="Approved Functions and Agents over MCP", exact=True).wait_for()
        expect(page.locator("pre").first).to_contain_text("spl.personal.registry_mcp")
        form = page.locator("#registry-mcp-create")
        form.get_by_label("Name", exact=True).fill("Browser acceptance")
        form.get_by_label("square · Version 1", exact=True).check()
        form.get_by_role("button", name="Create connection", exact=True).click()
        expect(page.get_by_role("heading", name="Save this configuration now", exact=True)).to_be_visible()
        page.get_by_role("button", name="Close configuration", exact=True).click()
        expect(page.get_by_role("heading", name="Save this configuration now", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Revoke", exact=True).click()
        expect(page.get_by_text(re.compile("Browser acceptance · Revoked"))).to_be_visible()
        capture(page, "integrations-1440.png")
        page.goto(app.origin + "/#function/" + fresh["id"])
        page.get_by_role("button", name="Approve code", exact=True).click()
        page.get_by_text("Status: Approved", exact=True).wait_for()
        page.get_by_text("Version history", exact=True).click()
        expect(page.get_by_role("link", name="Version 1", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="Version 2", exact=True)).to_be_visible()
        capture(page, "versions-1440.png")
        page.get_by_role("link", name="Run on Home", exact=True).click()
        expect(page.locator('[data-argument="n"]')).to_have_value("7")
        page.get_by_role("button", name="Run", exact=True).click()
        page.get_by_role("heading", name="Result", exact=True).wait_for()
        assert page.locator("pre").first.inner_text().strip() == "50"
        capture(page, "task-1440.png")
        task = app.request("/python/tasks")[0]
        assert task["function_ref"] == fresh["function_ref"] and task["result"] == 50
        mobile = browser.new_context(
            viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True, color_scheme="dark"
        )
        small = mobile.new_page()
        small.on("pageerror", lambda error: errors.append(str(error)))
        signin(small, app)
        small.goto(app.origin + "/#solution/" + fresh["id"])
        small.get_by_text(re.compile(r"Version 2 · [a-f0-9]{7}$")).wait_for()
        small.get_by_text("Version history", exact=True).click()
        expect(small.get_by_role("link", name="Version 1", exact=True)).to_be_visible()
        capture(small, "versions-375.png")
        small.get_by_role("link", name="Version 1", exact=True).click()
        small.get_by_text(re.compile(r"Version 1 · [a-f0-9]{7}$")).wait_for()
        expect(small.get_by_text("Status: Approved", exact=True)).to_be_visible()
        assert small.locator("body").evaluate("(e)=>e.scrollWidth<=innerWidth"), "Horizontal overflow"
        page.goto(app.origin + "/#function/" + fresh["id"])
        page.get_by_role("button", name="Prepare worker export", exact=True).click()
        page.get_by_role("heading", name="Review dependency lock", exact=True).wait_for()
        expect(page.get_by_role("region", name="Dependency lock review")).to_contain_text("jsonschema==4.26.0")
        capture(page, "dependency-lock-1440.png")
        page.get_by_role("button", name="Confirm lock and create version", exact=True).click()
        page.get_by_text(re.compile(r"Version 3 · [a-f0-9]{7}$")).wait_for()
        expect(page.get_by_text("Status: Not approved", exact=True)).to_be_visible()
        head = app.request("/functions")[0]
        assert head["id"] == fresh["id"] and head["pending_version"]["version"] == 3
        assert not errors, errors
        print(
            "PASS: approved default survives draft, canonical redirects, real version approval/history/result, HTTP connection create/close/revoke, pinned mobile read, dependency lock review creates a separate unapproved version; no page errors."
        )
        browser.close()


if __name__ == "__main__":
    check()
