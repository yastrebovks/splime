"""macOS killpg EPERM must still require independent positive process END."""

from types import SimpleNamespace
import psutil
from spl.personal.local_python import supervisor as s


def test_group_became_zombies_before_term_and_end_is_positively_rechecked(monkeypatch):
    class Member:
        pid = 12345

        def children(self, recursive):
            return []

        def terminate(self):
            raise psutil.NoSuchProcess(self.pid)

        def is_running(self):
            return False

    member = Member()
    reads = []

    def members(group):
        reads.append(group)
        return [member] if len(reads) == 1 else []

    monkeypatch.setattr(s, "group_members", members)

    def denied(*args):
        raise PermissionError("controlled macOS zombie group race")

    monkeypatch.setattr(s.os, "killpg", denied)
    child = SimpleNamespace(pid=12345, poll=lambda: 0)
    assert s.end_tree(child) is True
    assert len(reads) >= 3


def test_permission_denied_does_not_claim_end_for_a_live_owned_process(monkeypatch):
    class Member:
        pid = 12345

        def children(self, recursive):
            return []

        def terminate(self):
            raise psutil.AccessDenied(self.pid)

        def kill(self):
            raise psutil.AccessDenied(self.pid)

        def is_running(self):
            return True

        def status(self):
            return psutil.STATUS_RUNNING

    member = Member()
    monkeypatch.setattr(s, "group_members", lambda group: [member])

    def denied(*args):
        raise PermissionError("controlled actual live group denial")

    monkeypatch.setattr(s.os, "killpg", denied)
    child = SimpleNamespace(pid=12345, poll=lambda: None)
    assert s.end_tree(child) is False
