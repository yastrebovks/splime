#!/usr/bin/env python3
from support import Personal, main
from agent_support import setup, tool, publish, run, finish, pending


def check():
    with Personal() as app:
        fn = setup(app)
        for budgets, state in [
            ({"steps": 1}, "budget_steps"),
            ({"tokens": 1}, "budget_tokens"),
            ({"tool_calls": 0}, "budget_tool_calls"),
        ]:
            agent = publish(app, [tool(fn)], name=state, budgets=budgets)
            done = finish(app, run(app, agent), state)
            assert all(done["usage"][k] <= done["budgets"][k] for k in ["steps", "tokens", "tool_calls"])
        child = publish(app, [tool(fn)], name="child", budgets={"steps": 4, "tokens": 4096, "tool_calls": 2})
        parent = publish(
            app,
            [],
            name="parent",
            delegates=[{"name": "helper", "agent_ref": child["agent_ref"]}],
            instructions="You MUST delegate this calculation to helper, then report its result.",
            budgets={"steps": 10, "tokens": 16384},
        )
        done = finish(app, run(app, parent, "Ask helper to use add to calculate 17 + 25."))
        assert "42" in done["answer"] and done["children"]
        assert all(done["usage"][k] <= done["budgets"][k] for k in ["steps", "tokens", "tool_calls"])
        slow = app.approve(app.solution("def slow() -> int:\n    import time\n    time.sleep(5)\n    return 1\n"))
        limited = publish(
            app,
            [{**tool(slow), "name": "slow"}],
            name="short",
            budgets={"seconds": 1},
            instructions="Call slow, then answer.",
        )
        finish(app, run(app, limited, "Call slow now."), "budget_time", seconds=15)
        waiting = publish(
            app, [tool(fn, "ask")], name="pending timeout", wait_timeouts={"queue_seconds": 1800, "answer_seconds": 1}
        )
        requested = run(app, waiting)
        before = pending(app, requested)
        expired = finish(app, requested, "answer_timeout", seconds=10)
        assert expired["duration_seconds"] == before["duration_seconds"]
        assert expired["waiting_seconds"]["answer"] >= 1
        assert expired["usage"]["tool_calls"] == 0 and expired["pending"] is None


if __name__ == "__main__":
    main(24, check)
