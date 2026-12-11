#!/usr/bin/env python3
import json
import psutil
from support import Personal, main
from agent_support import setup, tool, publish, run, finish, pending, decide


def check():
    with Personal() as app:
        fn = setup(app)
        agent = publish(app, [tool(fn, "ask")])
        task = run(app, agent)
        before = pending(app, task)
        assert before["pending"]["arguments"] == {"a": 17, "b": 25}
        assert not [t for t in app.request("/function-tasks")["tasks"] if t.get("agent_run_id") == task["id"]]
        runtime = app.request("/local-ai/runtime")
        identity = runtime["process_identity"]
        app.stop()
        assert app.proc.returncode == 0, "SIGTERM did not complete the owned shutdown"
        ended = json.loads((app.home / "local-ai/runtime.json").read_text())
        assert ended["exit_confirmed"] and ended["state"] == "unloaded", ended
        try:
            process = psutil.Process(identity["pid"])
        except psutil.NoSuchProcess:
            pass
        else:
            assert process.create_time() != identity["started_at"] or process.status() == psutil.STATUS_ZOMBIE
        app.start()
        after = pending(app, task)
        assert after["pending"] == before["pending"] and after["usage"] == before["usage"]
        decide(app, task, "approve")
        assert "42" in finish(app, task)["answer"]
        denied = run(app, agent)
        pending(app, denied)
        decide(app, denied, "deny")
        done = finish(app, denied)
        assert done["usage"]["tool_calls"] == 0
        assert any(e["type"] == "approval_decision" and e["decision"] == "deny" for e in done["trace"])
        assert done["usage"]["steps"] > 1 and done["usage"]["tokens"] <= done["budgets"]["tokens"]


if __name__ == "__main__":
    main(23, check)
