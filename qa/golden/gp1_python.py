#!/usr/bin/env python3
from pathlib import Path
from support import Personal, main, operation


def check():
    with Personal() as app:
        key = operation()
        first = app.request("/python/environment", {"operation_id": key})
        assert first["state"] == "ready" and tuple(first["version"][:2]) >= (3, 10)
        python = Path(first["python"])
        assert python.is_file() and python.is_relative_to(app.home)
        again = app.request("/python/environment", {"operation_id": key})
        assert again == first
        assert app.setup()["python"] == first["python"]
        assert app.request("/python/environment")["state"] == "ready"


if __name__ == "__main__":
    main(1, check)
