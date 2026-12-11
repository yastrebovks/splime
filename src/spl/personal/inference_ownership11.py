"""Per-generation ownership inside the existing inference supervisor.

Context selects an already resolved durable owner; it grants no admission rights.
The legacy singleton projection is available only with at most one live owner.
"""

from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from typing import Any


@dataclass
class ResidentOwner:
    resident: str | None = None
    child: Any = None
    witness: Any = None
    server_thread: Any = None
    server_error: Any = None
    adapter: Any = None


def addressed(function):
    @wraps(function)
    def call(self, op, *args, **kwargs):
        from .restore15 import archived

        if archived(self.store.home, "runtime", op):
            # A raw stop of an archived owner is a negative ownership result;
            # do not even materialize a local ResidentOwner for that history.
            if function.__name__ == "_stop":
                return False
            from .restore15 import require_new

            require_new(self.store.home, "runtime", op)
        with self._owner_context11(op):
            return function(self, op, *args, **kwargs)

    return call


class OwnedResidents:
    def _init_owners11(self):
        self._owners11 = {}
        self._owner11 = ContextVar("resident_owner11", default=None)
        self._empty_owner11 = ResidentOwner()

    def _owner_id11(self, op, *, connection=None):
        if connection is None:
            with self.store.transaction() as c:
                return self._owner_id11(op, connection=c)
        row = self._get(op, connection=connection)
        if row["body"]["kind"] in {"load", "preparation"}:
            return op
        generation = row["body"].get("generation", row["body"].get("expected_generation"))
        owner = connection.execute(
            "SELECT operation_id FROM runtime11_slots WHERE generation=?", (generation,)
        ).fetchone()
        if owner:
            return owner[0]
        owner = connection.execute(
            "SELECT id FROM runtime07_operations WHERE generation=? AND json_extract(body,'$.kind') IN('load','preparation') ORDER BY rowid DESC LIMIT 1",
            (generation,),
        ).fetchone()
        return owner[0] if owner else None

    @contextmanager
    def _owner_context11(self, op):
        owner = self._owner_id11(op)
        if owner is not None:
            self._owners11.setdefault(owner, ResidentOwner())
        token = self._owner11.set(owner)
        try:
            yield
        finally:
            self._owner11.reset(token)

    def _fields11(self):
        selected = self._owner11.get()
        if selected is not None:
            return self._owners11[selected]
        live = [o for o in self._owners11.values() if o.resident]
        return live[0] if len(live) == 1 else self._empty_owner11

    def owner_view11(self, op, *, connection=None):
        owner = self._owners11.get(self._owner_id11(op, connection=connection), self._empty_owner11)
        return dict(resident=owner.resident, witness=owner.witness, child=owner.child)

    def resident_for11(self, generation):
        with self.store.transaction() as c:
            row = c.execute("SELECT operation_id FROM runtime11_slots WHERE generation=?", (generation,)).fetchone()
            if row:
                return row[0]
            row = c.execute("SELECT operation_id FROM runtime07_slot WHERE generation=?", (generation,)).fetchone()
        return row[0] if row else None

    def ready_for11(self, entry):
        from .validation import digest

        wanted = digest(self._tuple(entry))
        with self.store.transaction() as c:
            row = c.execute(
                "SELECT s.operation_id FROM runtime11_slots s JOIN runtime07_operations o ON o.id=s.operation_id WHERE s.identity_digest=? AND o.state='ready'",
                (wanted,),
            ).fetchone()
            if row is None:
                from .database import decode

                legacy = c.execute(
                    "SELECT o.id,o.result FROM runtime11_slots s JOIN runtime07_operations o ON o.id=s.operation_id WHERE s.identity_digest LIKE 'legacy:%' AND o.state='ready'"
                ).fetchall()
                row = next((r for r in legacy if self._tuple(decode(r["result"])["entry"]) == self._tuple(entry)), None)
        return row[0] if row else None


def field(name):
    def get(self):
        return getattr(self._fields11(), name)

    def put(self, value):
        setattr(self._fields11(), name, value)

    return property(get, put)


for _name in ("resident", "child", "witness", "server_thread", "server_error", "adapter"):
    setattr(OwnedResidents, _name, field(_name))
