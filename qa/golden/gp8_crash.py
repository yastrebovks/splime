#!/usr/bin/env python3
import time
import psutil
from support import Personal, main, wait

SOURCE = """def long_task() -> int:
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(120)'])
    print('child=' + str(child.pid), flush=True)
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
        app.stop(crash=True)
        app.start()
        final = app.finish(task, "interrupted", seconds=8)
        assert final["exit_confirmed"] and final["recovery"]["reason"] == "personal_process_ended"
        assert not psutil.pid_exists(child) or psutil.Process(child).status() == psutil.STATUS_ZOMBIE


if __name__ == "__main__":
    main(8, check)
