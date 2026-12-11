"""Bound decoded model output independently of request JSON and SSE framing."""

from .local_python.service import PythonFailure


class ResponseBudget:
    def __init__(self, limit, generation_id, event_limit):
        self.limit = limit
        self.generation_id = generation_id
        self.event_limit = event_limit
        self.wire_bytes = 0
        self.payload_bytes = 0

    def snapshot(self):
        return {
            "limit_bytes": self.limit,
            "payload_bytes": self.payload_bytes,
            "wire_bytes": self.wire_bytes,
            "counting": "UTF-8 content, reasoning and tool-call fragments; SSE framing/metadata counted separately",
        }

    def exceeded(self, observed, unit, *, event=False):
        limit = self.event_limit if event else self.limit
        resource = "response_event_bytes" if event else "response_bytes"
        detail = {
            "kind": "response_budget",
            "resource": resource,
            "limit": limit,
            "observed": observed,
            "unit": unit,
            "generation_id": self.generation_id,
            **self.snapshot(),
        }
        message = f"Model response budget reached: {observed} {unit} exceeds {limit} bytes ({resource}). Partial output is saved under generation {self.generation_id}. Review response bytes in Resources workload profiles; do not replay completed tools."
        detail["message"] = message
        error = PythonFailure("model_response_budget", 413, message)
        error.limit_reason = detail
        raise error

    def line(self, line):
        self.wire_bytes += len(line)
        # A single event must also fit in bounded parser memory. Accumulated
        # framing is deliberately not charged as generated content.
        if len(line) > self.event_limit:
            self.exceeded(len(line), "single SSE event bytes", event=True)

    def part(self, part):
        for choice in part.get("choices", []):
            delta = choice.get("delta", {})
            pieces = [delta.get("content") or "", delta.get("reasoning_content") or ""]
            for call in delta.get("tool_calls", []):
                function = call.get("function", {})
                pieces.extend([call.get("id") or "", function.get("name") or "", function.get("arguments") or ""])
            self.payload_bytes += sum(len(piece.encode("utf-8")) for piece in pieces)
        if self.payload_bytes > self.limit:
            self.exceeded(self.payload_bytes, "decoded output bytes")
