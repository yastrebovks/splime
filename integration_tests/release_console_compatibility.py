"""Run the fetched, hash-verified production Console against a candidate server."""

from pathlib import Path
import argparse
import json
import os
import socket
import subprocess
import sys
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qa/golden"))
from cluster_support import Services, port, http

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--console-root", type=Path, required=True)
p.add_argument("--node", required=True)
p.add_argument("--output", type=Path, required=True)
a = p.parse_args()
with Services() as cluster:
    cluster.central()
    number = port()
    origin = f"http://127.0.0.1:{number}"
    log = (cluster.root / "console-private.log").open("w")
    proc = subprocess.Popen(
        [a.node, "server.js", "--port", str(number), "--api-target", cluster.server],
        cwd=a.console_root,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    cluster.children.append(proc)
    cluster.logs.append(log)

    def ready():
        from urllib.request import urlopen
        from urllib.error import URLError

        try:
            with urlopen(origin, timeout=1) as r:
                return r.status == 200
        except URLError:
            return False

    cluster.ready(ready, proc)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ["SPL_CHROME"],
            headless=True,
            args=["--no-sandbox"] if sys.platform == "linux" else [],
        )
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(origin)
            page.locator("input[name=bootstrap_token]").fill(cluster.token)
            page.get_by_role("button", name="Use bootstrap session", exact=True).click()
            # Production code compares release identity before enabling writes.
            page.wait_for_function(
                "()=>/does not match|release mismatch|matching assets/i.test(document.body.innerText)", timeout=20000
            )
            text = page.locator("body").inner_text()
            message = "\n".join(
                line
                for line in text.splitlines()
                if any(x in line.lower() for x in ["release", "mismatch", "match", "reload"])
            )
            assert "RELEASE MISMATCH" in message.upper(), message
            observed = page.request.get(origin + "/api/version").json()
            assert observed["declared"]["version"] == "0.6.0"
            assert json.loads((a.console_root / "build.json").read_text())["version"] == "0.4.13"
            a.output.write_text(
                json.dumps(
                    dict(
                        console="0.4.13",
                        server="0.6.0",
                        result="INCOMPATIBLE: explicit lockstep release guard",
                        message=message,
                        action="Deploy server and Console together in the maintenance window",
                        guard_verified=True,
                    ),
                    indent=2,
                )
                + "\n"
            )
        finally:
            browser.close()
print("Production Console/new server: lockstep guard verified; independent upgrade is incompatible")
