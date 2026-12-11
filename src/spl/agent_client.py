"""Owner Agent facade using the existing authenticated Personal client."""

from pathlib import Path
from uuid import uuid4
from .personal.local_python.mcp import PersonalClient


class AgentClient:
    def __init__(self, home):
        home = Path(home)
        if not home.is_absolute():
            raise ValueError("personal_home must be absolute.")
        self.client = PersonalClient(home)

    def publish(self, definition, *, agent_id=None, operation_id=None):
        return self.client.call(
            "/agents", {"operation_id": operation_id or str(uuid4()), "agent_id": agent_id, "definition": definition}
        )

    def approve(self, agent_id, definition_digest, *, operation_id=None):
        return self.client.call(
            "/agents/" + agent_id + "/approve",
            {"operation_id": operation_id or str(uuid4()), "definition_digest": definition_digest},
        )

    def run(self, name, prompt, *, operation_id=None):
        return self.client.call(
            "/agents/runs", {"operation_id": operation_id or str(uuid4()), "agent_id": name, "prompt": prompt}
        )

    def status(self, run_id):
        return self.client.call("/agents/runs/" + run_id)

    def answer(self, run, text, *, operation_id=None):
        entity = run["id"] if isinstance(run, dict) else run
        saved = run if isinstance(run, dict) and run.get("pending_question") else self.status(entity)
        question = saved.get("pending_question")
        if not question:
            raise ValueError("This run has no pending question. Function approval uses decision().")
        result = self.client.call(
            "/agents/runs/" + question["run_id"] + "/answer",
            {
                "operation_id": operation_id or str(uuid4()),
                "expected_revision": question["revision"],
                "pending_id": question["id"],
                "pending_digest": question["digest"],
                "text": text,
            },
        )
        return self.status(entity) if question["run_id"] != entity else result

    def cancel(self, run_id):
        return self.client.call("/agents/runs/" + run_id + "/cancel", {})

    def decision(self, run_id, decision, *, operation_id=None):
        run = self.status(run_id)
        p = run["pending"]
        return self.client.call(
            "/agents/runs/" + run_id + "/decision",
            {
                "operation_id": operation_id or str(uuid4()),
                "expected_revision": run["revision"],
                "pending_id": p["id"],
                "pending_digest": p["digest"],
                "decision": decision,
            },
        )
