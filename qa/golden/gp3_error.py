#!/usr/bin/env python3
from support import Personal, main


def check():
    with Personal() as app:
        app.setup()
        saved = app.solution("def divide(a: float, b: float) -> float:\n    return a / b\n", filename="divide.py")
        app.approve(saved)
        error = app.finish(app.run(saved, {"a": 3, "b": 0}), "failed")["error"]
        assert error["type"] == "ZeroDivisionError" and "division by zero" in error["message"]
        assert any(f["filename"] == "divide.py" and f["line"] == 2 and "a / b" in f["source"] for f in error["frames"])
        assert "spl/personal/" not in error["traceback"] and "ZeroDivisionError: division by zero" in error["traceback"]


if __name__ == "__main__":
    main(3, check)
