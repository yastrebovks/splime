#!/usr/bin/env python3
"""Changed Personal screens only; actual loopback API and cached local model."""

import json
import os
import re
import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from support import Personal, APIError
from model_support import prepare
from spl.personal.desktop import handoff, running

OUT = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", "qa/evidence/personal-ux-chat-20261130")).resolve().resolve()
OUT.mkdir(parents=True, exist_ok=True)
AXE = Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js")).read_text()


def check():
    started = time.monotonic()
    checks = []
    with Personal() as app, sync_playwright() as p:
        prepare(app)
        browser = p.chromium.launch(
            executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", headless=True
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900}, locale="de-DE", permissions=["clipboard-read", "clipboard-write"]
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        url = handoff(app.home)
        code = url.split("=")[-1]
        before = running(app.home)["generation"]
        page.goto(url)
        expect(page.get_by_role("dialog", name="Set up splime on this computer")).to_be_visible()
        assert code not in page.url
        assert before == running(app.home)["generation"]
        try:
            app.request(
                "/bootstrap/exchange",
                {
                    "code": code,
                    "installation_id": app.session["installation_id"],
                    "generation": app.session["generation"],
                },
            )
        except APIError as exc:
            assert exc.status == 401 and exc.value["error"]["code"] == "bootstrap_invalid"
        else:
            raise AssertionError("Desktop code could be used twice")
        # The second click uses the same owned process, a fresh one-time handoff.
        page.get_by_role("button", name="Close setup", exact=True).click()
        second = handoff(app.home)
        page.goto(second)
        expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
        assert second.split("=")[-1] not in page.url and before == running(app.home)["generation"]
        navigation = context.new_cdp_session(page).send("Page.getNavigationHistory")
        assert all("#signin=" not in entry["url"] for entry in navigation["entries"])
        assert page.get_by_role("dialog").count() == 0
        # Persisted home sort and accessible Size-column toggle.
        page.goto(app.origin + "/#models")
        expect(page.get_by_label("Sort by size")).to_be_visible()
        expect(page.get_by_text("Compatibility profiles (R1)", exact=True)).to_have_count(0)
        page.get_by_label("Sort by size").select_option("size_desc")
        expect(page.locator('th[aria-sort="descending"]')).to_be_visible()
        page.reload()
        expect(page.get_by_label("Sort by size")).to_have_value("size_desc")
        page.get_by_role("button", name="Size", exact=True).click()
        expect(page.get_by_label("Sort by size")).to_have_value("size_asc")
        page.get_by_label("Hide models that won't run on this computer").check()
        page.reload()
        expect(page.get_by_label("Hide models that won't run on this computer")).to_be_checked()
        page.get_by_label("Hide models that won't run on this computer").uncheck()
        # Real local conversation is created and sent through the visible form.
        page.goto(app.origin + "/#chat")
        expect(page.get_by_role("button", name="Start chat", exact=True)).to_be_enabled()
        page.get_by_role("button", name="Start chat", exact=True).click()
        expect(page.get_by_label("Message", exact=True)).to_be_visible()
        page.get_by_label("Message", exact=True).fill("Say hello in one short sentence.")
        page.get_by_role("button", name="Send", exact=True).click()
        expect(page.locator(".chat-message.assistant .chat-markdown")).not_to_be_empty(timeout=90000)
        expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible(timeout=90000)
        chat_url = page.url
        expect(page.locator(".chat-message.assistant")).to_contain_text("Metal")
        # Editing a message replaces the last turn; no duplicate user turn.
        page.get_by_role("button", name="Edit last message", exact=True).click()
        page.get_by_label("Edit and resend last message").fill("Reply hello again.")
        page.get_by_role("button", name="Resend", exact=True).click()
        expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible(timeout=90000)
        assert page.locator(".chat-message.user").count() == 1
        # Rendering raw HTML and script-like URLs never creates executable DOM.
        safe = page.evaluate(
            "async()=>{const {markdown}=await import('/assets/local/chat.js');const div=document.createElement('div');div.innerHTML=markdown('<img src=x onerror=alert(1)>\\n[bad](javascript:alert(1))\\n```python\\nprint(1)\\n```');return {img:div.querySelectorAll('img,script').length,bad:!!div.querySelector('[href^=javascript]'),code:div.querySelector('code')?.textContent};}"
        )
        assert safe == {"img": 0, "bad": False, "code": "print(1)\n"}, safe
        catalog = app.request("/local-ai/catalog")["profiles"]
        setup_model = next(m for m in catalog if m["state"] != "ready" and m["downloadable"])
        for width, height in [(1440, 900), (375, 812)]:
            page.set_viewport_size({"width": width, "height": height})
            for theme in ["dark", "light"]:
                page.evaluate(
                    '(theme)=>{document.documentElement.dataset.theme=theme;localStorage.setItem("splime.theme",theme)}',
                    theme,
                )
                for screen in ["wizard", "setup-consent", "models", "chat"]:
                    if screen == "wizard":
                        page.goto(app.origin + "/#setup")
                        page.locator('[data-setup="open"]').first.click()
                        expect(page.get_by_role("dialog")).to_be_visible()
                    elif screen == "setup-consent":
                        page.locator('[data-setup="close"]').click()
                        page.goto(app.origin + "/#models")
                        page.locator(
                            '[data-native-model="select"][data-native-model-id="' + setup_model["id"] + '"]'
                        ).click()
                        expect(page.locator('[data-native-model="download"]')).to_be_visible()
                        assert page.locator("#native-model-consent").count() == 0
                    elif screen == "models":
                        page.locator('[data-native-model="select"][data-native-model-id=""]').click()
                        expect(page.get_by_label("Sort by size")).to_be_visible()
                    else:
                        page.goto(chat_url)
                        expect(page.get_by_role("button", name="Regenerate", exact=True)).to_be_visible()
                    page.evaluate("(theme)=>document.documentElement.dataset.theme=theme", theme)
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (screen, width, theme)
                    page.evaluate(AXE)
                    violations = page.evaluate(
                        "async()=> (await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}})).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)}))"
                    )
                    assert not violations, (screen, width, theme, violations)
                    checks.append(
                        {"screen": screen, "width": width, "theme": theme, "axe_critical_serious": 0, "overflow": False}
                    )
                    if os.environ.get("SPL_BROWSER_SCREENSHOTS", "1") != "0" and (
                        (width == 1440 and theme == "dark") or (width == 375 and theme == "light")
                    ):
                        page.screenshot(path=str(OUT / f"{screen}-{width}-{theme}.png"))
        # Hidden Chat owns no observation timer and causes no model polls.
        page.goto(app.origin + "/#home")
        expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
        calls = []
        page.on("request", lambda r: calls.append(r.url))
        page.wait_for_timeout(1600)
        assert not any("/chats" in u or "/local-ai/generations" in u for u in calls), calls
        assert not errors, errors
        context.close()
        browser.close()
    (OUT / "browser.json").write_text(json.dumps({"checks": checks, "seconds": time.monotonic() - started}, indent=2))
    print(
        f"Browser PASS: {len(checks)} cells, axe critical/serious 0, no overflow; single-use fragment handoff and no hidden Chat polling ({time.monotonic() - started:.1f}s)"
    )


if __name__ == "__main__":
    check()
