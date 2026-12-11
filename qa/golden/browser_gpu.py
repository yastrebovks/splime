"""GPU changed-screen smoke on the installed product, 1440 dark and 375."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal
from model_support import prepare
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
OUT.mkdir(parents=True, exist_ok=True)


def main():
    errors = []
    with Personal() as app, sync_playwright() as p:
        prepare(app, "qwen3.5-4b")
        app.request("/local-ai/runtime/load", {"profile_id": "qwen3.5-4b"})
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark", locale="ru-RU")
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#setup")
        expect(page.get_by_role("heading", name="Graphics", exact=True)).to_be_visible()
        expect(page.get_by_text("Metal available", exact=True)).to_be_visible()
        before = app.request("/local-ai/runtime")["process_identity"]
        page.get_by_role("button", name="Rescan hardware", exact=True).click()
        receipt = page.locator("[role=status][aria-live=polite]").filter(has_text="Hardware refreshed.")
        expect(receipt).to_be_visible()
        expect(receipt.locator("time")).to_be_visible()
        assert receipt.locator("time").get_attribute("datetime")
        expect(page.get_by_text("Commands are for copying; splime never executes them.", exact=True)).to_have_count(0)
        assert app.request("/local-ai/runtime")["process_identity"] == before
        for width, height in [(1440, 900), (375, 812)]:
            page.set_viewport_size({"width": width, "height": height})
            (
                receipt if width == 375 else page.get_by_role("heading", name="Graphics", exact=True)
            ).scroll_into_view_if_needed()
            check(page, "setup-" + str(width))
            page.screenshot(path=str(OUT / ("setup-" + str(width) + ".png")))
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(app.origin + "/#settings/resources")
        page.locator("#resource-policy > details > summary").first.click()
        expect(page.get_by_role("combobox", name="GPU device", exact=True)).to_be_visible()
        page.get_by_role("combobox", name="GPU use", exact=True).select_option("off")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_text("Saved", exact=True)).to_be_visible()
        page.get_by_role("combobox", name="GPU use", exact=True).select_option("auto")
        page.get_by_role("button", name="Save", exact=True).click()
        for width, height in [(1440, 900), (375, 812)]:
            page.set_viewport_size({"width": width, "height": height})
            page.get_by_role("combobox", name="GPU device", exact=True).scroll_into_view_if_needed()
            check(page, "resources-" + str(width))
            page.screenshot(path=str(OUT / ("resources-" + str(width) + ".png")))
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(app.origin + "/#library/models")
        page.get_by_role("button", name="Qwen/Qwen3.5-4B", exact=True).click()
        expect(page.get_by_text("Backend: Metal · 33 offloaded layers · GPU verified", exact=True)).to_be_visible()
        for width, height in [(1440, 900), (375, 812)]:
            page.set_viewport_size({"width": width, "height": height})
            check(page, "models-" + str(width))
            page.screenshot(path=str(OUT / ("models-" + str(width) + ".png")))
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement!==document.body")
        browser.close()
        assert not errors, errors
    (OUT / "browser.json").write_text(
        json.dumps(
            {
                "checks": checks,
                "errors": errors,
                "screenshots": 6,
                "locale": "ru-RU",
                "rescan_preserves_loaded_model": True,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
