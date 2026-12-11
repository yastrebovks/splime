"""Digest-bound offline preparation controller on the existing Host journal.

No VM launcher or production enrolment issuer. Constructor DI is internal only;
public preview cannot perform effects. Controlled receipts never qualify a backend.
"""

from __future__ import annotations
import argparse
import copy
import json
import re
import hashlib
import os
import stat
from pathlib import Path
from .validation import digest
from .sandbox_adapter12 import BackendError
from spl.daemon.host_dependencies12 import require as require_dependency

STEPS = ("stage_inputs", "create_vm", "install_engine", "build_image")
SHA = re.compile("[a-f0-9]{64}")


def checked_plan(plan, *, expected_digest, owner, installation, authority, prefix, profile_digest, generation):
    if type(plan) is dict and plan.get("schema_version") in {2, 3}:
        from .preparation_contract73 import checked

        return checked(
            plan,
            expected_digest=expected_digest,
            owner=owner,
            installation=installation,
            authority=authority,
            prefix=prefix,
            profile_digest=profile_digest,
            generation=generation,
        )
    keys = {
        "schema_version",
        "id",
        "owner_id",
        "installation_id",
        "authority_id",
        "prefix",
        "generation",
        "profile_digest",
        "inputs",
        "steps",
        "limits",
        "platform",
    }
    if (
        type(plan) is not dict
        or set(plan) != keys
        or plan["schema_version"] != 1
        or type(plan["schema_version"]) is not int
        or type(plan["id"]) is not str
        or not re.fullmatch("[a-z0-9-]{1,64}", plan["id"])
        or type(expected_digest) is not str
        or not SHA.fullmatch(expected_digest)
        or digest(plan) != expected_digest
    ):
        raise BackendError("preparation_plan_changed")
    if any(
        type(plan[k]) is not str or not 1 <= len(plan[k]) <= 4096
        for k in ("owner_id", "installation_id", "authority_id", "prefix", "generation", "profile_digest")
    ):
        raise BackendError("preparation_plan_schema")
    if any(
        plan[k] != v
        for k, v in dict(
            owner_id=owner,
            installation_id=installation,
            authority_id=authority,
            prefix=str(prefix),
            profile_digest=profile_digest,
            generation=generation,
        ).items()
    ):
        raise BackendError("preparation_plan_foreign")
    if (
        not Path(prefix).is_absolute()
        or Path(prefix).resolve() != Path(prefix)
        or ".." in Path(prefix).parts
        or type(profile_digest) is not str
        or not SHA.fullmatch(profile_digest)
        or plan["steps"] != list(STEPS)
        or plan["platform"] != "lima-2.0.3-vz-ubuntu24.04-arm64-engine27.5.1-api1.47"
        or type(plan["inputs"]) is not dict
        or not 1 <= len(plan["inputs"]) <= 128
    ):
        raise BackendError("preparation_plan_schema")
    for name, item in plan["inputs"].items():
        if (
            not re.fullmatch("[A-Za-z0-9_.-]{1,96}", name)
            or name in {".", ".."}
            or type(item) is not dict
            or set(item) != {"sha256", "bytes"}
            or type(item["sha256"]) is not str
            or not SHA.fullmatch(item["sha256"])
            or type(item["bytes"]) is not int
            or not 1 <= item["bytes"] <= 16 << 20
        ):
            raise BackendError("preparation_input_schema")
    limits = plan["limits"]
    if (
        type(limits) is not dict
        or set(limits) != {"memory_bytes", "cpu_millicores", "processes", "disk_bytes", "control_bytes"}
        or any(type(v) is not int or v <= 0 for v in limits.values())
    ):
        raise BackendError("preparation_limits")
    if limits["control_bytes"] > limits["memory_bytes"]:
        raise BackendError("preparation_limits")
    return copy.deepcopy(plan)


def preview(plan):
    """Finite commands only, no shell, ambient Docker or arbitrary plan argv."""
    if plan.get("schema_version") in {2, 3}:
        from .preparation_bridge73 import preview as trusted_preview

        return trusted_preview(plan)
    p = Path(plan["prefix"])
    home = p / "lima"
    ctl = p / "components/lima/bin/limactl"
    return dict(
        status="PREVIEW_ONLY",
        actual_grant=False,
        ready=False,
        steps=[
            dict(step="stage_inputs", action="verify exact inputs; private copy; chmod dirs0700/files0600; no import"),
            dict(
                step="create_vm",
                argv=[str(ctl), "start", "--tty=false", "--name=splime-qualification12", str(p / "inputs/lima.yaml")],
                env={"LIMA_HOME": str(home)},
            ),
            dict(
                step="install_engine",
                argv=[
                    str(ctl),
                    "shell",
                    "splime-qualification12",
                    "sudo",
                    "/opt/splime-inputs/guest-prepare.sh",
                    "--offline",
                ],
                env={"LIMA_HOME": str(home)},
            ),
            dict(
                step="build_image",
                argv=[
                    str(ctl),
                    "shell",
                    "splime-qualification12",
                    "sudo",
                    "/opt/splime-inputs/build-image.sh",
                    "--offline",
                ],
                env={"LIMA_HOME": str(home)},
            ),
        ],
        mandatory_outputs=[
            "physical_ownership_enrolment",
            "process_tree_and_end_authority",
            "retained_storage_inventory",
            "engine_daemon_id",
            "image_digest",
            "input_volume_digest",
            "effective_security_policy",
            "independent_watchdog_qualification",
        ],
        production="preparation_physical_enrolment_missing",
    )


class PreparationDriver:
    """Internal trusted composition; no backend selected from config/API/flags.

    backend=None is production. Controlled backend supports perform/readback/cleanup
    ONLY in a disposable Host; accepts no user physical-proof JSON.
    """

    def __init__(
        self,
        host,
        runtime,
        plan,
        *,
        expected_digest,
        owner,
        installation,
        prefix,
        rights,
        backend=None,
        cleanup_only=False,
    ):
        self.host = host
        self.runtime = runtime
        self.rights = rights
        self.backend = backend
        self.plan = checked_plan(
            plan,
            expected_digest=expected_digest,
            owner=owner,
            installation=installation,
            authority=host.authority_id,
            prefix=prefix,
            profile_digest=digest(runtime.profile),
            generation=runtime.profile["generation"],
        )
        self.identity = dict(
            plan_digest=expected_digest,
            owner_id=owner,
            installation_id=installation,
            authority_id=host.authority_id,
            generation=runtime.profile["generation"],
            prefix=str(prefix),
        )
        if runtime.owner_id != owner or runtime.installation_id != installation:
            raise BackendError("preparation_plan_foreign")
        self.binding = copy.deepcopy(runtime.infrastructure)
        original = None
        if cleanup_only and self.binding and self.plan["schema_version"] in {2, 3}:
            from .preparation_filesystem80 import journal_identity

            original = journal_identity(self)
        if original is not None:
            self.identity = original
        elif self.plan["schema_version"] in {2, 3}:
            st = Path(prefix).lstat()
            self.identity["prefix_binding"] = dict(dev=st.st_dev, ino=st.st_ino)

    def _boundary(self, cleanup=False):
        if self.backend is None:
            raise BackendError("preparation_physical_enrolment_missing")
        if (
            getattr(self.backend, "evidence_kind", None) != "CONTROLLED_TEST_ONLY"
            or self.runtime.evidence_kind != "CONTROLLED_TEST_ONLY"
        ):
            raise BackendError("preparation_backend_unqualified")
        if not cleanup and not self.rights(self.identity):
            raise BackendError("preparation_rights_denied")
        if self.binding is None or self.runtime.infrastructure != self.binding:
            raise BackendError("preparation_parent_changed")

    def _inputs(self):
        root = Path(self.plan["prefix"])
        folder = root / "inputs"
        for parent in (root, folder):
            try:
                st = parent.lstat()
            except OSError as exc:
                raise BackendError("preparation_input_missing") from exc
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
                raise BackendError("preparation_input_ownership")
        for name, pin in self.plan["inputs"].items():
            try:
                fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f:
                    st = os.fstat(f.fileno())
                    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
                        raise BackendError("preparation_input_ownership")
                    data = f.read(pin["bytes"] + 1)
            except OSError as exc:
                raise BackendError("preparation_input_missing") from exc
            if len(data) != pin["bytes"] or hashlib.sha256(data).hexdigest() != pin["sha256"]:
                raise BackendError("preparation_input_changed")

    def _parents(self, c, pending=False):
        from spl.daemon.host_dependencies12 import require

        require(
            self.host,
            c,
            "qualification12:" + self.plan["installation_id"],
            dict(kind="qualification12", infrastructure12=self.binding),
            allowed_uncertainty=frozenset({"preparation12_inflight", "preparation12_unknown"})
            if pending
            else frozenset(),
            allowed_states=frozenset({"reserved", "active", "quarantined"})
            if pending
            else frozenset({"reserved", "active"}),
        )
        l = self.runtime.profile["limits"]
        expected = dict(
            memory_bytes=l["overhead_bytes"],
            cpu_millicores=l["overhead_cpu_millicores"],
            processes=l["overhead_processes"],
            disk_bytes=l["overhead_disk_bytes"],
        )
        if any(self.plan["limits"][k] != v for k, v in expected.items()):
            raise BackendError("preparation_limits_unreserved")

    def _hold(self, c, value):
        if value is None:
            c.execute(
                "UPDATE allocations SET state='reserved' WHERE key IN (?,?) AND state='quarantined' AND uncertainty IN ('preparation12_inflight','preparation12_unknown')",
                tuple(self.binding["keys"].values()),
            )
        c.execute(
            "UPDATE allocations SET uncertainty=?,reason=? WHERE key IN (?,?) AND state!='released'",
            (value, value or "preparation12_observed", *self.binding["keys"].values()),
        )

    def _rows(self, c):
        key = self.binding["keys"]["process"]
        rows = [
            json.loads(r[0])
            for r in c.execute("SELECT body FROM preparation_events WHERE allocation=? ORDER BY ordinal", (key,))
        ]
        rows = [r for r in rows if r.get("kind") == "sandbox12_preparation"]
        if any(r["identity"] != self.identity for r in rows):
            raise BackendError("preparation_journal_foreign")
        return rows

    def _append(self, c, rows, step, state, receipt=None):
        body = dict(
            kind="sandbox12_preparation",
            identity=self.identity,
            step=step,
            state=state,
            receipt=receipt,
            evidence_kind=self.runtime.evidence_kind,
        )
        key = self.binding["keys"]["process"]
        n = c.execute(
            "SELECT coalesce(max(ordinal),0)+1 FROM preparation_events WHERE allocation=?", (key,)
        ).fetchone()[0]
        c.execute("INSERT INTO preparation_events VALUES(?,?,?)", (key, n, json.dumps(body)))
        rows.append(body)

    def readback(self):
        if self.binding is None:
            return dict(state="unavailable", reason="preparation_parent_missing", ready=False)
        with self.host.transaction() as c:
            rows = self._rows(c)
        states = {r["step"]: r["state"] for r in rows}
        return dict(
            identity=self.identity,
            steps=states,
            events=rows,
            state="prepared_software_only"
            if all(states.get(s) == "observed" for s in self.plan["steps"])
            else "partial"
            if rows
            else "not_started",
            ready=False,
            physical_enrolment=False,
        )

    def _receipt(self, value, step):
        if (
            type(value) is not dict
            or set(value) != {"identity", "step", "status", "evidence_kind", "output_digest"}
            or value["identity"] != self.identity
            or value["step"] != step
            or value["status"] not in {"observed", "unknown"}
            or value["evidence_kind"] != "CONTROLLED_TEST_ONLY"
            or type(value["output_digest"]) is not str
            or not SHA.fullmatch(value["output_digest"])
        ):
            raise BackendError("preparation_receipt_foreign", unknown=True)
        return value

    def advance(self):
        if self.plan["schema_version"] in {2, 3}:
            from .preparation_bridge73 import TrustedPreparationBridge

            if type(self.backend) is not TrustedPreparationBridge:
                raise BackendError("preparation_bridge_missing")
            return self.backend.advance(self)
        self._boundary()
        previous = self.readback()["steps"]
        next_step = next((s for s in STEPS if previous.get(s) != "observed"), None)
        launch_checked = next_step is not None and next_step not in previous
        if launch_checked:
            self.host.require_boundary("start_fence")
        with self.host.transaction() as c:
            rows = self._rows(c)
            states = {r["step"]: r["state"] for r in rows}
            if any(r["step"] == "cleanup" for r in rows):
                raise BackendError("preparation_cleanup_started")
            step = next((s for s in STEPS if states.get(s) != "observed"), None)
            if step is None:
                return dict(state="prepared_software_only", ready=False)
            self._parents(c, pending=step in states)
            if step not in states:
                if not launch_checked:
                    raise BackendError("preparation_readback_changed")
                self._inputs()
                # Existing authority/caps/lifecycle govern every future effect too.
                life = self.host._lifecycle(c)
                if not life["execution_enabled"] or life["queue_paused"]:
                    raise BackendError("preparation_host_paused")
                row = c.execute("SELECT * FROM allocations WHERE key=?", (self.binding["keys"]["process"],)).fetchone()
                decision = {}
                reason = self.host._availability(
                    c,
                    json.loads(row["demand"]),
                    self.host.sample(self.host.root),
                    exclude_key=row["key"],
                    decision=decision,
                )
                if reason:
                    raise BackendError("preparation_admission_" + reason)
            self._boundary()
            operation = dict(identity=self.identity, step=step, command=preview(self.plan)["steps"][STEPS.index(step)])
            if step in states:
                # Read only after uncertain intent. Never replay creation/GO.
                value = self.backend.readback(operation)
            else:
                self._append(c, rows, step, "intent")
                self._hold(c, "preparation12_inflight")
                c.commit()  # durable while SAME gate stays held
                value = self.backend.perform(operation)
                c.execute("BEGIN IMMEDIATE")
            value = self._receipt(value, step)
            self._append(c, rows, step, value["status"], value)
            self._hold(c, "preparation12_unknown" if value["status"] == "unknown" else None)
            return dict(state=value["status"], step=step, ready=False)

    def cleanup(self):
        if self.plan["schema_version"] in {2, 3}:
            from .preparation_bridge73 import TrustedPreparationBridge

            if type(self.backend) is not TrustedPreparationBridge:
                raise BackendError("preparation_bridge_missing")
            return self.backend.cleanup(self)
        self._boundary(cleanup=True)
        with self.host.transaction() as c:
            # Cleanup remains permitted after end/admission denial, but ownership
            # and child exclusion are checked by the existing retirement method.
            rows = self._rows(c)
            previous = [r for r in rows if r["step"] == "cleanup"]
            if previous and previous[-1]["state"] == "retired":
                return previous[-1]["receipt"]
            if not previous or previous[-1]["state"] != "observed":
                self._parents(c, pending=True)
                from spl.daemon.host_dependencies12 import children

                if children(c, self.binding, self.plan["installation_id"]):
                    raise BackendError("infrastructure_children_live", unknown=True)
            operation = dict(identity=self.identity, step="cleanup", binding=self.binding)
            if previous and previous[-1]["state"] == "observed":
                value = previous[-1]["receipt"]
            elif previous:
                value = self.backend.readback(operation)
            else:
                self._append(c, rows, "cleanup", "intent")
                self._hold(c, "preparation12_inflight")
                c.commit()
                value = self.backend.cleanup(operation)
                c.execute("BEGIN IMMEDIATE")
            value = self._receipt(value, "cleanup")
            self._append(c, rows, "cleanup", value["status"], value)
            self._hold(c, "preparation12_unknown" if value["status"] == "unknown" else "preparation12_inflight")
        # Internal controlled evidence only; runtime cannot be promoted or become
        # a physical evidence authority. Each positive lifetime ends separately.
        if value["status"] == "observed":
            self.runtime.infrastructure_end(self.host, process_end=True)
            self.runtime.infrastructure_end(self.host, storage_removed=True)
            with self.host.transaction() as c:
                self._append(c, self._rows(c), "cleanup", "retired", value)
        return value


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["preview"])
    p.add_argument("plan", type=Path)
    p.add_argument("--digest", required=True)
    args = p.parse_args(argv)
    try:
        plan = json.loads(args.plan.read_text())
        v = checked_plan(
            plan,
            expected_digest=args.digest,
            owner=plan["owner_id"],
            installation=plan["installation_id"],
            authority=plan["authority_id"],
            prefix=plan["prefix"],
            profile_digest=plan["profile_digest"],
            generation=plan["generation"],
        )
        print(json.dumps(preview(v), indent=2))
        return 0
    except (BackendError, OSError, ValueError, KeyError, TypeError) as exc:
        print(
            json.dumps(
                dict(
                    status="REFUSED",
                    code=str(getattr(exc, "code", "preparation_plan_unavailable")),
                    actual_effects=0,
                    ready=False,
                )
            )
        )
        return 78


if __name__ == "__main__":
    raise SystemExit(main())
