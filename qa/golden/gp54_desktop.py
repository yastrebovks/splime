#!/usr/bin/env python3
"""User launchers, real detached start and one-time browser handoff (no downloads)."""

import os
import sys
import tempfile
import json
import urllib.request
import urllib.error
import time
from pathlib import Path
from support import main


def check():
    from spl.personal.desktop import install, uninstall, handoff, running, quit_personal
    import subprocess
    from playwright.sync_api import sync_playwright, expect

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        home = root / "personal"
        for system in ["Darwin", "Linux"]:
            result = install(home, user_home=root, system=system)
            assert Path(result["launcher"]).exists()
            text = Path(result["entrypoint"]).read_text()
            assert str(home) in text and sys.executable in text
            uninstall(home, user_home=root, system=system)
            assert not Path(result["launcher"]).exists()
        old = os.environ.get("SPL_PERSONAL_HOST_ROOT")
        os.environ["SPL_PERSONAL_HOST_ROOT"] = str(root / "host")
        try:
            installed = install(home, user_home=root)
            # The real generated script must forward the background/autostart flag.
            assert '"$@"' in Path(installed["entrypoint"]).read_text()
            subprocess.run([installed["entrypoint"], "--background"], check=True, timeout=35)
            url = handoff(home)
            owner = running(home)
            code = url.split("=")[-1]
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=os.environ.get(
                        "SPL_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
                    ),
                    headless=True,
                    args=["--no-sandbox"] if sys.platform.startswith("linux") else [],
                )
                page = browser.new_page()
                page.goto(url)
                expect(page.get_by_role("dialog", name="Set up splime on this computer")).to_be_visible()
                assert code not in page.url
                page.get_by_role("button", name="Close setup").click()
                req = urllib.request.Request(
                    owner["origin"] + "/personal/v1/bootstrap/exchange",
                    data=json.dumps(
                        {"code": code, "installation_id": owner["installation_id"], "generation": owner["generation"]}
                    ).encode(),
                    headers={"Origin": owner["origin"], "Content-Type": "application/json"},
                )
                try:
                    urllib.request.urlopen(req, timeout=5)
                except urllib.error.HTTPError as exc:
                    assert exc.code == 401 and json.load(exc)["error"]["code"] == "bootstrap_invalid"
                else:
                    raise AssertionError("Single-use handoff code was accepted twice")
                page.goto(handoff(home))
                expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
                assert running(home)["generation"] == owner["generation"] and page.get_by_role("dialog").count() == 0
                history = page.context.new_cdp_session(page).send("Page.getNavigationHistory")
                assert all("#signin=" not in e["url"] for e in history["entries"])
                browser.close()
            assert code not in (home / "personal.log").read_text()
            quit_personal(home)
            assert running(home) is None
            uninstall(home, user_home=root)
        finally:
            if running(home):
                quit_personal(home)
            if old is None:
                os.environ.pop("SPL_PERSONAL_HOST_ROOT", None)
            else:
                os.environ["SPL_PERSONAL_HOST_ROOT"] = old


if __name__ == "__main__":
    main(54, check)
