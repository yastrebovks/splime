"""B1 owner controls, lowering confirmation and actual resident-model list."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, operation
from model_support import prepare
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def main():
    with Personal() as app, sync_playwright() as p:
        for profile in ["qwen3.6-35b-a3b", "qwen3.5-4b"]:
            prepare(app, profile)
        r = app.request("/resources")
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": r["policy"]["revision"],
                "limits": {**r["resource_presets"]["balanced"], "memory_cap_bytes": 65 << 30},
            },
            method="PATCH",
        )
        for profile in ["qwen3.6-35b-a3b", "qwen3.5-4b"]:
            app.request("/local-ai/runtime/load", {"profile_id": profile})
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        signin(page, app)
        page.goto(app.origin + "/#settings/resources?view=advanced")
        field = page.get_by_label("Resident models", exact=True)
        expect(field).to_have_value("0")
        field.fill("1")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_role("dialog")).to_be_visible()
        page.get_by_role("button", name="Confirm and save", exact=True).click()
        expect(page.get_by_text("Saved", exact=True)).to_be_visible()
        assert app.request("/resources")["policy"]["limits"]["model_resident_limit"] == 1
        page.reload()
        expect(page.get_by_label("Resident models", exact=True)).to_have_value("1")
        expect(page.get_by_text("Auto currently allows 2", exact=False)).to_be_visible()
        page.goto(app.origin + "/#library/models")
        page.locator('[data-native-model-id="qwen3.5-4b"]').click()
        expect(page.get_by_text("Loaded:", exact=False)).to_contain_text("qwen3.6-35b-a3b")
        expect(page.get_by_text("Loaded:", exact=False)).to_contain_text("qwen3.5-4b")
        check(page, "resident-model-list-1440")
        page.screenshot(path=str(OUT / "after-models-1440.png"))
        assert app.request("/resources")["policy"]["limits"]["model_resident_limit"] == 1
        touch = browser.new_page(
            viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True, color_scheme="dark"
        )
        signin(touch, app)
        touch.goto(app.origin + "/#settings/resources?view=advanced")
        touch.get_by_label("Resident models", exact=True).scroll_into_view_if_needed()
        check(touch, "resident-resources-375")
        touch.screenshot(path=str(OUT / "after-resources-375.png"))
        assert touch.get_by_label("Resident models", exact=True).bounding_box()["height"] >= 44
        browser.close()
    (OUT / "browser.json").write_text(json.dumps(checks, indent=2))
    print("B1 browser PASS; two PNG; axe critical/serious0")


if __name__ == "__main__":
    main()
