#!/usr/bin/env python3
from support import Personal, main

SOURCE = "def total(values: list[float]) -> float:\n    import numpy\n    return float(numpy.sum(values))\n"


def check():
    with Personal() as app:
        app.setup()
        saved = app.solution(SOURCE, dependencies=["numpy"])
        app.approve(saved)
        task = app.finish(app.run(saved, {"values": [1, 2, 3]}), seconds=90)
        assert task["result"] == 6
        assert any(e["phase"] == "installing_dependencies" and "numpy" in e["message"] for e in task["events"])
        app.stop()
        app.env.update(UV_OFFLINE="1", UV_NO_CACHE="1", PIP_NO_INDEX="1", PIP_NO_CACHE_DIR="1")
        app.start()
        other = app.solution(SOURCE, dependencies=["numpy"])
        app.approve(other)
        failed = app.finish(app.run(other, {"values": [1]}), "failed")
        assert failed["error"]["type"] == "DependencyInstallError"
        assert "numpy" in failed["error"]["message"] and "Traceback" not in failed["error"]["message"]


if __name__ == "__main__":
    main(4, check)
