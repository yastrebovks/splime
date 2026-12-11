import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path("qa/golden").resolve()))
from support import Personal
from browser_registry import signin
from playwright.sync_api import sync_playwright, expect

out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
with Personal() as app, sync_playwright() as p:
    browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    signin(page, app)
    page.goto(app.origin + "/#library/models")
    page.get_by_role("button", name="Qwen/Qwen3.5-4B", exact=True).click()
    expect(page.get_by_text("Compatibility details", exact=True)).to_be_visible()
    height = page.locator(".personal-master tbody tr").first.bounding_box()["height"]
    assert height <= 60, ("Model row became a vertical column", height)
    status = page.locator(".personal-master tbody tr").first.locator(".model-status")
    assert status.evaluate("(e)=>getComputedStyle(e).whiteSpace") == "nowrap"
    if not (out / "final-model-details-1440.png").exists():
        page.screenshot(path=str(out / "final-model-details-1440.png"))
    touch = browser.new_context(
        viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True, color_scheme="dark"
    )
    small = touch.new_page()
    signin(small, app)
    small.goto(app.origin + "/#settings/resources?view=advanced")
    expect(small.get_by_label("Context per slot (tokens)", exact=True)).to_be_visible()
    small.wait_for_timeout(250)
    assert small.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert small.locator(".console-shell").count() == 1
    if not (out / "final-resources-375.png").exists():
        small.screenshot(path=str(out / "final-resources-375.png"))
    print("Layout PASS: compact model status, no mobile overflow, visible Advanced, one shell")
    browser.close()
