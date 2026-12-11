#!/usr/bin/env python3
"""Fail-fast admission, named waits, CPU artifact isolation and visible warnings."""

from pathlib import Path
import json
import os
import subprocess
import sys
from playwright.sync_api import sync_playwright, expect
from support import Personal, main, operation
from task_models_support import setup, note
from spl.personal.desktop import handoff

ROOT = Path(__file__).resolve().parents[2]


def check():
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "pythonpath=", "-q", "tests/personal/test_memory_admission.py"],
        cwd=ROOT,
        check=True,
    )
    with Personal() as app, sync_playwright() as pw:
        app.request("/experience/setup", {"step": 5, "action": "finish"})
        setup(app, "qwen3.5-4b")
        c = app.request("/chats", {"backend": "local", "model": "qwen3.5-4b"})
        policy = app.request("/resources")["policy"]
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": policy["revision"],
                "limits": {**policy["limits"], "memory_cap_bytes": 1 << 30},
            },
            method="PATCH",
        )
        browser = pw.chromium.launch(
            headless=True, executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        )
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, color_scheme="dark")
        try:
            page.goto(handoff(app.home))
            page.get_by_role("heading", name="Home", exact=True).wait_for()
            page.goto(app.origin + "/#chat/" + c["id"])
            page.get_by_role("button", name="Model settings", exact=True).click()
            page.locator("[data-chat-setting=run_on]").select_option("cpu")
            page.locator("[data-chat-setting=context_tokens]").fill("16384")
            panel = page.locator("#chat-model-settings")
            expect(panel).to_contain_text("exceeds Personal memory limit")
            expect(panel.get_by_role("link", name="Raise limit", exact=True)).to_be_visible()
            expect(panel.locator("[data-chat=settings-save]")).to_be_disabled()
            page.goto(app.origin + "/#library/models?run_on=cpu&context_tokens=16384")
            page.get_by_role("combobox", name="Group cards", exact=True).select_option("none")
            page.get_by_label("Hide models that won't run on this computer").uncheck()
            expect(page.locator('[data-render-key="model-qwen3.5-4b"]')).to_have_count(1)
            count = page.locator(".task-model-card").count()
            assert count > 0
            page.get_by_label("Hide models that won't run on this computer").check()
            expect(page.locator('[data-render-key="model-qwen3.5-4b"]')).to_have_count(0)
            assert page.locator(".task-model-card").count() < count
            assert not page.locator('[data-render-key="model-qwen3.5-4b"]').count()
            axe = Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js"))
            page.evaluate(axe.read_text())
            violations = page.evaluate(
                "async()=> (await axe.run(document)).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)}))"
            )
            assert not violations, violations
            output = Path(os.environ["SPL_GOLDEN_EVIDENCE"]) / "gp79-memory-filter.png"
            if os.environ.get("SPL_BROWSER_SCREENSHOTS", "1") == "1" and not output.exists():
                page.screenshot(path=str(output))
        finally:
            browser.close()
    note(
        79,
        {
            "fail_fast_and_breakdown": "PASS",
            "named_wait_and_release": "PASS",
            "cpu_cuda_reads": 0,
            "catalog_identity_unchanged": "PASS",
            "browser_warning_and_context_cpu_filter": "PASS",
            "cuda_before_after_load_seconds": "Not measured: this Mac has no CUDA. Deterministic test verifies zero CUDA accesses on CPU; Linux hardware timing remains in the owner manual.",
        },
    )


if __name__ == "__main__":
    main(79, check)
