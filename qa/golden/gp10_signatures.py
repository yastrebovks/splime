#!/usr/bin/env python3
from support import Personal, APIError, main

SOURCE = """from typing import Optional, Literal
def _helper(value):
    return value
def signature(z: int, a: int, maybe: Optional[int], other: str | None,
              mapping: dict[str, int], rows: list[dict], choice: Literal["red", "blue"], anything):
    return [z, a, maybe, other, mapping, rows, choice, anything]
"""


def check():
    with Personal() as app:
        app.setup()
        inspection = app.request("/solution-sources/inspect", {"text": SOURCE, "entrypoint": None})
        assert [f["name"] for f in inspection["functions"]] == ["signature"]
        saved = app.solution(SOURCE)
        assert saved["input_order"] == ["z", "a", "mapping", "rows", "choice", "anything", "maybe", "other"]
        app.approve(saved)
        args = dict(z=1, a=2, mapping={"x": 3}, rows=[{"x": [1]}], choice="blue", anything={"nested": [None, True]})
        assert app.finish(app.run(saved, args))["result"] == [
            1,
            2,
            None,
            None,
            {"x": 3},
            [{"x": [1]}],
            "blue",
            {"nested": [None, True]},
        ]
        args.update(maybe=4, other="text")
        assert app.finish(app.run(saved, args))["result"][2:4] == [4, "text"]
        for change in [dict(choice="green"), dict(mapping={"x": "wrong"}), dict(rows=[3]), dict(maybe="wrong")]:
            try:
                app.run(saved, {**args, **change})
            except APIError as exc:
                assert exc.status == 422
            else:
                raise AssertionError("Invalid typed argument was accepted")
        for annotation in ["complex", "dict[int, str]", "list[complex]"]:
            try:
                app.solution(f"def invalid(payload: {annotation}):\n    return payload\n")
            except APIError as exc:
                assert exc.status == 422 and "payload" in str(exc) and annotation in str(exc)
            else:
                raise AssertionError("Unsupported signature was accepted")


if __name__ == "__main__":
    main(10, check)
