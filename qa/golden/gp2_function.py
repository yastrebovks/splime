#!/usr/bin/env python3
from support import Personal, APIError, main, operation

SOURCE = "def add(a: float, b: float = 0.2) -> float:\n    return a + b\n"


def check():
    with Personal() as app:
        app.setup()
        for filename in ["pasted.py", "uploaded.py"]:
            saved = app.solution(SOURCE, filename=filename)
            assert saved["state"] == "draft" and saved["input_schema"]["properties"]["b"]["default"] == 0.2
            try:
                app.run(saved, {"a": 1})
            except APIError as exc:
                assert exc.status == 403
            else:
                raise AssertionError("Unapproved code ran")
            app.approve(saved)
            key = operation()
            first = app.run(saved, {"a": 1}, key=key)
            assert app.run(saved, {"a": 1}, key=key)["id"] == first["id"]
            assert app.finish(first)["result"] == 1.2
            assert app.finish(app.run(saved, {"a": 2, "b": 0.5}))["result"] == 2.5
        ids = {t["id"] for t in app.request("/python/tasks")}
        assert len(ids) == 4
        app.stop()
        app.start()
        assert {t["id"] for t in app.request("/python/tasks")} == ids


if __name__ == "__main__":
    main(2, check)
