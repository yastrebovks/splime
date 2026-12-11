"""Actual B6 connection scope, private-view lifecycle and narrow-screen controls."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal
from model_support import prepare
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def main():
    with Personal() as app, sync_playwright() as p:
        prepare(app, "qwen3.5-4b")
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        errors = []
        for width in [1440, 375]:
            page = browser.new_page(
                viewport={"width": width, "height": 900 if width == 1440 else 812},
                color_scheme="dark",
                has_touch=width == 375,
                is_mobile=width == 375,
            )
            page.on("pageerror", lambda e: errors.append(str(e)))
            signin(page, app)
            page.goto(app.origin + "/#settings/integrations")
            page.get_by_role("button", name="Model API", exact=True).click()
            form = page.locator("#model-api-create")
            form.get_by_label("Connection name", exact=True).fill("Local API " + str(width))
            profile = form.locator('[name="profile"][value="qwen3.5-4b"]')
            profile.check()
            form.get_by_role("checkbox", name="Embeddings", exact=True).check()
            create = form.get_by_role("button", name="Create model API connection", exact=True)
            create.click()
            expect(page.get_by_role("alert")).to_contain_text("Match Chat completions")
            expect(form.get_by_label("Connection name", exact=True)).to_have_value("Local API " + str(width))
            expect(profile).to_be_checked()
            form.get_by_role("checkbox", name="Embeddings", exact=True).uncheck()
            create.click()
            # While the private config is present, assert booleans only: no DOM dump containing tokens.
            page.wait_for_function("() => !!document.querySelector('[aria-label=\"Model API configuration\"]')")
            assert page.evaluate(
                "document.querySelector('[aria-label=\"Model API configuration\"] pre').textContent.includes('from openai import OpenAI')"
            )
            page.get_by_role("button", name="Close configuration", exact=True).click()
            assert page.locator('[aria-label="Model API configuration"]').count() == 0
            page.get_by_role("button", name="Revoke", exact=True).last.click()
            expect(page.get_by_text("Local API " + str(width) + " · Revoked", exact=False)).to_be_visible()
            assert page.locator(".primary").count() == 1
            if width == 375:
                assert create.bounding_box()["height"] >= 44
            create.focus()
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.tagName") in {"A", "BUTTON", "SUMMARY", "INPUT", "SELECT"}
            page.locator("h2").last.scroll_into_view_if_needed()
            check(page, "model-api-" + str(width))
            page.screenshot(path=str(OUT / ("after-model-api-" + str(width) + ".png")))
            page.close()
        assert not errors, errors
        browser.close()
    (OUT / "browser.json").write_text(
        json.dumps(
            {
                "checks": checks,
                "errors": errors,
                "scope_error_preserves_form": True,
                "private_view_closed_before_capture": True,
                "screenshots": 2,
            },
            indent=2,
        )
    )
    print("B6 browser PASS: actual create/config/hide/revoke1440/375, axe critical/serious0")


if __name__ == "__main__":
    main()
