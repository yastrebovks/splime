"""Owner provenance, actual Docker UI run, exact defaults and full code Ask."""

import json
import os
import secrets
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, operation, wait
from model_support import prepare
from browser_registry import signin
from browser_stage2_a import check, checks

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])


def main():
    with Personal() as app, sync_playwright() as p:
        defaults = app.request("/sandbox/defaults")
        assert app.request("/sandbox/status")["ready"]
        browser = p.chromium.launch(executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        errors = []
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#settings/advanced")
        page.get_by_role("heading", name="Sandbox defaults", exact=True).wait_for()
        page.get_by_label("Network", exact=True).select_option("full")
        page.get_by_role("checkbox", name="Run as container root", exact=True).check()
        page.get_by_role("button", name="Review changes", exact=True).click()
        expect(page.get_by_role("heading", name="Custom sandbox", exact=True)).to_be_visible()
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_role("alert")).to_contain_text("confirm every")
        assert app.request("/sandbox/defaults")["revision"] == defaults["revision"]
        for field in page.locator('[data-sandbox-confirm="defaults"]').all():
            field.check()
        for field in page.locator('[data-sandbox-confirm="defaults"]').all():
            box = field.bounding_box()
            assert box and box["width"] <= 24 and box["height"] <= 24, box
        page.get_by_role("heading", name="Custom sandbox", exact=True).scroll_into_view_if_needed()
        check(page, "sandbox-review-1440")
        page.screenshot(path=str(OUT / "after-sandbox-review-1440.png"))
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.locator("#sandbox-save-status")).to_contain_text("Saved. Defaults apply")
        saved = app.request("/sandbox/defaults")
        assert saved["profile"]["root"] and saved["profile"]["network"]["mode"] == "full"
        # This isolated test home restores strict defaults before any execution.
        preview = app.request("/sandbox/defaults/preview", {"profile": defaults["profile"]})
        app.request(
            "/sandbox/defaults",
            {
                "operation_id": operation(),
                "expected_revision": saved["revision"],
                "preview_id": preview["id"],
                "preview_digest": preview["digest"],
                "confirmations": [],
            },
            method="PUT",
        )
        page.close()
        page = browser.new_page(
            viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True, color_scheme="dark"
        )
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#setup")
        docker = page.get_by_role("heading", name="Generated and external code", exact=True)
        docker.wait_for()
        docker.evaluate("el=>el.scrollIntoView({block:'start'})")
        check(page, "docker-setup-375")
        page.screenshot(path=str(OUT / "after-docker-setup-375.png"))
        page.goto(app.origin + "/#library/functions?new=1")
        page.get_by_label("Python source", exact=True).fill("def bounded(n: int = 2) -> int:\n    return n * n\n")
        page.get_by_label("Code origin", exact=True).select_option("generated")
        page.get_by_text("Sandbox profile", exact=True).click()
        cpu = page.locator('[data-sandbox-limit="cpu_millicores"]')
        cpu.fill("1,5")
        cpu.press("Tab")
        expect(cpu).to_have_value("1.5")
        page.get_by_role("button", name="Create function", exact=True).click()
        page.get_by_role("button", name="Approve sandbox version", exact=True).wait_for()
        f = next(x for x in app.request("/functions") if x["entrypoint"] == "bounded")
        assert f["sandbox_profile"]["limits"]["cpu_millicores"] == 1500 and f["state"] == "draft"
        expect(page.get_by_text("Container limits enforced by Docker", exact=True).first).to_be_visible()
        page.get_by_role("checkbox", name=f["sandbox_warnings"]["cpu"], exact=True).check()
        page.get_by_role("button", name="Approve sandbox version", exact=True).click()
        page.get_by_role("link", name="Run on Home", exact=True).click()
        expect(page.get_by_role("button", name="Run", exact=True)).to_be_enabled()
        page.locator('[data-argument="n"]').fill("3")
        page.get_by_role("button", name="Run", exact=True).click()
        page.get_by_role("heading", name="Result", exact=True).wait_for(timeout=30000)
        task = next(t for t in app.request("/python/tasks") if t["function"] == "bounded")
        assert task["result"] == 9 and task["exit_confirmed"] and task["trust_mode"] == "docker_sandbox"
        check(page, "actual-docker-task-375")
        page.screenshot(path=str(OUT / "after-docker-task-375.png"))
        page.close()
        prepare(app, "qwen3.5-4b")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page.on("pageerror", lambda e: errors.append(str(e)))
        signin(page, app)
        page.goto(app.origin + "/#library/agents?new=1")
        page.get_by_label("Name", exact=True).fill("Code reviewer")
        nonce = secrets.token_hex(8)
        source = "def public() -> str:\n    return " + repr(nonce) + "\n"
        page.get_by_label("Instructions", exact=True).fill(
            "Call propose_function exactly once with source "
            + source
            + " and dependencies=[], then report the result. /no_think"
        )
        page.get_by_role("checkbox", name="Allow this Agent to propose Python code", exact=True).check()
        page.get_by_label("Approval for proposed code", exact=True).select_option("auto")
        explicit = page.get_by_role(
            "checkbox", name="I allow this Agent version to execute proposed code automatically", exact=False
        )
        expect(explicit).to_be_visible()
        explicit.check()
        page.get_by_label("Approval for proposed code", exact=True).select_option("ask")
        assert explicit.count() == 0
        page.get_by_role("button", name="Create version", exact=True).click()
        page.get_by_role("button", name="Approve Agent", exact=True).click()
        expect(page.get_by_role("link", name="Run on Home", exact=True)).to_be_visible()
        a = next(x for x in app.request("/agents") if x["name"] == "Code reviewer")
        assert a["state"] == "approved" and not a["definition"]["propose_function"]["auto_confirmed"]
        run = app.request(
            "/agents/runs", {"operation_id": operation(), "agent_id": a["id"], "prompt": "Call propose_function now."}
        )
        run = wait(
            lambda: app.request("/agents/runs/" + run["id"]),
            lambda r: r["state"] in {"waiting_for_answer", "succeeded", "failed", "unknown"},
            seconds=90,
        )
        assert run["state"] == "waiting_for_answer" and run["pending"]["source"].find(nonce) >= 0, run
        page.goto(app.origin + "/#agent-run/" + run["id"])
        pending = page.get_by_role("region", name="Pending approval")
        expect(pending.get_by_label("Proposed Python source")).to_contain_text(nonce)
        pending.get_by_role("heading", name="Review proposed code", exact=True).scroll_into_view_if_needed()
        check(page, "code-ask-1440")
        page.screenshot(path=str(OUT / "after-code-ask-1440.png"))
        pending.get_by_role("button", name="Deny", exact=True).focus()
        page.wait_for_timeout(1000)
        assert page.evaluate("document.activeElement.dataset.agentAction==='deny'")
        app.request("/agents/runs/" + run["id"] + "/cancel", {})
        wait(lambda: app.request("/agents/runs/" + run["id"]), lambda r: r["state"] == "cancelled", seconds=15)
        page.close()
        browser.close()
        assert not errors, errors
    (OUT / "browser.json").write_text(
        json.dumps(
            {
                "checks": checks,
                "errors": errors,
                "actual_docker_ui_result": 9,
                "exact_defaults_consent": True,
                "auto_confirmation_only_when_selected": True,
                "ask_full_source_and_profile": True,
                "screenshots": 4,
            },
            indent=2,
        )
    )
    print(
        "B8 browser PASS: actual generated Function run, exact defaults, separate auto consent and full code Ask;1440/375 axe0"
    )


if __name__ == "__main__":
    main()
