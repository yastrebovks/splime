#!/usr/bin/env python3
import time
import psutil
from support import Personal, main, wait

SOURCE = """def long_task() -> int:
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(120)'])
    print('child=' + str(child.pid), flush=True)
    print('x' * 200000, flush=True)
    print('y' * 200000, file=sys.stderr, flush=True)
    time.sleep(120)
    return 1
"""


def check():
    with Personal() as app:
        app.setup()
        saved = app.solution(SOURCE)
        app.approve(saved)
        task = app.run(saved, {})
        running = wait(lambda: app.task(task), lambda t: "child=" in t["stdout"])
        child = int(running["stdout"].split("child=", 1)[1].splitlines()[0])
        started = time.monotonic()
        ack = app.request("/python/tasks/" + task["id"] + "/cancel", {})
        assert ack["state"] in {"cancelling", "cancelled"}
        final = app.finish(task, "cancelled", seconds=5)
        assert time.monotonic() - started <= 5 and final["exit_confirmed"]
        assert not psutil.pid_exists(child) or psutil.Process(child).status() == psutil.STATUS_ZOMBIE
        assert len(final["stdout"].encode()) <= 65536 and final["logs_truncated"]
        assert final["stderr"].startswith("y") and len(final["stderr"].encode()) <= 65536
        timed = app.finish(app.run(saved, {}, timeout=1), "timed_out", seconds=8)
        assert timed["exit_confirmed"]


if __name__ == "__main__":
    main(5, check)
