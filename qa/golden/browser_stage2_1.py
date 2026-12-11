"""Changed-screen smoke: real owner APIs, English picker, code Ask and cleanup."""

import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, operation, wait
from model_support import prepare
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
OUT.mkdir(parents=True, exist_ok=True)


def main():
    with Personal() as app, sync_playwright() as p:
        folder = app.root / "data"
        folder.mkdir()
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark", locale="ru-RU")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#settings/advanced")
        page.get_by_role("heading", name="Sandbox defaults", exact=True).wait_for()
        page.get_by_label("Network", exact=True).select_option("allowlist")
        page.locator('[data-sandbox-field="hosts"]').fill("api.example.com")
        page.get_by_role("button", name="Add folder", exact=True).click()
        page.get_by_role("button", name="Review changes", exact=True).click()
        expect(page.get_by_role("alert")).to_contain_text("absolute host folder")
        page.get_by_label("Host folder 1", exact=True).fill(str(folder))
        page.get_by_label("Container folder 1", exact=True).fill("/inputs/data")
        page.get_by_label("Access 1", exact=True).select_option("rw")
        page.locator('[data-sandbox-limit="cpu_millicores"]').fill("1,5")
        page.locator('[data-sandbox-limit="cpu_millicores"]').press("Tab")
        page.get_by_role("button", name="Review changes", exact=True).click()
        review = page.get_by_role("region", name="Sandbox review")
        expect(review).to_contain_text("api.example.com")
        expect(review).to_contain_text(str(folder))
        expect(review).to_contain_text("/inputs/data")
        expect(review).to_contain_text("rw")
        expect(review).to_contain_text("1.5 cores")
        expect(review.locator('[title="cpu millicores: 1000 → 1500"]')).to_be_visible()
        review.scroll_into_view_if_needed()
        check(page, "sandbox-values-1440")
        page.screenshot(path=str(OUT / "sandbox-values-1440.png"))
        page.set_viewport_size({"width": 375, "height": 812})
        page.get_by_label("Host folder 1", exact=True).scroll_into_view_if_needed()
        check(page, "folder-rows-375")
        page.screenshot(path=str(OUT / "folder-rows-375.png"))
        page.set_viewport_size({"width": 1440, "height": 900})
        prepare(app, "qwen3.5-4b")
        profile = app.request("/sandbox/defaults")["profile"]
        source = "def public():\n import os, json\n return True\n"
        a = app.request(
            "/agents",
            {
                "operation_id": operation(),
                "agent_id": None,
                "definition": {
                    "name": "Coordinator",
                    "model_profile": "qwen3.5-4b",
                    "instructions": "Call propose_function exactly once using this JSON argument object: "
                    + json.dumps({"source": source, "dependencies": ["os", "json"]})
                    + " . The source ends at its JSON string boundary. Then report the tool result. /no_think",
                    "tools": [],
                    "delegates": [],
                    "repair_attempts": 0,
                    "thinking": "off",
                    "budgets": {"steps": 3, "tokens": 8192, "seconds": 120, "tool_calls": 1, "depth": 0, "fanout": 0},
                    "propose_function": {
                        "approval": "ask",
                        "profile": profile,
                        "auto_confirmed": False,
                        "confirmations": [],
                    },
                },
            },
        )
        a = app.request(
            "/agents/" + a["id"] + "/approve",
            {"operation_id": operation(), "definition_digest": a["definition_digest"]},
        )
        r = app.request(
            "/agents/runs", {"operation_id": operation(), "agent_id": a["id"], "prompt": "Propose the exact code now."}
        )
        r = wait(
            lambda: app.request("/agents/runs/" + r["id"]),
            lambda r: r["state"] in {"waiting_for_answer", "failed", "unknown", "succeeded"},
            seconds=90,
        )
        assert r["state"] == "waiting_for_answer", r
        page.goto(app.origin + "/#agent-run/" + r["id"])
        pending = page.get_by_role("region", name="Pending approval")
        expect(pending).to_contain_text("Run this proposed code in the sandbox?")
        expect(pending).to_contain_text(r["pending"]["source_digest"])
        expect(pending.locator("pre").filter(has_text="{}")).to_have_count(0)
        expect(pending).to_contain_text("standard library, not installed")
        expect(page.get_by_text("Called propose_function", exact=True)).to_be_visible()
        check(page, "code-ask-1440")
        page.screenshot(path=str(OUT / "code-ask-1440.png"))
        pending.get_by_role("button", name="Deny", exact=True).click()
        wait(
            lambda: app.request("/agents/runs/" + r["id"]),
            lambda r: r["state"] in {"succeeded", "failed", "budget_steps"},
            seconds=90,
        )
        expect(page.get_by_role("region", name="Pending approval")).to_have_count(0, timeout=10000)
        check(page, "terminal-run-1440")
        page.screenshot(path=str(OUT / "terminal-run-1440.png"))
        page.goto(app.origin + "/#library/functions")
        page.locator("[data-generated-draft-filter]").select_option("generated")
        expect(page.get_by_role("heading", name="Generated drafts · Coordinator · v1", exact=True)).to_be_visible()
        expect(page.get_by_role("table", name="Functions")).to_contain_text("Generated draft")
        expect(page.get_by_role("table", name="Functions")).to_contain_text("—")
        page.get_by_role("button", name="Review unused drafts", exact=True).click()
        delete = page.get_by_role("region", name="Delete unused generated drafts")
        expect(delete).to_contain_text("public")
        check(page, "generated-drafts-1440")
        page.screenshot(path=str(OUT / "generated-drafts-1440.png"))
        delete.get_by_role("button", name="Delete listed drafts", exact=True).click()
        expect(page.get_by_role("alert")).to_contain_text("Confirm the exact listed drafts")
        assert app.request("/functions")
        box = delete.get_by_role("checkbox").bounding_box()
        assert box["width"] <= 24 and box["height"] <= 24, box
        delete.get_by_role("checkbox").check()
        delete.get_by_role("button", name="Delete listed drafts", exact=True).click()
        expect(page.get_by_role("heading", name="Generated drafts · Coordinator · v1", exact=True)).to_have_count(0)
        page.goto(app.origin + "/#library/models")
        page.get_by_role("button", name="Import a model", exact=True).click()
        expect(page.get_by_role("button", name="Choose GGUF file", exact=True)).to_be_visible()
        check(page, "import-picker-1440")
        page.screenshot(path=str(OUT / "import-picker-1440.png"))
        from spl.hardware import cache_directory

        m = next(
            m
            for m in app.request("/python/model/catalog")
            if "Qwen2.5" in m["title"] and "0.5B" in m["title"] and "Q4_K_M" in m["title"]
        )
        page.get_by_label("GGUF file", exact=True).set_input_files(str(cache_directory() / (m["sha256"] + ".gguf")))
        expect(page.get_by_role("heading", name="Review exact source", exact=True)).to_be_visible(timeout=120000)
        assert page.get_by_label("Absolute path to GGUF file", exact=True).input_value().endswith(".gguf")
        check(page, "uploaded-review-1440")
        assert app.request("/local-ai/imports") == []
        browser.close()
        assert not errors, errors
    (OUT / "browser.json").write_text(
        json.dumps(
            {
                "checks": checks,
                "errors": errors,
                "screenshots": 6,
                "locale": "ru-RU",
                "upload_actual_cached_file": True,
                "draft_deletion_isolated_home": True,
            },
            indent=2,
        )
    )
    print("Stage2.1 browser PASS: six PNG, axe0, real picker and owner decisions")


if __name__ == "__main__":
    main()
