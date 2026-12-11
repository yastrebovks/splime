"""Actual qualification UI, retained polling state and accessible narrow layout."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, wait
from model_support import prepare
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def main():
    with Personal() as app, sync_playwright() as p:
        prepare(app, "qwen3.5-4b")
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#models")
        page.locator('[data-native-model-id="qwen3.5-4b"]').click()
        section = page.get_by_role("region", name="Model qualification")
        expect(section).to_contain_text("Not qualified on this computer")
        page.get_by_role("button", name="Qualify on this computer", exact=True).click()
        expect(page.get_by_role("button", name="Cancel qualification", exact=True)).to_be_visible()
        q = wait(
            lambda: app.request("/local-ai/catalog")["profiles"],
            lambda ms: any(
                m["id"] == "qwen3.5-4b" and (m.get("qualification") or {}).get("status") in {"Runs well", "Runs slowly"}
                for m in ms
            ),
            seconds=120,
        )
        expect(section).to_contain_text("Tokens per second", timeout=5000)
        section.scroll_into_view_if_needed()
        check(page, "qualification-1440")
        page.screenshot(path=str(OUT / "after-qualification-1440.png"))
        page.get_by_role("button", name="Qualify on this computer", exact=True).focus()
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.tagName") in {"BUTTON", "SUMMARY", "A", "TEXTAREA"}
        touch = browser.new_page(
            viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True, color_scheme="dark"
        )
        signin(touch, app)
        touch.goto(app.origin + "/#models")
        touch.locator('[data-native-model-id="qwen3.5-4b"]').click()
        region = touch.get_by_role("region", name="Model qualification")
        expect(region).to_contain_text("Tokens per second")
        region.scroll_into_view_if_needed()
        assert touch.get_by_role("button", name="Qualify on this computer", exact=True).bounding_box()["height"] >= 44
        check(touch, "qualification-375")
        touch.screenshot(path=str(OUT / "after-qualification-375.png"))
        touch.goto(app.origin + "/#library/agents?new=1")
        touch.get_by_role("heading", name="New Agent", exact=True).wait_for()
        expect(touch.get_by_text("Runs well on this computer.", exact=False)).to_be_visible()
        touch.get_by_role("combobox", name="Model", exact=True).select_option("qwen3.6-35b-a3b")
        expect(
            touch.get_by_text("Not qualified on this computer for the current configuration.", exact=False)
        ).to_be_visible()
        check(touch, "agent-qualification-warning-375")
        assert not errors, errors
        browser.close()
    (OUT / "browser.json").write_text(json.dumps({"checks": checks, "errors": errors, "screenshots": 2}, indent=2))
    print("B4 browser PASS: qualification1440/375 and Agent warning; axe critical/serious0")


if __name__ == "__main__":
    main()
