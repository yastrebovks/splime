"""Internal production composition on the already-owned LocalService authority.

No backend-ready switch, replacement authority, environment-selected driver or raw
argv endpoint. Caller supplies an existing canonical Task/grant and exact digest.
"""

import copy
import json
import time
from pathlib import Path
from .preparation_bridge73 import (
    TaskPreparationRights,
    PreparationRuntime,
    NativeCommands,
    TrustedPreparationBridge,
    checked_file,
)
from .sandbox_preparation12 import PreparationDriver
from .validation import digest, canonical
from .sandbox_adapter12 import BackendError


class PreparationSession:
    def __init__(self, service, task_id, grant_id, plan, expected_digest, *, operation="readback"):
        self.commands = None
        self.driver = None
        self.admission_retired = None
        rights = TaskPreparationRights(service.store, task_id, grant_id, expected_digest)
        runtime = PreparationRuntime(plan)
        # Validate digest/schema and rights before opening guards/reserving/staging.
        from .preparation_contract73 import checked

        checked(
            plan,
            expected_digest=expected_digest,
            owner=runtime.owner_id,
            installation=runtime.installation_id,
            authority=service.host.authority_id,
            prefix=rights.prefix,
            profile_digest=digest(runtime.profile),
            generation=runtime.profile["generation"],
        )
        rights.check(plan, cleanup=operation in {"readback", "observe", "cleanup"})
        if operation not in {"readback", "advance", "observe", "cleanup"}:
            raise BackendError("preparation_operation")
        key = "sandbox12infra:" + plan["generation"] + ":process"
        with service.host.transaction() as c:
            rows = {
                kind: c.execute(
                    "SELECT * FROM allocations WHERE key=?", ("sandbox12infra:" + plan["generation"] + ":" + kind,)
                ).fetchone()
                for kind in ("process", "storage")
            }
        if (
            any(rows.values())
            and (
                not all(rows.values())
                or any(r["state"] not in {"reserved", "active", "quarantined", "released"} for r in rows.values() if r)
            )
            and operation == "cleanup"
        ):
            from .preparation_bridge73 import retire_unstarted

            self.admission_retired = retire_unstarted(service.host, plan)
            return
        if all(rows.values()):
            runtime.infrastructure = dict(
                authority_id=service.host.authority_id,
                scope="qualification12infra:" + plan["installation_id"],
                keys={k: r["key"] for k, r in rows.items()},
                generation=plan["generation"],
                profile_digest=digest(runtime.profile),
                evidence_kind=runtime.evidence_kind,
                allocations={k: r["digest"] for k, r in rows.items()},
            )
        elif any(rows.values()):
            raise BackendError("preparation_partial_admission_requires_recovery")
        elif operation == "advance":
            # No current authority/native admission side effects before input check.
            # This bounded identity-only pre-admission pass owns no payload or
            # canonical action. Each effect repeats its hashes inside its reserve.
            deadline = time.monotonic() + plan["command_cap_ms"] / 1000
            for group in ("inputs", "artifacts"):
                for name, pin in plan[group].items():
                    checked_file(rights.prefix, group + "/" + name, pin, deadline=deadline)
            checked_file(
                rights.prefix, "plan.json", dict(bytes=len(canonical(plan)), sha256=expected_digest), deadline=deadline
            )
            from .preparation_deadline75 import check

            check(deadline, "identity_before_admission")
            service.host.require_boundary("preparation73.admit")
            runtime.bind(service.host)
        else:
            return
        if operation == "readback":
            bridge = TrustedPreparationBridge(rights, commands=None)
        else:
            self.commands = NativeCommands(service.host)
            bridge = TrustedPreparationBridge(rights, commands=self.commands)
        try:
            self.driver = PreparationDriver(
                service.host,
                runtime,
                plan,
                expected_digest=expected_digest,
                owner=plan["owner_id"],
                installation=plan["installation_id"],
                prefix=rights.prefix,
                rights=None,
                backend=bridge,
                cleanup_only=operation in {"cleanup", "readback"},
            )
        except BaseException as primary:
            try:
                self.close()
            except BaseException as cleanup:
                primary.cleanup_errors = (
                    tuple(getattr(primary, "cleanup_errors", ()))
                    + (str(getattr(cleanup, "code", type(cleanup).__name__)),)
                    + tuple(getattr(cleanup, "cleanup_errors", ()))
                )
            raise
        if self.driver and operation in {"advance", "observe", "cleanup"}:
            from .preparation_accounting74 import recover

            try:
                recover(self.driver)
            except BaseException as primary:
                try:
                    self.close()
                except BaseException as cleanup:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                        str(getattr(cleanup, "code", type(cleanup).__name__)),
                    )
                raise

    def readback(self):
        return (
            self.driver.readback() if self.driver else dict(state="not_started", ready=False, physical_enrolment=False)
        )

    def advance(self):
        if not self.commands:
            raise BackendError("preparation_readback_only")
        return self.driver.advance()

    def observe(self, step):
        if not self.commands:
            raise BackendError("preparation_readback_only")
        return self.driver.backend.observe(self.driver, step)

    def recover_forward(self):
        if not self.commands:
            raise BackendError("preparation_readback_only")
        return self.driver.backend.recover_forward(self.driver)

    def checkpoint_recovery(self, stop_binding):
        if not self.commands:
            raise BackendError("preparation_readback_only")
        return self.driver.backend.checkpoint_recovery(self.driver, stop_binding)

    def recover_session(self, checkpoint_id):
        if not self.commands:
            raise BackendError("preparation_readback_only")
        return self.driver.backend.recover_session(self.driver, checkpoint_id)

    def cleanup(self):
        if self.admission_retired:
            return self.admission_retired
        if not self.commands:
            raise BackendError("preparation_readback_only")
        return self.driver.cleanup()

    def authorize_cleanup80(self, run_ref, *, max_extra, kind):
        if not self.commands:
            raise BackendError("preparation_readback_only")
        from .preparation_allowance80 import authorize

        return authorize(self.driver, run_ref, max_extra=max_extra, kind=kind)

    def checkpoint_current80(self, evidence, *, operation_id):
        from .preparation_recovery80 import checkpoint

        if not self.commands:
            raise BackendError("preparation_readback_only")
        return self.commands.recovery(
            self.driver,
            "checkpoint_current_session80",
            lambda c, resolve: checkpoint(self.driver, c, evidence, resolve_only=resolve),
            binding=evidence,
            operation_id=operation_id,
        )

    def recover_current80(self, checkpoint_id, *, operation_id):
        from .preparation_recovery80 import verify_change, recover

        if not self.commands:
            raise BackendError("preparation_readback_only")
        verify_change(self.driver, checkpoint_id)
        return self.commands.recovery(
            self.driver,
            "recover_current_session80",
            lambda c, resolve: recover(self.driver, c, checkpoint_id, resolve_only=resolve),
            binding=checkpoint_id,
            operation_id=operation_id,
        )

    def cleanup80(self, *, operation_id):
        if not self.commands:
            raise BackendError("preparation_readback_only")
        from .preparation_storage80 import cleanup
        from .preparation_accounting74 import reconcile

        d = self.driver
        with d.host.transaction() as c:
            rows = {r["step"]: r for r in d._rows(c)}
            done = rows.get("cleanup", {}).get("state") == "retired"
            if done:
                result = cleanup(d, c, resolve_only=True)
        if not done:
            result = self.commands.recovery(
                d,
                "cleanup_storage80",
                lambda c, resolve: cleanup(d, c, resolve_only=resolve),
                operation_id=operation_id,
            )
        reconcile(d, finished=True)
        return result

    def retire_cleanup80(self, reason):
        from .preparation_allowance80 import retire

        return retire(self.driver, reason)

    def close(self):
        if self.commands:
            self.commands.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, primary, traceback):
        try:
            self.close()
        except BaseException as cleanup:
            if primary is None:
                raise
            primary.cleanup_errors = (
                tuple(getattr(primary, "cleanup_errors", ()))
                + (str(getattr(cleanup, "code", type(cleanup).__name__)),)
                + tuple(getattr(cleanup, "cleanup_errors", ()))
            )
        return False
