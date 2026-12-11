"""Real owner import review/copy/provenance/removal at desktop and touch sizes."""

import json
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def main():
    from spl.hardware import cache_directory

    with Personal() as app, sync_playwright() as p:
        legacy = next(
            m for m in app.request("/python/model/catalog") if "0.5B" in m["title"] and "Q4_K_M" in m["title"]
        )
        original = cache_directory() / (legacy["sha256"] + ".gguf")
        assert original.is_file()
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
            page.goto(app.origin + "/#models")
            page.get_by_role("button", name="Import a model", exact=True).click()
            page.get_by_label("Absolute path to GGUF file", exact=True).fill(str(original))
            page.get_by_role("button", name="Preview source", exact=True).click()
            review = page.get_by_role("region", name="Import review")
            expect(review).to_be_visible()
            page.get_by_label("Imported model name", exact=True).fill("My cached Qwen " + str(width))
            page.get_by_text("Chain of provenance", exact=True).click()
            page.get_by_label("Original model", exact=True).fill("Qwen2.5 0.5B Instruct")
            page.get_by_label("Quantization", exact=True).fill("Q4_K_M")
            page.get_by_label("Original model", exact=True).focus()
            page.wait_for_timeout(750)
            expect(page.get_by_label("Original model", exact=True)).to_have_value("Qwen2.5 0.5B Instruct")
            assert page.evaluate("document.activeElement.name==='original'")
            page.get_by_role("button", name=re.compile(r"^Agree and import · ")).click()
            saved = page.get_by_role("region", name="Saved import")
            expect(saved.get_by_role("status")).to_contain_text("Ready", timeout=90000)
            saved.get_by_text("Metadata and chain of provenance", exact=True).click()
            expect(saved.get_by_text("Imported — not catalog-signed", exact=True)).to_be_visible()
            expect(saved.locator("pre")).to_contain_text("Qwen2.5 0.5B Instruct")
            saved.get_by_role("heading").scroll_into_view_if_needed()
            check(page, "import-provenance-" + str(width))
            page.screenshot(path=str(OUT / ("after-import-" + str(width) + ".png")))
            saved.get_by_text("Remove managed files", exact=True).click()
            saved.get_by_role("button", name="Confirm managed-file removal", exact=True).click()
            saved.get_by_role("button", name="Remove this import's files", exact=True).click()
            expect(saved.get_by_role("status")).to_contain_text("Deleted")
            assert original.is_file()
            page.close()
        assert not errors, errors
        browser.close()
    (OUT / "browser.json").write_text(
        json.dumps(
            {
                "checks": checks,
                "errors": errors,
                "review_copy_remove": True,
                "draft_focus_retained": True,
                "screenshots": 2,
            },
            indent=2,
        )
    )
    print("B7 browser PASS: actual preview/copy/provenance/remove1440/375, axe critical/serious0")


if __name__ == "__main__":
    main()
