"""Owner-authorized native calendar starts through existing native controllers.

The scheduler10 process lock fences the producer. Occurrence operation IDs are
persisted before acceptance; replay uses the same native idempotency key.
"""

from copy import deepcopy
from datetime import datetime, UTC
from itertools import islice
from .calendar10 import calendar, instants, describe
from .database import encode, decode
from .validation import new_id, digest, validate
from .local_python.service import PythonFailure
from .function_inputs import arguments_for


class NativeSchedules:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.scheduler = service.scheduler
        self.next_check = 0.0

    def _read(self, c, key):
        row = c.execute("SELECT body FROM experience WHERE id=?", (key,)).fetchone()
        return decode(row[0]) if row else None

    def _write(self, c, key, value):
        c.execute(
            "INSERT INTO experience VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body", (key, encode(value))
        )
        telemetry = getattr(self.service, "telemetry", None)
        if telemetry and key.startswith("native-schedule/"):
            for occurrence in value.get("occurrences", []):
                state = occurrence["state"]
                status = "skipped" if state.startswith("skipped") else "started" if state == "starting" else state
                if status not in {
                    "skipped",
                    "started",
                    "queued",
                    "running",
                    "succeeded",
                    "failed",
                    "cancelled",
                    "expired",
                    "unknown",
                }:
                    status = "unknown"
                telemetry.record(
                    "schedule_occurrence",
                    occurrence["operation_id"],
                    {"status": status, "root_id": occurrence.get("run_id")},
                    conn=c,
                    source="schedule",
                    marker="occurrence:" + occurrence["operation_id"] + ":" + state,
                )

    def snapshot(self, kind, entity, inputs, timeout, budgets=None, media=None, preset_version=None):
        from .chat_settings import capture_configuration

        if kind == "preset":
            plan = self.service.studio.snapshot(entity, inputs, timeout=timeout, scheduled=True, version=preset_version)
            return {
                "kind": kind,
                "entity": entity,
                "name": plan["name"],
                "version": plan["version"],
                "inputs": deepcopy(inputs),
                "plan": plan,
                "timeout": timeout,
                "budgets": plan["config"]["budgets"],
            }
        if kind == "agent":
            a = self.service.agents.get(entity)
            p = self.service.agents._pin(a)
            if not isinstance(inputs, str) or not inputs.strip():
                raise PythonFailure("invalid_arguments", 422, "Enter the exact task for this Agent.")

            def reviewed(node):
                d = node["definition"]
                if d.get("propose_function", {}).get("approval") == "auto":
                    raise PythonFailure(
                        "schedule_code_approval",
                        403,
                        "Scheduled Agents may propose code only with Ask for approval. Select reusable approved Functions for unattended work.",
                    )
                for child in d["delegates"]:
                    reviewed(child["pinned"])

            reviewed(p)
            approved = a["definition"]["budgets"]
            chosen = deepcopy(budgets or approved)
            if set(chosen) != set(approved) or any(
                type(v) is not int or not (0 if k in {"tool_calls", "depth", "fanout"} else 1) <= v <= approved[k]
                for k, v in chosen.items()
            ):
                raise PythonFailure(
                    "schedule_budget",
                    422,
                    "Each occurrence budget must be finite and within the approved Agent version. Increase authority through a new reviewed version.",
                )
            chosen["seconds"] = min(chosen["seconds"], timeout)
            config = {}

            def collect(node):
                profile = node["definition"]["model_profile"]
                config[profile] = capture_configuration(self.service, profile)
                for child in node["definition"]["delegates"]:
                    collect(child["pinned"])

            collect(p)
            return {
                "kind": kind,
                "entity": entity,
                "name": a["name"],
                "version": a["version"],
                "inputs": inputs,
                "pinned": p,
                "configurations": config,
                "budgets": chosen,
                "timeout": timeout,
                "media": deepcopy(media or []),
            }
        if kind != "function":
            raise PythonFailure("invalid_schema", 422, "Choose Function or Agent.")
        f = self.service.local_python.functions.get(entity)
        if f["state"] != "approved" or f.get("code_placement", {}).get("one_call"):
            raise PythonFailure(
                "approval_required",
                403,
                "Select an approved reusable Function version. A one-call approval cannot authorize recurring work.",
            )
        args = arguments_for(f["input_schema"], inputs)
        plan = self.service.local_python.model_calls.plan(f, args) if f.get("model_access") else None
        return {
            "kind": kind,
            "entity": entity,
            "name": f["name"],
            "version": f["version"],
            "inputs": args,
            "source_digest": f["source_digest"],
            "execution_digest": f["execution_digest"],
            "plan": plan,
            "timeout": timeout,
            "budgets": {
                "seconds": timeout,
                **(
                    {"model_calls": f["model_access"]["calls"], "tokens": f["model_access"]["tokens"]}
                    if f.get("model_access")
                    else {}
                ),
            },
        }

    def save(self, b):
        required = {"operation_id", "kind", "entity", "inputs", "timeout", "calendar", "expires_at", "consent"}
        if (
            not isinstance(b, dict)
            or not required <= set(b)
            or set(b) - required - {"budgets", "media", "preset_version"}
            or b["consent"] is not True
        ):
            raise PythonFailure(
                "schedule_consent",
                422,
                "Review the exact version, static inputs, permissions and finite limits before enabling this schedule.",
            )
        if "preset_version" in b and (
            b["kind"] != "preset" or type(b["preset_version"]) is not int or b["preset_version"] < 1
        ):
            raise PythonFailure("invalid_schema", 422, "Choose an exact saved preset configuration version.")
        validate("personal_id", b["operation_id"])
        validate("personal_id", b["entity"])
        if (
            type(b["timeout"]) not in (int, float)
            or not 0
            < b["timeout"]
            <= __import__("spl.personal.workload_limits", fromlist=["current"]).current(self.service)["seconds"]
        ):
            raise PythonFailure(
                "invalid_timeout",
                422,
                "Choose a finite timeout within the approved version and selected workload profile.",
            )
        cal = calendar(b["calendar"])
        now = self.scheduler.clock()
        try:
            expiry = datetime.fromisoformat(b["expires_at"].replace("Z", "+00:00"))
            if expiry.utcoffset() is None:
                raise ValueError("timezone required")
        except (ValueError, TypeError, AttributeError):
            raise PythonFailure(
                "schedule_expiry", 422, "Choose a valid permission expiry with a timezone, within 30 days."
            ) from None
        if not now < expiry or (expiry - now).total_seconds() > 30 * 86400:
            raise PythonFailure("schedule_expiry", 422, "Choose permission expiry within 30 days.")
        with self.scheduler.lock, self.service.lock:
            with self.store.transaction() as c:
                self.scheduler.fence(c)
                old = self._read(c, "native-schedule-command/" + b["operation_id"])
                if old:
                    if old["digest"] != digest(b):
                        raise PythonFailure("idempotency_conflict", 409, "This save key belongs to different inputs.")
                    return old["result"]
            snapshot = self.snapshot(
                b["kind"],
                b["entity"],
                b["inputs"],
                b["timeout"],
                b.get("budgets"),
                b.get("media"),
                b.get("preset_version"),
            )
            sid = new_id()
            schedule = {
                "id": sid,
                "revision": 1,
                "snapshot": snapshot,
                "snapshot_digest": digest(snapshot),
                "calendar": cal,
                "expires_at": b["expires_at"],
                "paused": False,
                "revoked": False,
                "created_at": now.timestamp(),
                "last_slot": now.isoformat().replace("+00:00", "Z"),
                "occurrences": [],
            }
            with self.store.transaction() as c:
                schedule["media_snapshot"] = self.service.media.bind(
                    {"inputs": snapshot["inputs"], "media": snapshot.get("media", [])},
                    ("owner", self.store.owner_id),
                    ("schedule", sid),
                    conn=c,
                )
                self._write(c, "native-schedule/" + sid, schedule)
                self._write(
                    c, "native-schedule-command/" + b["operation_id"], {"digest": digest(b), "result": schedule}
                )
            self.next_check = 0.0
            self.scheduler.wake()
            return schedule

    def list(self):
        with self.store.transaction() as c:
            values = [
                decode(row[0])
                for row in c.execute(
                    "SELECT body FROM experience WHERE id LIKE 'native-schedule/%' ORDER BY rowid DESC"
                )
            ]
        now = self.scheduler.clock()
        result = []
        for s in values:
            active = (
                not s["paused"]
                and not s["revoked"]
                and datetime.fromisoformat(s["expires_at"].replace("Z", "+00:00")) > now
            )
            s["status"] = "revoked" if s["revoked"] else "paused" if s["paused"] else "enabled" if active else "expired"
            s["preview"] = (
                [
                    describe(slot, s["calendar"]["timezone"])
                    for slot in islice(instants(s["calendar"], after=now.isoformat().replace("+00:00", "Z")), 3)
                ]
                if active
                else []
            )
            result.append(s)
        return result

    def change(self, sid, b):
        if (
            not isinstance(b, dict)
            or set(b) != {"revision", "action"}
            or b["action"] not in {"pause", "resume", "revoke", "cancel"}
        ):
            raise PythonFailure("invalid_schema", 422, "Choose pause, resume, revoke or cancel.")
        validate("personal_id", sid)
        with self.scheduler.lock, self.service.lock:
            with self.store.transaction() as c:
                s = self._read(c, "native-schedule/" + sid)
                if not s:
                    raise PythonFailure("missing_entity", 404, "Schedule not found.")
                if s["revision"] != b["revision"]:
                    raise PythonFailure("revision_conflict", 409, "Refresh this schedule before changing it.")
                if b["action"] == "resume" and s["revoked"]:
                    raise PythonFailure("revoked", 403, "A revoked schedule needs a new explicit authorization.")
                s["revision"] += 1
                s["paused"] = b["action"] != "resume"
                if b["action"] == "resume":
                    s["last_slot"] = self.scheduler.clock().isoformat().replace("+00:00", "Z")
                if b["action"] == "revoke":
                    s["revoked"] = True
                self._write(c, "native-schedule/" + sid, s)
            if b["action"] == "cancel":
                for o in s["occurrences"]:
                    if o.get("run_id") and not o.get("end_confirmed"):
                        if s["snapshot"]["kind"] == "preset":
                            self.service.studio.cancel(o["run_id"])
                        elif s["snapshot"]["kind"] == "agent":
                            self.service.agents.cancel(o["run_id"])
                        else:
                            self.service.local_python.cancel(o["run_id"])
            self.next_check = 0.0
            self.scheduler.wake()
            return s

    def tick(self):
        if getattr(self.service, "_closing", False):
            return
        now = self.scheduler.clock()
        if now.timestamp() < self.next_check:
            return
        nowiso = now.isoformat().replace("+00:00", "Z")
        next_check = float("inf")
        # Called under the scheduler's process fence and lock. No native model
        # or Agent status polls are made when there are no active occurrences.
        for listed in self.list():
            sid = listed["id"]
            key = "native-schedule/" + sid
            with self.store.transaction() as c:
                s = self._read(c, key)
            before = deepcopy(s)
            snap = s["snapshot"]
            busy = False
            for o in s["occurrences"]:
                if o.get("end_confirmed"):
                    continue
                if o.get("run_id"):
                    r = (
                        self.service.studio.run(o["run_id"])
                        if snap["kind"] == "preset"
                        else self.service.agents.status(o["run_id"])
                        if snap["kind"] == "agent"
                        else self.service.local_python.task(o["run_id"])
                    )
                    o.update(
                        state=r["state"],
                        end_confirmed=bool(
                            r.get("end_confirmed") if snap["kind"] in {"agent", "preset"} else r.get("exit_confirmed")
                        ),
                    )
                    busy = busy or not o["end_confirmed"]
                else:
                    busy = True
            if listed["status"] == "enabled":
                slot = next(instants(s["calendar"], after=s["last_slot"]), None)
                if slot and slot <= nowiso:
                    s["last_slot"] = slot
                    state = (
                        "skipped_overlap"
                        if busy
                        else "skipped_late"
                        if (now - datetime.fromisoformat(slot.replace("Z", "+00:00"))).total_seconds()
                        > s["calendar"]["lateness_seconds"]
                        else "starting"
                    )
                    s["occurrences"].append(
                        {
                            "slot": slot,
                            "operation_id": new_id(),
                            "state": state,
                            "run_id": None,
                            "end_confirmed": state != "starting",
                            "authorization_revision": s["revision"],
                        }
                    )
            if s != before:
                with self.store.transaction() as c:
                    self._write(c, key, s)
            persisted = deepcopy(s)
            for o in s["occurrences"]:
                if o["state"] != "starting":
                    continue
                if listed["status"] != "enabled":
                    o.update(state="suppressed", end_confirmed=True)
                    continue
                try:
                    if snap["kind"] == "preset":
                        self.service.studio.verify_snapshot(snap["plan"])
                    else:
                        current = self.snapshot(
                            snap["kind"],
                            snap["entity"],
                            snap["inputs"],
                            snap["timeout"],
                            snap["budgets"] if snap["kind"] == "agent" else None,
                            snap.get("media"),
                        )
                        if digest(current) != s["snapshot_digest"]:
                            raise PythonFailure(
                                "schedule_pin_changed",
                                409,
                                "The pinned model, placement, configuration or Function changed. Create and review a new schedule; no replacement was used.",
                            )
                    if snap["kind"] == "preset":
                        plan = deepcopy(snap["plan"])
                        plan["inputs"] = s["media_snapshot"]["inputs"]
                        r = self.service.studio.start(
                            {"operation_id": o["operation_id"], "preset_id": snap["entity"]},
                            snapshot=plan,
                            source="Schedule " + sid,
                            input_scope=("schedule", sid),
                        )
                    elif snap["kind"] == "agent":

                        def accepted(run, c):
                            run["budgets"] = deepcopy(snap["budgets"])
                            run["model_configuration"] = deepcopy(snap["configurations"][run["model_profile"]])
                            run["scheduled_configurations"] = deepcopy(snap["configurations"])
                            self.service.agents._save(run, c)

                        r = self.service.agents.start(
                            {
                                "operation_id": o["operation_id"],
                                "agent_id": snap["entity"],
                                "prompt": snap["inputs"],
                                "media": snap.get("media", []),
                            },
                            on_accepted=accepted,
                            caller={
                                "kind": "schedule",
                                "schedule_id": sid,
                                "occurrence": o["slot"],
                                "authorization_revision": s["revision"],
                            },
                        )
                    else:
                        r = self.service.local_python.run(
                            {
                                "operation_id": o["operation_id"],
                                "solution_id": snap["entity"],
                                "arguments": snap["inputs"],
                                "timeout_seconds": snap["timeout"],
                                **({"model_plan_digest": snap["plan"]["digest"]} if snap.get("plan") else {}),
                            },
                            source="Schedule " + sid,
                        )
                    o.update(run_id=r["id"], state=r["state"], end_confirmed=False)
                except PythonFailure as exc:
                    if exc.code == "resource_wait":
                        continue
                    o.update(state="refused", error=exc.public_message, end_confirmed=True)
            if s != persisted:
                with self.store.transaction() as c:
                    self._write(c, key, s)
            if any(not o.get("end_confirmed") for o in s["occurrences"]):
                next_check = 0.0
            elif listed["status"] == "enabled":
                slot = next(instants(s["calendar"], after=s["last_slot"]), None)
                if slot:
                    next_check = min(
                        next_check,
                        datetime.fromisoformat(slot.replace("Z", "+00:00")).timestamp(),
                        datetime.fromisoformat(s["expires_at"].replace("Z", "+00:00")).timestamp(),
                    )
        self.next_check = next_check
