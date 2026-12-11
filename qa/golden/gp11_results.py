#!/usr/bin/env python3
from support import Personal, main

SOURCE = """def values():
    from dataclasses import dataclass
    from datetime import date, datetime, time, timezone
    from decimal import Decimal
    from enum import Enum
    import numpy as np
    import pandas as pd
    from pydantic import BaseModel
    from pydantic.v1 import BaseModel as LegacyModel
    @dataclass
    class Row:
        n: int
    class Item(BaseModel):
        n: int
    class LegacyItem(LegacyModel):
        n: int
    class Color(Enum):
        RED = "red"
    return {"set": {1}, "frozen": frozenset([2]), "tuple": (3, 4),
        "date": date(2026, 11, 25), "datetime": datetime(2026, 11, 25, 1, 2, tzinfo=timezone.utc),
        "time": time(1, 2, 3), "decimal": Decimal("0.1234567890123456789"),
        "enum": Color.RED, "dataclass": Row(5), "pydantic": Item(n=6), "pydantic_v1": LegacyItem(n=6),
        "scalar": np.int64(7), "extended_scalar": np.longdouble(0.25), "array": np.array([[8, 9]]),
        "frame": pd.DataFrame([{"a": 10}, {"a": 11}]), "series": pd.Series([12, 13]),
        "nonfinite": [float("nan"), float("inf"), float("-inf"), np.float64("nan")]}
"""


def check():
    with Personal() as app:
        app.setup()
        saved = app.solution(SOURCE, dependencies=["numpy", "pandas==3.1.1", "pydantic"])
        app.approve(saved)
        task = app.finish(app.run(saved, {}), seconds=120)
        assert task["result"] == {
            "set": [1],
            "frozen": [2],
            "tuple": [3, 4],
            "date": "2026-11-25",
            "datetime": "2026-11-25T01:02:00+00:00",
            "time": "01:02:03",
            "decimal": "0.1234567890123456789",
            "enum": "red",
            "dataclass": {"n": 5},
            "pydantic": {"n": 6},
            "pydantic_v1": {"n": 6},
            "scalar": 7,
            "extended_scalar": 0.25,
            "array": [[8, 9]],
            "frame": [{"a": 10}, {"a": 11}],
            "series": [12, 13],
            "nonfinite": [None] * 4,
        }
        assert "NaN/Infinity" in task["stderr"] and "null" in task["stderr"]
        bad = app.solution("def unsupported():\n    return object()\n")
        app.approve(bad)
        error = app.finish(app.run(bad, {}), "failed")["error"]
        assert "Return a JSON-compatible value (got object)" in error["message"]


if __name__ == "__main__":
    main(11, check)
