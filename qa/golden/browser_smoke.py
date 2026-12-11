#!/usr/bin/env python3
"""Actual changed-screen smoke. Existing Chrome; no downloaded browser or response fixtures."""

from pathlib import Path
import os
import re
import subprocess
import sys

from playwright.sync_api import sync_playwright, expect
from support import Personal, wait

OUT = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", Path(__file__).resolve().parents[3] / "qa/evidence/runtime-r1"))


def check():
    OUT.mkdir(parents=True, exist_ok=True)
    with Personal() as app, sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.environ.get(
                "SPL_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            ),
            headless=True,
        )
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark", locale="ru-RU")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(app.origin)
        output = subprocess.check_output(
            [sys.executable, "-m", "spl.personal.launcher", "--home", str(app.home), "code"], env=app.env, text=True
        )
        page.get_by_label("One-time code").fill(re.findall(r"\b[0-9]{8}\b", output)[-1])
        page.get_by_role("button", name="Sign in", exact=True).click()
        page.goto(app.origin + "/#setup")
        page.get_by_role("button", name="Set up Python", exact=True).click()
        page.get_by_text("Ready", exact=True).wait_for()
        page.screenshot(path=str(OUT / "setup-1440.png"))
        page.goto(app.origin + "/#library/solutions?new=1")
        page.get_by_label("Python source", exact=True).fill(
            'from typing import Optional\ndef _helper(value):\n    return value\ndef add(z: float, a: float, b: float = 0.2, label: Optional[str] = "hello") -> float:\n    return z + a + b\n'
        )
        expect(page.locator("#python-name")).to_have_value("add")
        expect(page.locator("#python-entrypoint")).to_have_count(0)
        page.get_by_role("button", name="Create function", exact=True).click()
        expect(page.get_by_text("Status: Not approved", exact=True)).to_be_visible()
        page.get_by_role("button", name="Approve code", exact=True).click()
        page.get_by_role("link", name="Run on Home", exact=True).click()
        expect(page.locator("[data-argument]")).to_have_count(4)
        assert page.locator("[data-argument]").evaluate_all("(els)=>els.map(el=>el.dataset.argument)") == [
            "z",
            "a",
            "b",
            "label",
        ]
        expect(page.locator('[data-argument="label"]')).to_have_value("hello")
        page.locator('[data-argument="z"]').fill("0")
        page.locator('[data-argument="a"]').fill("2,3")
        page.locator('[data-argument="b"]').focus()
        expect(page.locator('[data-argument="a"]')).to_have_value("2.3")
        page.screenshot(path=str(OUT / "home-1440.png"))
        page.get_by_role("button", name="Run", exact=True).click()
        page.get_by_role("heading", name="Result", exact=True).wait_for()
        assert "2.5" in page.locator("pre").first.inner_text()
        page.goto(app.origin + "/#library/solutions?new=1")
        source = app.root / "divide.py"
        source.write_text("def divide(a: float, b: float = 0.0) -> float:\n    return a / b\n")
        with page.expect_file_chooser() as picker:
            page.get_by_role("button", name="Choose Python file", exact=True).click()
        picker.value.set_files(source)
        expect(page.locator("#python-name")).to_have_value("divide")
        expect(page.locator("#python-source")).to_have_value(source.read_text())
        page.screenshot(path=str(OUT / "upload-1440.png"))
        page.get_by_role("button", name="Create function", exact=True).click()
        page.get_by_role("button", name="Approve code", exact=True).click()
        page.get_by_role("link", name="Run on Home", exact=True).click()
        page.locator('[data-argument="a"]').fill("1")
        page.get_by_role("button", name="Run", exact=True).click()
        page.get_by_role("heading", name="ZeroDivisionError", exact=True).wait_for()
        expect(page.get_by_text("division by zero", exact=True)).to_be_visible()
        text = page.locator("main").inner_text()
        assert "divide.py" in text and "line 2" in text and "return a / b" in text
        assert "spl/personal" not in text
        page.screenshot(path=str(OUT / "error-1440.png"))
        page.goto(app.origin + "/#tasks?filter=attention")
        expect(page.get_by_role("table", name="Tasks").get_by_role("link", name="divide", exact=True)).to_be_visible()
        expect(page.get_by_role("table", name="Tasks").get_by_role("link", name="add", exact=True)).to_have_count(0)
        page.goto(app.origin + "/#tasks?filter=running")
        page.get_by_text("No tasks match this filter.", exact=True).wait_for()
        page.goto(app.origin + "/#models")
        model = app.request("/python/model/catalog")[0]
        page.get_by_role("button", name=model["title"], exact=True).click()
        page.get_by_label("I agree to download these files", exact=False).check()
        page.get_by_role("button", name="Download and set up", exact=True).click()
        page.get_by_text("Ready. Files and hashes verified.", exact=True).wait_for(timeout=30000)
        page.get_by_label("Prompt", exact=True).fill("Reply with the word hello.")
        page.get_by_role("button", name="Send", exact=True).click()
        page.get_by_text("Completed", exact=True).wait_for(timeout=60000)
        response = page.get_by_role("region", name="Model response")
        assert "hello" in response.locator("pre").inner_text().lower()
        assert "Metal On" in response.inner_text()
        page.screenshot(path=str(OUT / "model-1440.png"))
        page.get_by_label("Prompt", exact=True).fill("Count from 1 to 1000.")
        page.get_by_role("button", name="Send", exact=True).click()
        page.get_by_role("button", name="Cancel generation", exact=True).click()
        page.get_by_text("Cancelled", exact=True).wait_for(timeout=5000)
        page.goto(app.origin + "/#settings/resources")
        page.get_by_text(
            "Execution and queue switches apply to Advanced VM tasks. Trusted local functions use code approval and resource checks.",
            exact=True,
        ).wait_for()
        page.goto(app.origin + "/#settings/integrations")
        page.get_by_role("heading", name="Approved solutions over MCP", exact=True).wait_for()
        expect(page.get_by_role("heading", name="Available tools", exact=True)).to_be_visible()
        expect(page.get_by_text("add", exact=True)).to_be_visible()
        expect(page.get_by_text("divide", exact=True)).to_be_visible()
        assert "splime-approved-solutions" in page.locator("pre").first.inner_text()
        page.screenshot(path=str(OUT / "mcp-1440.png"))
        mobile = browser.new_context(
            viewport={"width": 375, "height": 812},
            is_mobile=True,
            has_touch=True,
            color_scheme="dark",
            storage_state=page.context.storage_state(),
        )
        # Session CSRF/generation is tab-scoped; sign in normally in this context too.
        small = mobile.new_page()
        small.on("pageerror", lambda error: errors.append(str(error)))
        small.goto(app.origin)
        if small.get_by_label("One-time code").count():
            output = subprocess.check_output(
                [sys.executable, "-m", "spl.personal.launcher", "--home", str(app.home), "code"], env=app.env, text=True
            )
            small.get_by_label("One-time code").fill(re.findall(r"\b[0-9]{8}\b", output)[-1])
            small.get_by_role("button", name="Sign in", exact=True).click()
        small.goto(app.origin + "/#home")
        small.get_by_role("heading", name="Run a task", exact=True).wait_for()
        small.screenshot(path=str(OUT / "home-375.png"))
        small.goto(app.origin + "/#models")
        small.get_by_role("button", name=model["title"], exact=True).click()
        small.get_by_text("Ready. Files and hashes verified.", exact=True).wait_for()
        small.screenshot(path=str(OUT / "model-375.png"))
        german = browser.new_context(
            viewport={"width": 1440, "height": 900},
            locale="de-DE",
            color_scheme="dark",
            storage_state=page.context.storage_state(),
        )
        de = german.new_page()
        de.on("pageerror", lambda error: errors.append(str(error)))
        de.goto(app.origin)
        if de.get_by_label("One-time code").count():
            output = subprocess.check_output(
                [sys.executable, "-m", "spl.personal.launcher", "--home", str(app.home), "code"], env=app.env, text=True
            )
            de.get_by_label("One-time code").fill(re.findall(r"\b[0-9]{8}\b", output)[-1])
            de.get_by_role("button", name="Sign in", exact=True).click()
        saved = next(s for s in app.request("/python/solutions") if s["entrypoint"] == "add")
        de.goto(app.origin + "/#home?solution=" + saved["id"])
        expect(de.locator("[data-argument]")).to_have_count(4)
        expect(de.locator('[data-argument="label"]')).to_have_value("hello")
        de.locator('[data-argument="a"]').fill("2,3")
        de.locator('[data-argument="b"]').focus()
        expect(de.locator('[data-argument="a"]')).to_have_value("2.3")
        de.goto(app.origin + "/#library/solutions?new=1")
        expect(de.get_by_role("button", name="Choose Python file", exact=True)).to_be_visible()
        expect(de.locator("#python-upload")).to_be_hidden()
        assert not errors, errors
        assert len(app.request("/python/tasks")) == 2
        print(
            "PASS: Setup, paste/upload, typed comma input, real result and user exception, model response/cancel, MCP config, mobile; 8 PNG; no page errors or response fixtures."
        )
        browser.close()


if __name__ == "__main__":
    check()
