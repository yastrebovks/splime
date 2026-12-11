"""A6: real browser resume from an interrupted runtime-setup record; no PNG."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, wait
from model_support import prepare, PROFILE
from browser_registry import signin
from browser_stage2_a import check, checks


def main():
    with Personal() as app, sync_playwright() as p:
        prepare(app)
        app.stop()
        path = app.home / "local-ai" / ("model-" + PROFILE + ".json")
        record = json.loads(path.read_text())
        record.update(state="setting_up", hash_verified=False)
        path.write_text(json.dumps(record))
        app.start()
        assert app.request("/local-ai/models/" + PROFILE)["state"] == "needs_setup"
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        signin(page, app)
        page.goto(app.origin + "/#library/models")
        page.locator('[data-native-model-id="' + PROFILE + '"]').click()
        expect(page.get_by_role("button", name="Set up runtime", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Pause download", exact=True)).to_have_count(0)
        expect(page.get_by_role("alert")).to_contain_text("Runtime setup was interrupted")
        page.locator("#native-model-consent").check()
        page.get_by_role("button", name="Set up runtime", exact=True).click()
        wait(lambda: app.request("/local-ai/models/" + PROFILE), lambda r: r["state"] == "ready", seconds=60)
        expect(page.get_by_role("button", name="Send", exact=True)).to_be_visible(timeout=10000)
        check(page, "runtime-setup-recovery-and-resume")
        browser.close()
    (Path(os.environ["SPL_GOLDEN_EVIDENCE"]) / "browser-setup-recovery.json").write_text(json.dumps(checks, indent=2))
    print("A6 browser resume PASS; axe critical/serious0, no overflow, no new PNG")


if __name__ == "__main__":
    main()
