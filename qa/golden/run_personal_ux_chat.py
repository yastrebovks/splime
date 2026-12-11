#!/usr/bin/env python3
"""Owner-approved bounded Personal round; deliberately not L2/L3."""

from pathlib import Path
import datetime
import gzip
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", ROOT / "qa/evidence/personal-ux-iter2-20261130")).resolve()
OUT.mkdir(parents=True, exist_ok=True)
env = dict(
    os.environ,
    PYTHONPATH="",
    PYTHONDONTWRITEBYTECODE="1",
    SPL_GOLDEN_PYTHON=sys.executable,
    SPL_GOLDEN_NETWORK="0",
    SPL_GOLDEN_DOCKER="0",
    SPL_DAEMON_SECRET_BACKEND="file",
    NO_PROXY="127.0.0.1,localhost,::1",
    no_proxy="127.0.0.1,localhost,::1",
    SPL_GOLDEN_EVIDENCE=str(OUT),
    SPL_AXE_MODULE=os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js"),
)
node_path = shutil.which(os.environ.get("SPL_NODE") or "node")
node = Path(node_path) if node_path else None
missing = [name for name in ["mcp", "openai", "playwright"] if importlib.util.find_spec(name) is None]
for name, path in [
    ("axe-core", Path(env["SPL_AXE_MODULE"])),
    ("Chrome", Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")),
]:
    if not path.is_file():
        missing.append(name)
if missing:
    raise SystemExit(
        "Missing QA prerequisites: "
        + ", ".join(missing)
        + ". Install them before starting this bounded gate; no automatic downloads."
    )
env["PATH"] = (
    str(Path(sys.executable).parent) + os.pathsep + (str(node.parent) + os.pathsep if node else "") + env["PATH"]
)
if node is None:
    print("SKIP: standalone Node checks; Node is absent from SPL_NODE and PATH.", flush=True)
budget = int(os.environ.get("SPL_PERSONAL_UX_BUDGET_SECONDS", "4500"))
started = time.monotonic()
result = {
    "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "checks": [],
    "python": sys.executable,
    "budget_seconds": budget,
}


def run(name, command, timeout=900):
    if time.monotonic() - started >= budget:
        raise SystemExit("Verification budget exceeded; remaining checks NOT_RUN.")
    print("START " + name, flush=True)
    clock = time.monotonic()
    log = OUT / (name + ".log")
    timed_out = False
    with log.open("wb") as stream:
        try:
            proc = subprocess.run(
                command,
                cwd=ROOT,
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                timeout=min(timeout, budget - (time.monotonic() - started)),
            )
        except subprocess.TimeoutExpired:
            timed_out = True
    with log.open("rb") as source, gzip.open(str(log) + ".gz", "wb") as target:
        shutil.copyfileobj(source, target)
    log.unlink()
    item = {
        "name": name,
        "status": "INCOMPLETE" if timed_out else "PASS" if proc.returncode == 0 else "FAIL",
        "seconds": time.monotonic() - clock,
        "command": command,
    }
    result["checks"].append(item)
    result["seconds"] = time.monotonic() - started
    (OUT / "final-results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(item["status"] + " " + name + f" ({item['seconds']:.1f}s)", flush=True)
    if timed_out or proc.returncode:
        raise SystemExit(1)


with tempfile.TemporaryDirectory(prefix="splime-personal-ux-wheel-") as directory:
    run("build-candidate", [sys.executable, "-m", "build", "--no-isolation", "--wheel", "--outdir", directory])
    wheel = next(Path(directory).glob("*.whl"))
    env["SPL_PERSONAL_UX_WHEEL"] = str(wheel)
    env["SPL_PERSONAL_UX_ITERATION"] = "2"
    run(
        "install-candidate",
        [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", "--force-reinstall", str(wheel)],
    )
    run("personal", [sys.executable, "-m", "pytest", "-o", "pythonpath=", "tests/personal", "-q"], 2400)
    for number in [50, 51, 52, 53, 54, 55, 56, 57, 2, 7, 13, 19, 21, 34, 45]:
        matches = list((ROOT / "qa/golden").glob(f"gp{number}_*.py"))
        assert len(matches) == 1, (number, matches)
        run("gp" + str(number), [sys.executable, str(matches[0])])
    env["SPL_BROWSER_SCREENSHOTS"] = "0"
    run("browser", [sys.executable, "qa/golden/browser_personal_ux_chat.py"])
    env.pop("SPL_BROWSER_SCREENSHOTS", None)
    run("browser-iter2", [sys.executable, "qa/golden/browser_personal_ux_iter2.py"])
    run("tray", [sys.executable, "qa/golden/measure_personal_tray.py"], 330)
    run("linux-desktop", [sys.executable, "qa/golden/linux_personal_desktop.py"], 1800)
result.update(
    status="PASS",
    seconds=time.monotonic() - started,
    finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
)
(OUT / "final-results.json").write_text(json.dumps(result, indent=2) + "\n")
print(f"Personal final PASS in {result['seconds'] / 60:.2f} minutes", flush=True)
