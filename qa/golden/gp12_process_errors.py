#!/usr/bin/env python3
from support import Personal, main


def check():
    with Personal() as app:
        app.setup()
        for code in [0, 7]:
            saved = app.solution(f"def exit_now():\n    import sys\n    sys.exit({code})\n")
            app.approve(saved)
            task = app.finish(app.run(saved, {}), "failed")
            assert task["exit_confirmed"] and task["error"]["exit_code"] == code
            assert f"exit code {code}" in task["error"]["message"]
        saved = app.solution("def missing():\n    import splime_missing_package_for_golden\n")
        app.approve(saved)
        error = app.finish(app.run(saved, {}), "failed")["error"]
        assert error["type"] == "ModuleNotFoundError"
        assert "Add splime_missing_package_for_golden to Dependencies" in error["message"]


if __name__ == "__main__":
    main(12, check)
