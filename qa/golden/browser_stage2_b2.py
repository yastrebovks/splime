"""B2 editor smoke: pair estimate, retained cross-model pin, approval review."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal
from model_support import prepare
from browser_registry import signin
from browser_stage2_a import check, checks
from gp35_cross_model_delegation import approved, SMALL, LARGE

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def main():
    with Personal() as app, sync_playwright() as p:
        for model in [SMALL, LARGE]:
            prepare(app, model)
        child = approved(app, "Large review worker", LARGE, "Answer briefly.")
        catalog = app.request("/local-ai/catalog")["profiles"]
        total = sum(
            next(m for m in catalog if m["id"] == id)["fit"]["terms"]["resident_bytes"] for id in [SMALL, LARGE]
        )
        expected = f"{total / 1e9:.1f} GB"
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        signin(page, app)
        page.goto(app.origin + "/#library/agents?new=1")
        page.get_by_label("Name", exact=True).fill("Small review coordinator")
        page.get_by_label("Instructions", exact=True).fill("Delegate work to the approved worker.")
        page.get_by_label("Model", exact=True).select_option(SMALL)
        page.get_by_text("Delegation", exact=True).click()
        delegate = page.get_by_role("checkbox", name=f"Large review worker · Version {child['version']}", exact=True)
        expect(delegate).to_be_visible()
        delegate.check()
        expect(page.get_by_text("Estimated resident memory", exact=False)).to_contain_text(expected)
        page.get_by_label("Model", exact=True).select_option(LARGE)
        page.get_by_label("Model", exact=True).select_option(SMALL)
        expect(delegate).to_be_checked()
        check(page, "cross-model-editor-1440")
        page.get_by_role("button", name="Create version", exact=True).click()
        page.get_by_role("heading", name="Declared delegates", exact=True).wait_for()
        expect(page.get_by_role("listitem").filter(has_text="Large review worker")).to_be_visible()
        saved = next(a for a in app.request("/agents") if a["name"] == "Small review coordinator")
        assert saved["definition"]["delegates"][0]["agent_ref"] == child["agent_ref"]
        assert saved["definition"]["model_profile"] == SMALL
        check(page, "cross-model-review-1440")
        touch = browser.new_page(
            viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True, color_scheme="dark"
        )
        signin(touch, app)
        touch.goto(app.origin + "/#library/agents?new=1")
        touch.get_by_label("Model", exact=True).select_option(SMALL)
        touch.get_by_text("Delegation", exact=True).click()
        expect(
            touch.get_by_role("checkbox", name=f"Large review worker · Version {child['version']}", exact=True)
        ).to_be_visible()
        check(touch, "cross-model-editor-375")
        assert touch.get_by_label("Model", exact=True).bounding_box()["height"] >= 44
        assert not errors, errors
        browser.close()
    (OUT / "browser.json").write_text(
        json.dumps({"checks": checks, "errors": errors, "estimated_pair_bytes": total, "screenshots": 0}, indent=2)
    )
    print("B2 browser PASS:1440/375, axe critical/serious0; no additional PNG")


if __name__ == "__main__":
    main()
