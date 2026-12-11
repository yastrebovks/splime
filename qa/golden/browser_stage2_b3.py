"""Real scoped Function/editor and strict Agent output, desktop/mobile smoke."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, operation
from model_support import prepare
from agent_support import finish
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["category"],
    "properties": {"category": {"type": "string", "enum": ["work", "personal"]}},
}


def main():
    with Personal() as app, sync_playwright() as p:
        app.setup()
        prepare(app)
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#library/functions?new=1")
        page.get_by_label("Python source", exact=True).fill(
            "from splime_task import client\ndef classify_note(note: str) -> dict:\n    return client.models.generate(note)\n"
        )
        page.get_by_text("Model access", exact=True).click()
        page.get_by_role("checkbox", name="Allow this Function to call local models", exact=True).check()
        profiles = page.locator("[data-model-scope-profile]")
        expect(profiles.first).to_be_visible()
        for checkbox in profiles.all():
            checkbox.uncheck()
        page.locator('[data-model-scope-profile="qwen3.5-4b"]').check()
        page.get_by_label("Model calls", exact=True).fill("2")
        page.get_by_label("Model tokens", exact=True).fill("4096")
        page.get_by_role("button", name="Create function", exact=True).click()
        expect(page.get_by_text("Status: Not approved", exact=True)).to_be_visible()
        expect(page.get_by_text("Allowed profiles:", exact=False)).to_contain_text("qwen3.5-4b · 2 calls · 4096 tokens")
        check(page, "function-model-scope-review-1440")
        page.screenshot(path=str(OUT / "after-model-scope-1440.png"))
        touch = browser.new_page(
            viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True, color_scheme="dark"
        )
        touch.on("pageerror", lambda e: errors.append(str(e)))
        signin(touch, app)
        touch.goto(app.origin + "/#library/agents?new=1")
        thinking = touch.get_by_label("Thinking", exact=True)
        thinking.select_option("on")
        touch.get_by_text("Structured output", exact=True).click()
        field = touch.get_by_label("JSON object schema", exact=True)
        field.fill(json.dumps(SCHEMA))
        field.focus()
        touch.wait_for_timeout(650)
        expect(field).to_have_value(json.dumps(SCHEMA))
        expect(thinking).to_have_value("on")
        assert thinking.bounding_box()["height"] >= 44
        field.evaluate('e=>e.scrollIntoView({block: "center"})')
        check(touch, "structured-agent-editor-375")
        touch.screenshot(path=str(OUT / "after-structured-editor-375.png"))
        saved = app.request(
            "/agents",
            {
                "operation_id": operation(),
                "agent_id": None,
                "definition": {
                    "name": "Note classifier",
                    "instructions": "Classify the note using the requested schema.",
                    "model_profile": "qwen3.5-4b",
                    "tools": [],
                    "delegates": [],
                    "repair_attempts": 0,
                    "thinking": "off",
                    "output_schema": SCHEMA,
                    "budgets": {"steps": 2, "tokens": 4096, "seconds": 60, "tool_calls": 0, "depth": 0, "fanout": 0},
                },
            },
        )
        saved = app.request(
            "/agents/" + saved["id"] + "/approve",
            {"operation_id": operation(), "definition_digest": saved["definition_digest"]},
        )
        run = finish(
            app,
            app.request(
                "/agents/runs",
                {"operation_id": operation(), "agent_id": saved["id"], "prompt": "Book the team meeting room."},
            ),
        )
        assert run["result"] == {"category": "work"} and run["end_confirmed"]
        page.goto(app.origin + "/#agent-run/" + run["id"])
        expect(page.get_by_role("heading", name="Result", exact=True)).to_be_visible()
        expect(page.locator("pre").first).to_contain_text('"category": "work"')
        check(page, "validated-agent-result-1440")
        page.screenshot(path=str(OUT / "after-structured-result-1440.png"))
        assert not errors, errors
        browser.close()
    (OUT / "browser.json").write_text(json.dumps({"checks": checks, "errors": errors, "screenshots": 3}, indent=2))
    print("B3 browser PASS: Function scope and Agent schema/result,1440/375,axe0;3 PNG")


if __name__ == "__main__":
    main()
