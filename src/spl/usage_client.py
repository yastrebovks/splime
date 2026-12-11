"""Owner-only usage/privacy SDK; independent of private Server or account login."""

from pathlib import Path
from .personal.local_python.mcp import PersonalClient


class PersonalUsageClient:
    def __init__(self, home):
        home = Path(home)
        if not home.is_absolute():
            raise ValueError("personal_home must be absolute.")
        self.client = PersonalClient(home)

    def status(self):
        return self.client.call("/telemetry")

    def preview(self):
        return self.client.call("/telemetry/preview")

    def export(self):
        return self.client.call("/telemetry/export")

    def sharing(self, enabled, *, expected_revision):
        return self.client.call("/telemetry/privacy", {"enabled": enabled, "expected_revision": expected_revision})

    def configure(self, collector_origin):
        return self.client.call("/telemetry/configure", {"collector_origin": collector_origin})

    def send(self):
        return self.client.call("/telemetry/send", {})

    def manage(self, action, **proof):
        return self.client.call("/telemetry/manage", {"action": action, **proof})

    def reset(self, *, expected_revision):
        return self.client.call("/telemetry/reset", {"expected_revision": expected_revision})
