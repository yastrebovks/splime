#!/usr/bin/env python3
"""Fresh home D3, both reviewed placements, and an existing migration record."""

import json
import os
import sqlite3
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from spl.personal.desktop import handoff

from support import Personal, main, wait
from task_models_support import setup, denied, note


def load_and_reply(app, placement):
    runtime = app.request("/local-ai/runtime/load", {"profile_id": "qwen3.5-4b"})
    chosen = next(r for r in runtime["models"] if r["profile_id"] == "qwen3.5-4b")
    assert chosen["state"] == "loaded" and chosen["placement"] == placement
    request = app.request(
        "/local-ai/chat",
        {
            "profile_id": "qwen3.5-4b",
            "session_id": "gp82",
            "messages": [{"role": "user", "content": "Say hello."}],
            "tools": [],
            "max_tokens": 16,
            "cache": False,
        },
    )
    final = wait(
        lambda: app.request("/local-ai/generations/" + request["id"]), lambda g: g["request_end_confirmed"], seconds=90
    )
    assert final["state"] == "succeeded" and final["text"].strip()
    assert app.request("/local-ai/runtime/unload", {})["exit_confirmed"]


def check():
    with Personal() as app:
        denied(
            lambda: app.request("/local-ai/runtime/load", {"profile_id": "qwen3.5-4b"}), "placement_consent_required"
        )
        denied(
            lambda: app.request(
                "/local-ai/runtimes/llama.cpp/placement",
                {"placement": "host", "risk_tier": "A", "engine_version": "b12722", "confirmations": []},
                method="PUT",
            ),
            "placement_consent_required",
        )
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True, executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 1000}, color_scheme="dark")
                page.goto(handoff(app.home))
                dialog = page.get_by_role("dialog", name="Set up splime on this computer", exact=True)
                expect(dialog).to_be_visible()
                for _ in range(3):
                    dialog.get_by_role("button", name="Skip this step", exact=True).click()
                expect(dialog.get_by_role("heading", name="Where should models run?", exact=True)).to_be_visible()
                expect(dialog.get_by_role("radio", name="In Docker · Recommended", exact=True)).to_be_checked()
                for width, theme in [(1440, "dark"), (375, "light")]:
                    page.set_viewport_size({"width": width, "height": 1000})
                    page.evaluate("(theme)=>document.documentElement.dataset.theme=theme", theme)
                    page.evaluate(
                        Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js")).read_text()
                    )
                    violations = page.evaluate(
                        "async()=> (await axe.run(document)).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)}))"
                    )
                    assert not violations, violations

                dialog.get_by_role("radio", name="On this computer · At your own risk", exact=True).check()
                expect(dialog.get_by_role("button", name="Confirm model placement", exact=True)).to_be_disabled()
                dialog.get_by_label(
                    "I understand this runtime is not isolated and I accept the risk.", exact=True
                ).check()
                dialog.get_by_role("button", name="Confirm model placement", exact=True).click()
                expect(dialog.get_by_text("Model placement saved.", exact=True)).to_be_visible()
                dialog.get_by_role("button", name="Close setup", exact=True).click()
            finally:
                browser.close()
        installed = setup(app, "qwen3.5-4b")
        load_and_reply(app, "host")
        # Preserve a real old migration receipt; a fresh Ready file alone must
        # never manufacture this receipt on the next launch.
        decision = next(
            d for d in app.request("/local-ai/runtimes")["placements"] if d["id"] == installed["placement_id"]
        )
        app.stop()
        with sqlite3.connect(app.home / "personal.sqlite3") as conn:
            conn.execute("DELETE FROM runtime_placements")
        app.start()
        denied(
            lambda: app.request("/local-ai/runtime/load", {"profile_id": "qwen3.5-4b"}), "placement_consent_required"
        )
        app.stop()
        decision.update(source="migration_0_7", scope="engine", confirmations=[], migration_reviewed=False)
        with sqlite3.connect(app.home / "personal.sqlite3") as conn:
            conn.execute(
                "INSERT INTO runtime_placements VALUES(?,?,?,?)",
                (decision["id"], "llama.cpp", "engine", json.dumps(decision)),
            )
        app.start()
        load_and_reply(app, "host")
        assert os.environ.get("SPL_GOLDEN_DOCKER") == "1", (
            "GP82 requires the Docker regression authorized for this round."
        )
        setup(app, "qwen3.5-4b", "docker")
        load_and_reply(app, "docker")
        note(
            82,
            {
                "fresh_no_decision": "placement_consent_required",
                "ready_restart_no_implicit_consent": "PASS",
                "first_run_placement_step": "PASS",
                "reviewed_host": "PASS",
                "reviewed_docker": "PASS",
                "existing_migration_receipt": "PASS",
            },
        )


if __name__ == "__main__":
    main(82, check)
