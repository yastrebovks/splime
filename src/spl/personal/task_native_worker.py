"""Private one-shot bridge: engine stdout is task data, never a service log."""

import json
from pathlib import Path
import subprocess
import sys


def main():
    path = Path(sys.argv[1])
    job = json.loads(path.read_text())
    output = Path(job["output"])
    with output.open("wb") as stream:
        process = subprocess.Popen(
            job["command"],
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            cwd=output.parent,
        )
        code = process.wait()
    if output.stat().st_size > 8 << 20:
        output.unlink()
        code = 1
    Path(job["receipt"]).write_text(json.dumps({"returncode": code}))
    raise SystemExit(code)


if __name__ == "__main__":
    main()
