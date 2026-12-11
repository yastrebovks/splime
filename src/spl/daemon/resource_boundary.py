"""One HostAuthority journal for HR policy. No allocator, process launcher or OS fallback.

Production has no qualified host enforcer: operations/GO fail closed. Tests inject an
owned internal adapter, never an API/config/environment switch. Its readbacks remain
explicitly synthetic and cannot authorize production launches.
"""

from __future__ import annotations
import copy
import json
import time
import sqlite3
import os
from contextlib import contextmanager
from functools import wraps
from threading import local
from importlib.resources import files
from jsonschema import Draft202012Validator

API_SCHEMA = json.loads(files("spl.daemon").joinpath("resource-api-v1.json").read_text())


def api_output(kind: str, value: Any) -> Any:
    Draft202012Validator({"$ref": "#/$defs/" + kind, "$defs": API_SCHEMA["$defs"]}).validate(value)
    return value


from typing import Any
from .resource_contract import (
    checked,
    digest,
    validate_policy as contract_policy,
    vector,
    FIELDS,
    VECTORS,
    UNITS,
    CAP_MAP,
)
from spl.personal.validation import new_id

TERMINAL = {"effective", "cancelled", "refused", "failed"}
_EFFECT_CONTEXT = local()


@contextmanager
def effect_fence(host):
    # Reuse the Host mutex and ownership/file validation. The extra file fence
    # spans marker -> effect -> diagnostic commit across separate SQL txns.
    from .host_resources import _mutex, safe_file, _flock

    key = str(host.root)
    with _mutex(host.lock):
        contexts = getattr(_EFFECT_CONTEXT, "roots", None)
        if contexts is None:
            contexts = {}
            _EFFECT_CONTEXT.roots = contexts
        if key in contexts:
            if contexts[key]["effect"]:
                raise BoundaryError("effect_in_progress")
            yield
            return
        fd = safe_file(host.root / "resource-effects.lock")
        try:
            _flock(fd)
            contexts[key] = {"effect": False}
            yield
        finally:
            contexts.pop(key, None)
            os.close(fd)


def serialized(function):
    @wraps(function)
    def command(self, *args, **kwargs):
        with self._effect_fence():
            return function(self, *args, **kwargs)

    return command


class BoundaryError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        self.rejection = None
        super().__init__(code)


class ObservationError(BoundaryError):
    """Failure of trusted current facts, never a user policy validation error."""


def closed(value: Any, keys: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != keys:
        raise BoundaryError("invalid_schema", 400)
    return value


def dto(kind: str, value: Any) -> dict:
    try:
        return checked(kind, value)
    except Exception as exc:
        raise BoundaryError("invalid_schema", 400) from exc


def validate_policy(value: dict, **context: Any) -> dict:
    try:
        return contract_policy(value, **context)
    except ValueError as exc:
        reason = str(exc)
        raise BoundaryError(reason, 403 if reason == "identity_mismatch" else 422) from exc


def migrate(conn: Any) -> None:
    conn.execute(
        "CREATE TABLE resource_state(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL CHECK(json_valid(body)))"
    )
    for name, definition in {
        "resource_operations": "key TEXT PRIMARY KEY, digest TEXT NOT NULL, body TEXT NOT NULL CHECK(json_valid(body))",
        "resource_previews": "key TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body))",
        "resource_steps": "operation TEXT NOT NULL, ordinal INTEGER NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(operation,ordinal)",
        "resource_capabilities": "seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL CHECK(json_valid(body))",
        "resource_observations": "seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL CHECK(json_valid(body))",
        "resource_events": "seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL CHECK(json_valid(body))",
        "resource_policy_revisions": "revision INTEGER PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body))",
    }.items():
        conn.execute(f"CREATE TABLE {name}({definition})")
    for name in ["resource_capabilities", "resource_observations", "resource_events", "resource_policy_revisions"]:
        for action in ["UPDATE", "DELETE"]:
            conn.execute(
                f"CREATE TRIGGER {name}_{action.lower()} BEFORE {action} ON {name} BEGIN SELECT RAISE(ABORT,'immutable HR evidence'); END"
            )


class UnavailableAdapter:
    evidence_kind = "source_documentation"
    software_operations = False

    def initial_policy(self, authority: str, installation: str) -> None:
        return None

    def observe(self, binding: dict, policy: dict | None, now: int) -> dict:
        return {
            "available": False,
            "reason": "host_boundary_unproven",
            "actual": [],
            "binding": binding,
            "generation": binding["epoch"],
            "boot_id": binding["boot_id"],
            "observed_at_ms": now,
            "min_control": None,
            "usage": {},
            "busy": False,
            "physical_end": "unknown",
        }

    def write(self, step: dict) -> None:
        raise BoundaryError("host_boundary_unproven", 422)

    def cleanup(self) -> list:
        return []

    def stop_owned(self) -> None:
        raise BoundaryError("host_boundary_unproven", 422)


class ResourceBoundary:
    def __init__(
        self,
        host: Any,
        installation: str,
        owner: str,
        *,
        adapter: Any = None,
        catalog: Any = None,
        clock: Any = None,
        fault: Any = None,
    ):
        self.host, self.installation, self.owner = host, installation, owner
        self.adapter = adapter if adapter is not None else UnavailableAdapter()
        self.catalog = catalog
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.fault = fault or (lambda stage: None)
        with host.transaction() as c:
            row = c.execute("SELECT body FROM resource_state WHERE id=1").fetchone()
            if row is None:
                policy = self.adapter.initial_policy(host.authority_id, installation)
                if policy is not None:
                    validate_policy(policy, authority=host.authority_id, installation=installation)
                s = dict(
                    authority_id=host.authority_id,
                    installation_id=installation,
                    owner_id=owner,
                    strict_required=True,
                    revision=policy["revision"] if policy else 0,
                    desired=policy,
                    effective=policy,
                    pending=None,
                    guards=["qualification"],
                    actual=[],
                    auth_revision=1,
                    revoked_actors=[],
                    epoch=host.epoch,
                )
                c.execute("INSERT INTO resource_state VALUES(1,?)", (json.dumps(s),))
            else:
                s = json.loads(row["body"])
                if s["epoch"] != host.epoch:
                    s["epoch"] = host.epoch
                    self._add_guard(s, "qualification")
                    if s["pending"]:
                        r = self._op(c, s["pending"])
                        r.update(
                            state="reconciling", reason="authority_restarted", effective_valid_now=False, go_fenced=True
                        )
                        self._save_op(c, r)
                    self._save(c, s)
            self.bound = s["installation_id"] == installation and s["owner_id"] == owner

    @contextmanager
    def _effect_fence(self):
        with effect_fence(self.host):
            yield

    @contextmanager
    def _effect_phase(self):
        context = _EFFECT_CONTEXT.roots[str(self.host.root)]
        context["effect"] = True
        try:
            yield
        finally:
            context["effect"] = False

    @staticmethod
    def _prefix(r: dict, following: dict | None = None) -> dict:
        expected = {(a["scope_id"], a["field"]): a["value"] for a in r["preview"]["current_actual"]}
        for step in r["preview"]["steps"][: r["confirmed"]]:
            expected[step["scope_id"], step["field"]] = step["new_value"]
        if following:
            expected[following["scope_id"], following["field"]] = following["new_value"]
        return expected

    def _owns_attempt(self, c: Any, s: dict, r: dict, ordinal: int, attempt: str, revision: int) -> bool:
        row = c.execute(
            "SELECT body FROM resource_steps WHERE operation=? AND ordinal=?", (r["operation_id"], ordinal)
        ).fetchone()
        value = json.loads(row["body"]) if row else {}
        return bool(
            s["pending"] == r["operation_id"]
            and r["state"] == ("draining" if ordinal == 0 else "applying")
            and r["operation_revision"] == revision
            and value.get("state") == "attempted"
            and value.get("attempt_id") == attempt
        )

    def _fail_attempt(
        self, key: str, ordinal: int, attempt: str, revision: int, exc: Exception, actual: list | None, reason: str
    ) -> None:
        # Keep primary and independent cleanup facts even if a late/foreign state
        # change is detected; terminal receipts are never the diagnostic sink.
        diagnostic = {"primary_error": {"type": type(exc).__name__, "code": reason}, "cleanup_errors": []}
        with self._effect_phase():
            self._cleanup_failure(diagnostic)
        with self.host.transaction() as c:
            state = self._state(c)
            receipt = self._op(c, key)
            if not self._owns_attempt(c, state, receipt, ordinal, attempt, revision):
                c.execute(
                    "INSERT INTO resource_observations(body) VALUES(?)",
                    (
                        json.dumps(
                            dict(
                                kind="late_effect_outcome",
                                operation_id=key,
                                attempt_id=attempt,
                                physical_end="unknown",
                                **diagnostic,
                            )
                        ),
                    ),
                )
                self._add_guard(state, "readback")
                self._save(c, state)
                self._event(c, "late_effect_outcome", "terminal_or_owner_preserved", key)
                return
            if actual is not None:
                actual = self._safe_actual(actual, state["actual"])
                state["actual"] = actual
                receipt["actual"] = actual
            receipt["cleanup_errors"].extend(diagnostic["cleanup_errors"])
            self._record_failure(c, state, receipt, reason, exc)

    @staticmethod
    def _prune_previews(c: Any, now: int) -> None:
        # Accepted operations embed their exact preview+grant, including TTL;
        # replay and recovery never depend on the disposable preview row.
        c.execute(
            "DELETE FROM resource_previews WHERE json_extract(body,'$.expires_at_ms')<=? OR key IN (SELECT json_extract(body,'$.preview.preview_id') FROM resource_operations)",
            (now,),
        )

    def _state(self, c: Any) -> dict:
        s = json.loads(c.execute("SELECT body FROM resource_state WHERE id=1").fetchone()["body"])
        if not self.bound or s["authority_id"] != self.host.authority_id or s["installation_id"] != self.installation:
            raise BoundaryError("identity_mismatch", 403)
        return s

    def _binding(self, s: dict, c: Any) -> dict:
        a = c.execute("SELECT * FROM authority WHERE id=1").fetchone()
        return dict(
            authority_id=self.host.authority_id,
            installation_id=self.installation,
            epoch=self.host.epoch,
            boot_id=json.loads(a["owner"])["boot"],
            role="owner",
            parent_scope=s["desired"]["policy_id"] if s["desired"] else None,
        )

    def _save(self, c: Any, s: dict) -> None:
        c.execute("UPDATE resource_state SET body=? WHERE id=1", (json.dumps(s),))

    @staticmethod
    def _add_guard(s: dict, reason: str) -> None:
        if reason not in s["guards"]:
            s["guards"].append(reason)

    def _event(self, c: Any, kind: str, reason: str, op: str | None = None) -> None:
        body = dict(
            kind=kind,
            reason=reason,
            operation_id=op,
            authority_id=self.host.authority_id,
            installation_id=self.installation,
            epoch=self.host.epoch,
            observed_at_ms=self.clock(),
            consumer=None,
        )
        c.execute("INSERT INTO resource_events(body) VALUES(?)", (json.dumps(body),))

    def _op(self, c: Any, key: str) -> dict:
        row = c.execute("SELECT body FROM resource_operations WHERE key=?", (key,)).fetchone()
        if row is None:
            raise BoundaryError("missing_entity", 404)
        r = json.loads(row["body"])
        if r["installation_id"] != self.installation:
            raise BoundaryError("identity_mismatch", 403)
        return r

    def _save_op(self, c: Any, r: dict) -> None:
        current = c.execute("SELECT body FROM resource_operations WHERE key=?", (r["operation_id"],)).fetchone()
        if current:
            previous = json.loads(current["body"])
            if previous["state"] in TERMINAL and previous != r:
                raise BoundaryError("terminal_immutable")
        c.execute("UPDATE resource_operations SET body=? WHERE key=?", (json.dumps(r), r["operation_id"]))

    def _principal(self, s: dict, actor: dict) -> None:
        closed(actor, {"owner_id", "actor_id", "role"})
        if actor["owner_id"] != s["owner_id"] or actor["role"] != "owner" or actor["actor_id"] in s["revoked_actors"]:
            raise BoundaryError("revoked", 403)

    @serialized
    def revoke(self, actor_id: str) -> None:
        with self.host.transaction() as c:
            s = self._state(c)
            if actor_id not in s["revoked_actors"]:
                s["revoked_actors"].append(actor_id)
            s["auth_revision"] += 1
            self._add_guard(s, "authorization")
            self._save(c, s)
            self._event(c, "auth_revoked", "revoked")

    def _observe(self, c: Any, s: dict, policy: dict | None) -> dict:
        binding = self._binding(s, c)
        try:
            value = self.adapter.observe(binding, policy, self.clock())
            raw = json.dumps(value, allow_nan=False)
        except Exception as exc:
            raise ObservationError("capability_unproven") from exc
        c.execute("INSERT INTO resource_observations(body) VALUES(?)", (raw,))
        if (
            not isinstance(value, dict)
            or value.get("binding") != binding
            or type(value.get("observed_at_ms")) != int
            or not self.clock() - 2000 <= value["observed_at_ms"] <= self.clock()
        ):
            raise ObservationError("capability_stale")
        if not value.get("available") or not self.adapter.software_operations:
            raise ObservationError(str(value.get("reason", "host_boundary_unproven"))[:100], 422)
        try:
            dto("Limits", value.get("min_control"))
        except BoundaryError as exc:
            raise ObservationError("control_minimum_unproven", 422) from exc
        if type(value.get("generation")) != int or value["generation"] < 1 or not isinstance(value.get("boot_id"), str):
            raise ObservationError("capability_unproven")
        return value

    def _actual(self, o: dict, p: dict) -> dict:
        expected = vector(p)
        out = {}
        if not isinstance(o.get("actual"), list):
            raise ObservationError("readback_unproven")
        for a in o["actual"]:
            try:
                dto("ActualField", a)
            except BoundaryError as exc:
                raise ObservationError("readback_unproven") from exc
            key = (a["scope_id"], a["field"])
            if (
                key in out
                or a["status"] != "confirmed"
                or a["boot_id"] != o["boot_id"]
                or a["generation"] != o["generation"]
                or not self.clock() - 2000 <= a["observed_at_ms"] <= self.clock()
            ):
                raise ObservationError("readback_unproven")
            out[key] = a["value"]
        if set(out) != set(expected):
            raise ObservationError("readback_incomplete")
        return out

    def _safe_actual(self, rows: Any, previous: list) -> list:
        # Raw malformed observations remain in the append-only observation log.
        # Public actual can retain proven fields but never emit an invalid DTO.
        valid = {}
        for a in rows if isinstance(rows, list) else []:
            try:
                dto("ActualField", a)
            except BoundaryError:
                continue
            valid[a["scope_id"], a["field"]] = a
        result = []
        for a in previous:
            key = a["scope_id"], a["field"]
            result.append(valid.pop(key, dict(a, status="unknown", value=None, evidence_ref=None)))
        result.extend(valid.values())
        return result

    def _model_policy(self, p: dict) -> None:
        if p["models"]:
            if self.catalog is None:
                raise BoundaryError("membership_unverified", 422)
            entries = self.catalog()
            for m in p["models"]:
                for member in m["membership"]:
                    if (m["model_key"], member["profile_revision"], member["technical_digest"]) not in entries:
                        raise BoundaryError("membership_unverified", 422)

    def _go(self, c: Any, s: dict) -> bool:
        life = c.execute("SELECT * FROM lifecycle WHERE id=1").fetchone()
        uncertain = c.execute(
            "SELECT 1 FROM allocations WHERE uncertainty IS NOT NULL OR state='quarantined' LIMIT 1"
        ).fetchone()
        return bool(s["pending"] or s["guards"] or not life["enabled"] or life["paused"] or uncertain)

    def capability(self) -> dict:
        with self.host.transaction() as c:
            s = self._state(c)
            b = self._binding(s, c)
            o = self.adapter.observe(b, s["effective"], self.clock())
            result = dict(
                schema_version=1,
                available=False,
                strict_host_total_ready=False,
                operations_available=bool(o.get("available") and self.adapter.software_operations),
                evidence_kind=self.adapter.evidence_kind,
                reason=o.get("reason", "host_boundary_unproven"),
                authority_id=self.host.authority_id,
                installation_id=self.installation,
                generation=o["generation"],
                required_resources=list(CAP_MAP),
                dimensions=[
                    dict(resource=k, unit=u, mechanism="none", scope="host_total", verdict="not_tested")
                    for k, (u, _) in CAP_MAP.items()
                ],
            )
            c.execute("INSERT INTO resource_capabilities(body) VALUES(?)", (json.dumps(result),))
            return result

    def status(self) -> dict:
        with self.host.transaction() as c:
            s = self._state(c)
            r = self._op(c, s["pending"]) if s["pending"] else None
            last = c.execute(
                "SELECT body FROM resource_operations WHERE json_extract(body,'$.installation_id')=? ORDER BY rowid DESC LIMIT 1",
                (self.installation,),
            ).fetchone()
            return dict(
                schema_version=1,
                revision=s["revision"],
                desired=s["desired"],
                pending=r,
                last_fully_effective=s["effective"],
                last_operation=json.loads(last["body"]) if last else None,
                actual=s["actual"],
                guards=s["guards"],
                go_fenced=self._go(c, s),
                strict_required=True,
                evidence_kind=self.adapter.evidence_kind,
            )

    def operation(self, key: str) -> dict:
        with self.host.transaction() as c:
            self._state(c)
            return self._op(c, key)

    def events(self, after: int = 0) -> list:
        if type(after) != int or after < 0:
            raise BoundaryError("invalid_schema", 400)
        with self.host.transaction() as c:
            self._state(c)
            out = []
            for row in c.execute("SELECT * FROM resource_events WHERE seq>? ORDER BY seq LIMIT 100", (after,)):
                body = json.loads(row["body"])
                body.setdefault("consumer", None)
                out.append(dict(sequence=row["seq"], **body))
            return out

    @serialized
    def preview(self, body: dict, actor: dict) -> dict:
        closed(body, {"proposed", "expected_revision", "mode"})
        if body["mode"] not in ("safe", "drain", "force"):
            raise BoundaryError("invalid_schema", 400)
        dto("ResourcePolicy", body["proposed"])
        with self.host.transaction() as c:
            s = self._state(c)
            self._principal(s, actor)
            self._prune_previews(c, self.clock())
            if c.execute("SELECT count(*) FROM resource_previews").fetchone()[0] >= 256:
                raise BoundaryError("preview_capacity", 429)
            if (
                type(body["expected_revision"]) != int
                or body["expected_revision"] != s["revision"]
                or body["proposed"]["revision"] != s["revision"] + 1
            ):
                raise BoundaryError("revision_conflict", 412)
            validate_policy(body["proposed"], authority=self.host.authority_id, installation=self.installation)
            self._model_policy(body["proposed"])
            blockers = []
            actual = []
            steps = []
            generation = self.host.epoch
            try:
                o = self._observe(c, s, s["effective"])
                actual = o.get("actual")
                generation = o["generation"]
                if s["effective"] is None:
                    raise BoundaryError("effective_missing")
                old = self._actual(o, s["effective"])
                target = vector(body["proposed"])
                if old != vector(s["effective"]):
                    if not s["pending"]:
                        raise ObservationError("readback_drift")
                    prior = self._op(c, s["pending"])
                    if prior["state"] != "needs_attention":
                        raise BoundaryError("requires_reconciliation")
                    prefix = {(a["scope_id"], a["field"]): a["value"] for a in prior["preview"]["current_actual"]}
                    prefixes = [dict(prefix)]
                    for prior_step in prior["preview"]["steps"]:
                        prefix[prior_step["scope_id"], prior_step["field"]] = prior_step["new_value"]
                        prefixes.append(dict(prefix))
                    if old not in prefixes:
                        raise ObservationError("untrusted_readback_drift")
                if set(old) != set(target):
                    raise BoundaryError("membership_requires_requalification")
                validate_policy(
                    body["proposed"],
                    authority=self.host.authority_id,
                    installation=self.installation,
                    minimum=o["min_control"],
                )
                steps = self._plan(s["effective"], body["proposed"], old, target)
                if (
                    o["busy"]
                    and body["mode"] == "safe"
                    and any(type(t["new_value"]) == int and t["new_value"] < t["old_value"] for t in steps)
                ):
                    blockers.append("requires_drain")
                for key, v in o["usage"].items():
                    scope, field = key.split(":", 1)
                    if field in ("storage_bytes", "inodes") and v > target.get((scope, field), 0):
                        blockers.append("requires_cleanup")
            except BoundaryError as e:
                blockers.append(e.code)
                if isinstance(e, ObservationError):
                    actual = self._safe_actual(actual, s["actual"])
                    self._add_guard(s, "readback" if "readback" in e.code else "qualification")
                    if actual:
                        s["actual"] = actual
                    self._save(c, s)
                    self._event(c, "qualification_lost", e.code)
            p = dict(
                schema_version=1,
                preview_id=new_id(),
                authority_id=self.host.authority_id,
                installation_id=self.installation,
                expected_revision=s["revision"],
                capability_generation=generation,
                actor_id=actor["actor_id"],
                auth_revision=s["auth_revision"],
                expires_at_ms=self.clock() + 60000,
                proposed=body["proposed"],
                current_actual=actual,
                mode=body["mode"],
                force_confirmation_required=body["mode"] == "force",
                affected_tasks=[],
                steps=steps,
                blockers=sorted(set(blockers)),
                replacement_of=s["pending"]
                if s["pending"] and self._op(c, s["pending"])["state"] == "needs_attention"
                else None,
            )
            p["preview_digest"] = digest(p)
            c.execute("INSERT INTO resource_previews VALUES(?,?)", (p["preview_id"], json.dumps(p)))
            self._event(c, "preview", "blocked" if blockers else "ready")
            return p

    @staticmethod
    def _plan(previous: dict, target_policy: dict, old: dict, target: dict) -> list:
        changes = {k for k in old if old[k] != target[k]}
        current = dict(old)
        steps = []

        def safe(v: dict) -> bool:
            for k in VECTORS:
                if (
                    v[previous["control_scope_id"], k] + v[previous["workload_scope_id"], k]
                    > v[previous["policy_id"], k]
                ):
                    return False
                for m in previous["models"]:
                    if v[m["scope_id"], k] > v[previous["workload_scope_id"], k]:
                        return False
            return True

        while changes:
            chosen = None
            for key in sorted(changes):
                test = {**current, key: target[key]}
                if safe(test):
                    chosen = key
                    current = test
                    break
            if chosen is None:
                raise BoundaryError("unsafe_plan_requires_quiesce")
            steps.append(
                dict(
                    ordinal=len(steps) + 1,
                    scope_id=chosen[0],
                    field=chosen[1],
                    old_value=old[chosen],
                    new_value=target[chosen],
                    guard="current_usage_fits",
                    readback_required=True,
                )
            )
            changes.remove(chosen)
        return steps

    @contextmanager
    def _accept_transaction(self, body: dict, expected: str):
        rejection = None
        with self.host.transaction() as c:
            try:
                yield c
            except BoundaryError as exc:
                if exc.rejection is None:
                    raise
                found = c.execute(
                    "SELECT 1 FROM resource_observations WHERE json_extract(body,'$.kind')='definitive_rejection' AND json_extract(body,'$.operation_id')=?",
                    (body["operation_id"],),
                ).fetchone()
                if not found:
                    c.execute(
                        "INSERT INTO resource_observations(body) VALUES(?)",
                        (
                            json.dumps(
                                dict(
                                    kind="definitive_rejection",
                                    operation_id=body["operation_id"],
                                    request_digest=expected,
                                    reason=exc.code,
                                    status=exc.status,
                                )
                            ),
                        ),
                    )
                if exc.code == "preview_expired":
                    c.execute("DELETE FROM resource_previews WHERE key=?", (body["preview_id"],))
                rejection = exc
        if rejection is not None:
            raise rejection

    @serialized
    def apply(self, body: dict, actor: dict, *, force_confirmation: bool = False) -> dict:
        dto("ApplyRequest", body)
        expected = digest({k: v for k, v in body.items() if k != "request_digest"})
        if body["request_digest"] != expected:
            raise BoundaryError("request_digest_mismatch", 400)
        with self._accept_transaction(body, expected) as c:
            s = self._state(c)
            self._principal(s, actor)
            row = c.execute("SELECT * FROM resource_operations WHERE key=?", (body["operation_id"],)).fetchone()
            if row:
                if row["digest"] != expected:
                    raise BoundaryError("idempotency_conflict")
                saved = self._op(c, body["operation_id"])
                if force_confirmation and saved["preview"]["mode"] != "force":
                    raise BoundaryError("grant_binding", 403)
                return saved
            tombstone = c.execute(
                "SELECT body FROM resource_observations WHERE json_extract(body,'$.kind')='definitive_rejection' AND json_extract(body,'$.operation_id')=? LIMIT 1",
                (body["operation_id"],),
            ).fetchone()
            if tombstone:
                negative = json.loads(tombstone["body"])
                if negative["request_digest"] != expected:
                    raise BoundaryError("idempotency_conflict")
                error = BoundaryError(negative["reason"], negative["status"])
                error.rejection = dict(
                    outcome="not_accepted", operation_id=body["operation_id"], request_digest=expected
                )
                raise error
            try:
                row = c.execute("SELECT body FROM resource_previews WHERE key=?", (body["preview_id"],)).fetchone()
                if row is None:
                    raise BoundaryError("preview_missing", 404)
                p = json.loads(row["body"])
                if (
                    p["preview_digest"] != body["preview_digest"]
                    or digest({k: v for k, v in p.items() if k != "preview_digest"}) != p["preview_digest"]
                ):
                    raise BoundaryError("preview_changed")
                if actor["actor_id"] != p["actor_id"] or p["auth_revision"] != s["auth_revision"]:
                    raise BoundaryError("revoked", 403)
                if body["grant_id"] != p["preview_id"]:
                    raise BoundaryError("grant_binding", 403)
                if self.clock() >= p["expires_at_ms"]:
                    raise BoundaryError("preview_expired")
                if body["expected_revision"] != s["revision"] or p["expected_revision"] != s["revision"]:
                    raise BoundaryError("revision_conflict", 412)
                if s["pending"] and not p["blockers"]:
                    if p.get("replacement_of") != s["pending"]:
                        raise BoundaryError("operation_in_progress")
                    prior = self._op(c, s["pending"])
                    if prior["state"] != "needs_attention":
                        raise BoundaryError("operation_in_progress")
                    prior.update(
                        state="failed",
                        reason="superseded_after_explicit_reconciliation",
                        operation_revision=prior["operation_revision"] + 1,
                    )
                    self._save_op(c, prior)
                # Preview is server-owned. Force grant additionally requires explicit confirmed route.
                if p["mode"] == "force" and not force_confirmation:
                    raise BoundaryError("force_confirmation_required", 403)
                if force_confirmation and p["mode"] != "force":
                    raise BoundaryError("grant_binding", 403)
            except BoundaryError as exc:
                # These monotonic/immutable grant failures prove this exact digest
                # cannot be accepted. Busy/auth/lookup/general HTTP errors do not.
                if exc.code in ("preview_expired", "preview_missing", "revision_conflict"):
                    exc.rejection = dict(
                        outcome="not_accepted", operation_id=body["operation_id"], request_digest=expected
                    )
                raise
            r = dict(
                schema_version=1,
                operation_id=body["operation_id"],
                request_digest=expected,
                authority_id=self.host.authority_id,
                installation_id=self.installation,
                policy_revision=s["revision"],
                operation_revision=1,
                state="refused" if p["blockers"] else "draining" if p["mode"] == "drain" else "accepted",
                first_write="not_attempted",
                desired_digest=digest(p["proposed"]),
                pending_digest=None if p["blockers"] else digest(p["proposed"]),
                last_fully_effective_digest=digest(s["effective"]) if s["effective"] else None,
                effective_valid_now=not bool(s["guards"]),
                actual=s["actual"],
                go_fenced=True,
                reason=p["blockers"][0] if p["blockers"] else "accepted",
                cleanup_errors=[],
                primary_error=None,
                preview=p,
                actor=actor,
                grant_expires_at_ms=p["expires_at_ms"],
                auth_revision=s["auth_revision"],
                epoch=self.host.epoch,
                confirmed=0,
                evidence_kind=self.adapter.evidence_kind,
                strict_host_total_ready=False,
            )
            c.execute("INSERT INTO resource_operations VALUES(?,?,?)", (body["operation_id"], expected, json.dumps(r)))
            if not p["blockers"]:
                s.update(revision=s["revision"] + 1, desired=p["proposed"], pending=body["operation_id"])
                r["policy_revision"] = s["revision"]
                c.execute(
                    "INSERT INTO resource_policy_revisions VALUES(?,?)", (s["revision"], json.dumps(p["proposed"]))
                )
                for step in p["steps"]:
                    c.execute(
                        "INSERT INTO resource_steps VALUES(?,?,?)",
                        (
                            body["operation_id"],
                            step["ordinal"],
                            json.dumps(dict(step=step, state="not_attempted", readback=None)),
                        ),
                    )
                self._save_op(c, r)
            self._prune_previews(c, self.clock())
            self._save(c, s)
            self._event(c, "apply", r["reason"], body["operation_id"])
        self.fault("after_accept_commit")
        return self.operation(body["operation_id"])

    @serialized
    def force_apply(self, body: dict, actor: dict, confirmed: bool) -> dict:
        if confirmed is not True:
            raise BoundaryError("force_confirmation_required", 403)
        # Kept per invocation, never on shared service state or client-controlled bypass flag.
        return self._force_apply(body, actor)

    def _force_apply(self, body: dict, actor: dict) -> dict:
        # One transactional accept/replay branch also handles expired/pruned grants.
        return self.apply(body, actor, force_confirmation=True)

    def _record_failure(self, c: Any, s: dict, r: dict, reason: str, exc: Exception | None = None) -> None:
        if r["state"] in TERMINAL or s["pending"] != r["operation_id"]:
            raise BoundaryError("effect_ownership_lost")
        self._add_guard(
            s,
            "qualification"
            if reason in ("stale_generation", "capability_stale", "host_boundary_unproven", "authority_restarted")
            else "authorization"
            if reason == "revoked"
            else "readback",
        )
        r.update(
            state="needs_attention",
            reason=reason,
            effective_valid_now=False,
            go_fenced=True,
            operation_revision=r["operation_revision"] + 1,
        )
        if exc is not None and r["primary_error"] is None:
            r["primary_error"] = {"type": type(exc).__name__, "code": reason}
        self._save(c, s)
        self._save_op(c, r)
        self._event(c, "needs_attention", reason, r["operation_id"])

    @serialized
    def advance(self, key: str, actor: dict) -> dict:
        """One bounded step, invoked by the control API; no effect on GET/status/polling.

        A pending drain can be safely continued explicitly; no second scheduler or
        hidden restart. Accepted grant and current authenticated principal are checked
        at every call and both sides of each write/publication.
        """
        if self._force_stop(key, actor):
            return self.operation(key)
        error = None
        step = None
        attempt = None
        revision = None
        last_actual = None
        with self.host.transaction() as c:
            s = self._state(c)
            self._principal(s, actor)
            r = self._op(c, key)
            if r["state"] in TERMINAL:
                return r
            if r["state"] in ("reconciling", "needs_attention"):
                return r
            try:
                self._check_grant(s, r, actor)
                self._model_policy(r["preview"]["proposed"])
                o = self._observe(c, s, s["effective"])
                self._check_generation(r, o)
                actual = self._actual(o, r["preview"]["proposed"])
                expected = self._prefix(r)
                if actual != expected:
                    raise BoundaryError("readback_drift")
                s["actual"] = o["actual"]
                if o["busy"]:
                    r.update(state="draining", reason="requires_drain", operation_revision=r["operation_revision"] + 1)
                    self._save(c, s)
                    self._save_op(c, r)
                    return r
                if r["confirmed"] == len(r["preview"]["steps"]):
                    if actual != vector(r["preview"]["proposed"]):
                        raise BoundaryError("partial_not_effective")
                    self.fault("before_publication")
                    self._check_grant(s, r, actor)
                    self._model_policy(r["preview"]["proposed"])
                    o = self._observe(c, s, s["effective"])
                    self._check_generation(r, o)
                    if self._actual(o, r["preview"]["proposed"]) != vector(r["preview"]["proposed"]):
                        raise BoundaryError("publication_readback_drift")
                    s["actual"] = o["actual"]
                    s.update(effective=r["preview"]["proposed"], pending=None)
                    s["guards"] = [g for g in s["guards"] if g not in ("qualification", "readback", "authorization")]
                    r.update(
                        state="effective",
                        reason="no_op_confirmed" if not r["preview"]["steps"] else "fully_confirmed",
                        pending_digest=None,
                        effective_valid_now=True,
                        last_fully_effective_digest=digest(s["effective"]),
                        actual=o["actual"],
                        operation_revision=r["operation_revision"] + 1,
                    )
                    r["go_fenced"] = self._go(c, s)
                    self._save(c, s)
                    self._save_op(c, r)
                    self._event(c, "effective", r["reason"], key)
                    return r
                step = r["preview"]["steps"][r["confirmed"]]
                existing = c.execute(
                    "SELECT body FROM resource_steps WHERE operation=? AND ordinal=?", (key, step["ordinal"])
                ).fetchone()
                if existing and json.loads(existing["body"])["state"] == "attempted":
                    return r
                usage = o["usage"].get(step["scope_id"] + ":" + step["field"])
                if usage is None and type(step["new_value"]) == int and step["new_value"] < step["old_value"]:
                    raise BoundaryError("usage_unknown")
                if usage is not None and type(step["new_value"]) == int and usage > step["new_value"]:
                    raise BoundaryError("current_usage_exceeds_target")
                r.update(
                    state="applying",
                    first_write="attempted",
                    effective_valid_now=False,
                    go_fenced=True,
                    operation_revision=r["operation_revision"] + 1,
                )
                r["actual"] = [
                    {**a, "status": "unknown", "value": None, "evidence_ref": None}
                    if (a["scope_id"], a["field"]) == (step["scope_id"], step["field"])
                    else a
                    for a in o["actual"]
                ]
                s["actual"] = r["actual"]
                self._save(c, s)
                self._save_op(c, r)
                attempt = new_id()
                revision = r["operation_revision"]
                c.execute(
                    "UPDATE resource_steps SET body=? WHERE operation=? AND ordinal=?",
                    (
                        json.dumps(dict(step=step, state="attempted", readback=None, attempt_id=attempt)),
                        key,
                        step["ordinal"],
                    ),
                )
            except BoundaryError as exc:
                self._record_failure(c, s, r, exc.code, exc)
                error = exc
        if error:
            return self.operation(key)
        self.fault("after_attempt_commit")  # committed before any potentially effecting call
        try:
            with self._effect_phase(), self.host.transaction() as c:
                s = self._state(c)
                r = self._op(c, key)
                if not self._owns_attempt(c, s, r, step["ordinal"], attempt, revision):
                    self._event(c, "effect_skipped", "ownership_changed", key)
                    return r
                self._principal(s, actor)
                self._check_grant(s, r, actor)
                self._model_policy(r["preview"]["proposed"])
                fresh = self._observe(c, s, s["effective"])
                self._check_generation(r, fresh)
                last_actual = fresh.get("actual")
                if self._actual(fresh, r["preview"]["proposed"]) != self._prefix(r):
                    raise BoundaryError("readback_drift")
                if fresh["busy"]:
                    raise BoundaryError("requires_drain")
                usage = fresh["usage"].get(step["scope_id"] + ":" + step["field"])
                if type(step["new_value"]) == int and step["new_value"] < step["old_value"] and usage is None:
                    raise BoundaryError("usage_unknown")
                if type(step["new_value"]) == int and usage is not None and usage > step["new_value"]:
                    raise BoundaryError("current_usage_exceeds_target")
                self.adapter.write(step)
                self.fault("after_system_write")
                o = self._observe(c, s, s["effective"])
                self._check_generation(r, o)
                last_actual = o.get("actual")
                if self._actual(o, r["preview"]["proposed"]) != self._prefix(r, step):
                    raise BoundaryError("write_readback_mismatch")
                self.fault("after_readback")
                self._check_grant(s, r, actor)
                o = self._observe(c, s, s["effective"])
                self._check_generation(r, o)
                last_actual = o.get("actual")
                if self._actual(o, r["preview"]["proposed"]) != self._prefix(r, step):
                    raise BoundaryError("write_readback_mismatch")
                if not self._owns_attempt(c, s, r, step["ordinal"], attempt, revision):
                    raise BoundaryError("effect_ownership_lost")
                r.update(
                    confirmed=r["confirmed"] + 1,
                    first_write="confirmed",
                    actual=o["actual"],
                    operation_revision=r["operation_revision"] + 1,
                )
                s["actual"] = o["actual"]
                self._save(c, s)
                self._save_op(c, r)
                c.execute(
                    "UPDATE resource_steps SET body=? WHERE operation=? AND ordinal=?",
                    (
                        json.dumps(dict(step=step, state="confirmed", readback=o["actual"], attempt_id=attempt)),
                        key,
                        step["ordinal"],
                    ),
                )
        except Exception as exc:
            self._fail_attempt(
                key,
                step["ordinal"],
                attempt,
                revision,
                exc,
                last_actual,
                exc.code
                if isinstance(exc, BoundaryError)
                else "storage_io"
                if isinstance(exc, sqlite3.Error)
                else "adapter_io",
            )
        self.fault("after_step_commit")
        return self.operation(key)

    @serialized
    def _force_stop(self, key: str, actor: dict) -> bool:
        # The owned stop is itself an effect: journal BEFORE the call, not just
        # before a later limit write. No repeat after unknown/crash/inflight stop.
        stop = False
        attempt = new_id()
        revision = None
        last_actual = None
        with self.host.transaction() as c:
            s = self._state(c)
            self._principal(s, actor)
            r = self._op(c, key)
            if r["preview"]["mode"] != "force" or r["state"] not in ("accepted", "draining", "applying"):
                return False
            try:
                self._check_grant(s, r, actor)
                o = self._observe(c, s, s["effective"])
                self._check_generation(r, o)
                if not o["busy"]:
                    return False
                old = c.execute("SELECT body FROM resource_steps WHERE operation=? AND ordinal=0", (key,)).fetchone()
                if old:
                    return True
                c.execute(
                    "INSERT INTO resource_steps VALUES(?,0,?)",
                    (
                        key,
                        json.dumps(
                            dict(state="attempted", kind="owned_stop", physical_end="unknown", attempt_id=attempt)
                        ),
                    ),
                )
                r.update(
                    first_write="attempted",
                    state="draining",
                    reason="force_stop_pending",
                    effective_valid_now=False,
                    go_fenced=True,
                    operation_revision=r["operation_revision"] + 1,
                )
                revision = r["operation_revision"]
                self._save_op(c, r)
                stop = True
            except BoundaryError as e:
                self._record_failure(c, s, r, e.code, e)
                return True
        if not stop:
            return False
        self.fault("after_stop_intent_commit")
        try:
            with self._effect_phase(), self.host.transaction() as c:
                s = self._state(c)
                r = self._op(c, key)
                if not self._owns_attempt(c, s, r, 0, attempt, revision):
                    self._event(c, "effect_skipped", "ownership_changed", key)
                    return True
                self._check_grant(s, r, actor)
                current = self._observe(c, s, s["effective"])
                self._check_generation(r, current)
                last_actual = current.get("actual")
                if self._actual(current, r["preview"]["proposed"]) != self._prefix(r):
                    raise BoundaryError("readback_drift")
                self.adapter.stop_owned()
                self.fault("after_owned_stop")
                o = self._observe(c, s, s["effective"])
                self._check_generation(r, o)
                last_actual = o.get("actual")
                if self._actual(o, r["preview"]["proposed"]) != self._prefix(r):
                    raise BoundaryError("write_readback_mismatch")
                if o["physical_end"] != "proven_ended" or o["busy"]:
                    raise BoundaryError("owned_end_unknown")
                self._check_grant(s, r, actor)
                if not self._owns_attempt(c, s, r, 0, attempt, revision):
                    raise BoundaryError("effect_ownership_lost")
                c.execute(
                    "UPDATE resource_steps SET body=? WHERE operation=? AND ordinal=0",
                    (
                        json.dumps(
                            dict(state="confirmed", kind="owned_stop", physical_end="proven_ended", attempt_id=attempt)
                        ),
                        key,
                    ),
                )
                r.update(
                    first_write="confirmed", reason="force_stop_proven", operation_revision=r["operation_revision"] + 1
                )
                self._save_op(c, r)
                self._event(c, "owned_stop", "proven_ended", key)
        except Exception as exc:
            self._fail_attempt(
                key,
                0,
                attempt,
                revision,
                exc,
                last_actual,
                exc.code if isinstance(exc, BoundaryError) else "owned_end_unknown",
            )
        return True

    def _cleanup_failure(self, r: dict) -> None:
        try:
            for cleanup in self.adapter.cleanup():
                r["cleanup_errors"].append({k: str(cleanup[k])[:100] for k in ("stage", "type", "code")})
        except Exception as cleanup:
            r["cleanup_errors"].append(
                {"stage": "adapter_cleanup", "type": type(cleanup).__name__, "code": "cleanup_failed"}
            )
        if len(r["cleanup_errors"]) > 8:
            count = len(r["cleanup_errors"]) - 7
            r["cleanup_errors"] = r["cleanup_errors"][:7] + [
                {"stage": "remaining_cleanup_errors", "type": "bounded_summary", "code": str(count)}
            ]

    def _check_grant(self, s: dict, r: dict, actor: dict) -> None:
        self._principal(s, actor)
        if r["actor"] != actor or r["auth_revision"] != s["auth_revision"] or self.clock() >= r["grant_expires_at_ms"]:
            raise BoundaryError("revoked", 403)
        if r["epoch"] != self.host.epoch:
            raise BoundaryError("authority_restarted")

    @staticmethod
    def _check_generation(r: dict, o: dict) -> None:
        p = r["preview"]
        if p["capability_generation"] != o["generation"]:
            raise ObservationError("stale_generation")
        if any(a["boot_id"] != o["boot_id"] for a in p["current_actual"]):
            raise ObservationError("capability_stale")

    @serialized
    def cancel(self, key: str, body: dict, actor: dict) -> dict:
        dto("CancelRequest", body)
        if body["operation_id"] != key:
            raise BoundaryError("identity_mismatch", 403)
        with self.host.transaction() as c:
            s = self._state(c)
            self._principal(s, actor)
            r = self._op(c, key)
            if r["state"] in TERMINAL:
                return r
            if body["expected_operation_revision"] != r["operation_revision"]:
                raise BoundaryError("revision_conflict", 412)
            if r["first_write"] != "not_attempted":
                r.update(
                    state="reconciling",
                    reason="too_late_reconcile",
                    go_fenced=True,
                    effective_valid_now=False,
                    operation_revision=r["operation_revision"] + 1,
                )
            else:
                # R50-C01: remove pending intent ONLY; independent guards remain persisted.
                s["pending"] = None
                try:
                    fresh = self._observe(c, s, s["effective"])
                    self._check_generation(r, fresh)
                    if self._actual(fresh, s["effective"]) != vector(s["effective"]):
                        raise BoundaryError("readback_drift")
                except BoundaryError as exc:
                    self._add_guard(s, "qualification" if exc.code != "readback_drift" else "readback")
                r.update(effective_valid_now=not bool(s["guards"]))
                r.update(
                    state="cancelled",
                    reason="cancelled_before_write",
                    pending_digest=None,
                    operation_revision=r["operation_revision"] + 1,
                )
                r["go_fenced"] = self._go(c, s)
            self._save(c, s)
            self._save_op(c, r)
            self._event(c, "cancel", r["reason"], key)
            return r

    @serialized
    def revalidate(self, actor: dict) -> dict:
        """Fresh trusted facts can clear their own guards, never process/effect holds."""
        with self.host.transaction() as c:
            s = self._state(c)
            self._principal(s, actor)
            try:
                o = self._observe(c, s, s["effective"])
                if s["effective"] is None or self._actual(o, s["effective"]) != vector(s["effective"]):
                    raise BoundaryError("readback_drift")
                s["actual"] = o["actual"]
                s["guards"] = [g for g in s["guards"] if g not in ("qualification", "readback", "authorization")]
                reason = "fresh_readback_confirmed"
            except BoundaryError as e:
                self._add_guard(s, "qualification")
                reason = e.code
            self._save(c, s)
            self._event(c, "revalidation", reason)
        return self.status()

    @serialized
    def reconcile(self, key: str, actor: dict) -> dict:
        with self.host.transaction() as c:
            s = self._state(c)
            self._principal(s, actor)
            r = self._op(c, key)
            if r["state"] in TERMINAL:
                return r
            try:
                o = self._observe(c, s, s["effective"])
                self._actual(o, r["preview"]["proposed"])
                s["actual"] = o["actual"]
                r["actual"] = o["actual"]
            except BoundaryError as e:
                r["reason"] = e.code
            self._add_guard(s, "readback")
            r.update(
                state="needs_attention",
                go_fenced=True,
                effective_valid_now=False,
                operation_revision=r["operation_revision"] + 1,
            )
            self._save(c, s)
            self._save_op(c, r)
            self._event(c, "reconcile", "facts_only_no_replay", key)
            return r


def require_launch(host: Any, kind: str, *, always: bool = False, _control14: Any = None) -> None:
    """No product enforcer is qualified in this version. No adapter from HTTP/env.

    Called before costly managed work. Ordinary independent SDK consumers without
    a managed HR binding retain their existing behavior; strict routes cannot opt out.
    """
    control14 = False
    if _control14 is not None:
        from spl.personal.mcp_resources14 import control_permitted

        if (
            type(_control14) is not tuple
            or len(_control14) != 5
            or kind not in {"request", "start_fence"}
            or not control_permitted(host, *_control14)
        ):
            from spl.personal.errors import ErrorCode

            raise PersonalError(ErrorCode.SCOPE_DENIED)
        control14 = True
    with host.transaction() as c:
        from .resource_modes import current

        profile = current(host, c)
        if profile["selected"] and profile["mode"] == "native_admission_monitoring":
            life = c.execute("SELECT enabled,paused FROM lifecycle WHERE id=1").fetchone()
            reason = (
                "process_uncertain"
                if c.execute(
                    "SELECT 1 FROM allocations WHERE state='quarantined' OR uncertainty IS NOT NULL LIMIT 1"
                ).fetchone()
                else "execution_disabled"
                if not life["enabled"] and not control14
                else "queue_paused"
                if life["paused"] and not control14
                else None
            )
            state_row = c.execute("SELECT body FROM resource_state WHERE id=1").fetchone()
            if state_row and json.loads(state_row[0]).get("pending"):
                reason = reason or "policy_drain_pending"
            if reason:
                raise ResourceLaunchRefusal(host, kind, reason=reason)
            return
        row = c.execute("SELECT body FROM resource_state WHERE id=1").fetchone()
        required = control14 or always or (row is not None and json.loads(row["body"])["strict_required"])
        if required:
            # Even fixture journal 'effective' is not production launch authority.
            if (
                row is not None
                and not c.execute(
                    "SELECT 1 FROM resource_events WHERE json_extract(body,'$.kind')='launch_refused' AND json_extract(body,'$.consumer')=? AND json_extract(body,'$.epoch')=? LIMIT 1",
                    (kind, host.epoch),
                ).fetchone()
            ):
                c.execute(
                    "INSERT INTO resource_events(body) VALUES(?)",
                    (
                        json.dumps(
                            dict(
                                kind="launch_refused",
                                reason="host_boundary_unproven",
                                consumer=kind,
                                epoch=host.epoch,
                                operation_id=None,
                                authority_id=host.authority_id,
                                installation_id=json.loads(row["body"])["installation_id"],
                                observed_at_ms=int(time.time() * 1000),
                            )
                        ),
                    ),
                )
    if required:
        raise ResourceLaunchRefusal(host, kind)


from spl.personal.errors import PersonalError


class ResourceLaunchRefusal(PersonalError):
    def __init__(self, host: Any, kind: str, *, reason: str = "host_boundary_unproven"):
        from spl.personal.errors import ErrorCode

        super().__init__(
            ErrorCode.ENFORCEMENT_UNAVAILABLE if reason == "host_boundary_unproven" else ErrorCode.RESOURCE_WAIT
        )
        self.resource_refusal = dict(
            reason=reason,
            consumer=kind,
            authority_id=host.authority_id,
            epoch=host.epoch,
            strict_host_total_ready=False,
        )
