"""Explicit, finite headless entrypoint. Import/help/check opens no runtime.

The SDK is the sole supported package owner. No Console listener, browser,
model manager, autostart or download is constructed by this composition.
"""

from __future__ import annotations
import argparse
from pathlib import Path
import json
import os
import sys
import time

from . import FleetError, closed, identifier, wire
from .delivery110 import manifest, sha


def config(value):
    value = closed(value, {"schema_version", "authority", "account_id", "target", "credential_ref", "profile_digest"})
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise FleetError("fleet_delivery_version_incompatible", 409)
    identifier(value["account_id"])
    sha(value["profile_digest"])
    t = closed(value["target"], {"machine_id", "installation_id", "connection_id", "connection_epoch"})
    for v in t.values():
        identifier(v)
    if (
        not isinstance(value["credential_ref"], str)
        or not 1 <= len(value["credential_ref"]) <= 256
        or not value["credential_ref"].startswith(("keyring:", "file:"))
    ):
        raise FleetError("fleet_credential_ref_invalid")
    # URL validation only; a client is not instantiated for check/help.
    from urllib.parse import urlsplit

    u = urlsplit(value["authority"])
    if (
        u.username
        or u.password
        or u.query
        or u.fragment
        or not u.hostname
        or u.scheme not in ("https", "http")
        or (u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost", "::1"))
    ):
        raise FleetError("fleet_authority_invalid")
    return value


def read_config(path):
    with Path(path).open("rb") as f:
        raw = f.read(32769)
    if len(raw) > 32768:
        raise FleetError("fleet_payload_too_large", 413)
    from spl.personal.validation import loads

    return config(loads(raw))


class OwnerSetup:
    """Explicit local metadata setup; no Host, worker, listener or engine."""

    def __init__(self, home):
        import fcntl
        from spl.personal.database import safe_directory
        from spl.daemon.host_resources import safe_file
        from spl.personal.launcher import identity
        from spl.personal.restore15 import pending

        self.home = Path(home).absolute()
        fd = safe_directory(self.home)
        os.close(fd)
        self.fd = safe_file(self.home / "controller11.lock")
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if pending(self.home):
                raise FleetError("fleet_restored_binding_archived", 403)
            self.ids = identity(self.home)
        except BaseException:
            os.close(self.fd)
            raise

    def close(self):
        os.close(self.fd)


def approve_script(home, source, expected_sha, result_schema):
    import stat
    from hashlib import sha256
    from spl.personal.local_registry import LocalRegistry
    from spl.personal.dispatch_store import DispatchStore
    from spl.personal.validation import loads

    setup = OwnerSetup(home)
    registry = store = None
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
                raise FleetError("fleet_blob_too_large", 413)
            raw = os.read(fd, 16385)
        finally:
            os.close(fd)
        if not raw or sha256(raw).hexdigest() != sha(expected_sha):
            raise FleetError("fleet_code_pin_mismatch", 409)
        raw.decode("utf-8")
        with Path(result_schema).open("rb") as f:
            schema = f.read(8193)
        if len(schema) > 8192:
            raise FleetError("fleet_payload_too_large", 413)
        registry = LocalRegistry(setup.home / "core")
        # Registering a declared current interpreter does not probe/execute it.
        registry.store.register_env("headless-owner313", sys.executable)
        obj = registry.store.register_object(
            "headless_owner_text", "headless_owner_text", "headless-owner313", yaml_text=raw.decode()
        )
        store = DispatchStore(setup.home, *setup.ids, core_version_exists=registry.exists)
        profile = store.configure_profile(
            registry.store.get_object_version(obj["version_id"]), result_schema=loads(schema)
        )
        from spl.personal.fleet_context110 import approve

        policy = approve(store, profile)
        return dict(
            profile_digest=profile,
            code_sha256=expected_sha,
            local_object_version_id=obj["version_id"],
            native_policy_ref=policy,
            trusted_owner_approval=True,
            execution_started=False,
        )
    finally:
        if store:
            store.close()
        if registry:
            registry.close()
        setup.close()


def enroll(home, authority, code, profile_digest, output):
    from .enrollment111 import enroll as persist_enrollment

    return persist_enrollment(home, authority, code, profile_digest, output)


def offline_permission(home, value, enabled=None):
    """Explicit local metadata permission/readback; opens no Host or executor."""
    from spl.personal.dispatch_store import DispatchStore
    from spl.personal.database import decode, encode
    from spl.fleet import fingerprint

    setup = OwnerSetup(home)
    store = None
    try:
        if setup.ids[0] != value["target"]["installation_id"]:
            raise FleetError("fleet_installation_mismatch", 403)
        store = DispatchStore(setup.home, *setup.ids)
        scope = fingerprint(
            dict(authority=value["authority"].rstrip("/"), account=value["account_id"], target=value["target"])
        )
        with store.transaction() as c:
            if enabled is not None:
                if type(enabled) is not bool:
                    raise FleetError("fleet_invalid_schema")
                c.execute(
                    "INSERT INTO fleet114_control VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET enabled=excluded.enabled",
                    (scope, int(enabled)),
                )
                from spl.personal.fleet_offline114 import _event

                _event(c, scope, "local_permission", dict(enabled=enabled))
            row = c.execute("SELECT enabled FROM fleet114_control WHERE scope=?", (scope,)).fetchone()
            grants = []
            for r in c.execute(
                "SELECT id,body,anchor FROM fleet114_grants WHERE scope=? ORDER BY rowid DESC LIMIT 8", (scope,)
            ):
                g = decode(r["body"])
                a = decode(r["anchor"])
                grants.append(
                    dict(
                        id=r["id"],
                        status=g["status"],
                        restart_blocked=bool(a.get("restart_blocked")),
                        new_go_requires_live_controller_continuity=True,
                    )
                )
        return dict(
            offline_enabled=bool(row and row[0]),
            grants=grants,
            execution_started=False,
            opens_runtime=False,
            remediation="fence_original_permits_then_issue_new_grant_after_lost_controller_continuity",
        )
    finally:
        if store:
            store.close()
        setup.close()


class HeadlessRuntime:
    """Production composition; tests replace only physical executor/telemetry.

    Opening this explicit runtime may reconcile the existing Host authority.
    It is never called by help/config validation or installation.
    """

    def __init__(self, home, value, *, controller_nonce):
        import fcntl
        from spl.personal.database import safe_directory
        from spl.personal.launcher import identity
        from spl.personal.local_registry import LocalRegistry
        from spl.personal.dispatch_store import DispatchStore
        from spl.personal.dispatch import DispatchEngine
        from spl.personal.fleet_target110 import FleetTarget
        from spl.personal.fleet_resources110 import HeadlessControl
        from spl.personal.dispatch_process import identity as process_identity
        from spl.personal.restore15 import pending
        from spl.daemon.host_resources import HostAuthority, safe_file
        from spl.daemon.secret_store import SecretStore
        from .transport110 import FleetTransport

        home = Path(home).absolute()
        self._closed = False
        self._closers = []
        identifier(controller_nonce)
        witness = process_identity(os.getpid(), controller_nonce)
        if witness["pid"] != witness["pgid"]:
            raise FleetError("fleet_dedicated_controller_session_required", 409)
        argv = witness["argv"]
        module = "-m" in argv and argv[argv.index("-m") + 1 : argv.index("-m") + 2] == ["spl.fleet.headless110"]
        script = len(argv) > 1 and Path(argv[1]).name == "splime-headless"
        if (
            not (module or script)
            or argv.count("--controller-nonce") != 1
            or argv[argv.index("--controller-nonce") + 1 : argv.index("--controller-nonce") + 2] != [controller_nonce]
            or argv.count("--home") != 1
            or argv[argv.index("--home") + 1 : argv.index("--home") + 2] != [str(home)]
        ):
            raise FleetError("fleet_controller_identity_unknown", 409)
        fd = safe_directory(home)
        os.close(fd)
        if pending(home):
            raise FleetError("fleet_restored_binding_archived", 403)
        self.controller = safe_file(home / "controller11.lock")
        self._closers.append(lambda: os.close(self.controller))
        try:
            fcntl.flock(self.controller, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ids = identity(home)
            if ids[0] != value["target"]["installation_id"]:
                raise FleetError("fleet_installation_mismatch", 403)
            self.registry = LocalRegistry(home / "core")
            self._closers.append(self.registry.close)
            self.store = DispatchStore(home, *ids, core_version_exists=self.registry.exists)
            self._closers.append(self.store.close)
            self.host = HostAuthority.open(home)
            self._closers.append(self.host.close)
            self.control = HeadlessControl(self.host, ids[0], home, witness)
            self._closers.append(self.control.close)
            self.engine = DispatchEngine(self.store, self.registry.store, value["profile_digest"], host=self.host)
            self._closers.append(self.engine.close)
            secret = SecretStore(home / "core").get(value["credential_ref"])
            transport = FleetTransport(value["authority"], secret)
            self.agent = FleetTarget(
                self.store,
                self.engine,
                transport,
                account_id=value["account_id"],
                target=value["target"],
                profile_digest=value["profile_digest"],
                control=self.control,
            )
            from spl.personal.fleet_offline114 import OfflineAgent

            self.offline = OfflineAgent(self.agent)
            self._closers.append(self.offline.close)
        except BaseException:
            self.close()
            raise

    def enable(self):
        self.engine.enable()
        self.control.admit()
        self.agent.enable()

    def close(self):
        if self._closed:
            return
        # One inherited cooperative endpoint includes the close-only original
        # permit fence; subsequent engine/control close cannot reset its budget.
        from spl.personal.shutdown86 import scope, remaining

        with scope(time.monotonic() + 24):
            while self._closers:
                if remaining(24) <= 0:
                    raise FleetError("fleet_controller_cleanup_pending", 409)
                self._closers[-1]()
                self._closers.pop()
            self._closed = True


def main(argv=None, *, runtime_factory=HeadlessRuntime):
    parser = argparse.ArgumentParser(
        prog="splime-headless",
        description="Explicit SDK-only finite online/offline headless agent; no listener or automatic enrollment/download",
    )
    parser.add_argument("--home", type=Path)
    parser.add_argument(
        "--controller-nonce", help="Fresh explicit process identity token; runtime requires a dedicated process group"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("manifest")
    sub.add_parser("init")
    approval = sub.add_parser("approve-script")
    approval.add_argument("--source", type=Path, required=True)
    approval.add_argument("--expected-sha", required=True)
    approval.add_argument("--result-schema", type=Path, required=True)
    enrollment = sub.add_parser("enroll")
    enrollment.add_argument("--authority", required=True)
    enrollment.add_argument("--profile-digest", required=True)
    enrollment.add_argument("--output", required=True, type=Path)
    recovery = sub.add_parser(
        "enroll-recover", help="Recover only a saved local enrollment; never redeems a code or enables execution"
    )
    recovery.add_argument("--output", required=True, type=Path)
    check = sub.add_parser("check")
    check.add_argument("--config", required=True, type=Path)
    for name in ("run", "enable", "drain", "offline-enable", "offline-disable", "offline-status"):
        p = sub.add_parser(name)
        p.add_argument("--config", required=True, type=Path)
        if name == "run":
            p.add_argument("--cycles", type=int, default=1)
            p.add_argument("--wall-seconds", type=int, default=30)
            p.add_argument("--interval", type=float, default=1)
            p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    runtime = None
    try:
        if args.command == "manifest":
            result = manifest()
        elif args.command in (
            "init",
            "approve-script",
            "enroll",
            "enroll-recover",
            "offline-enable",
            "offline-disable",
            "offline-status",
        ):
            if args.home is None or not args.home.is_absolute():
                raise FleetError("fleet_home_required")
            if args.command == "init":
                setup = OwnerSetup(args.home)
                try:
                    result = dict(installation_id=setup.ids[0], remote_execution_default=False)
                finally:
                    setup.close()
            elif args.command.startswith("offline-"):
                value = read_config(args.config)
                result = offline_permission(
                    args.home, value, None if args.command == "offline-status" else args.command == "offline-enable"
                )
            elif args.command == "approve-script":
                result = approve_script(args.home, args.source, args.expected_sha, args.result_schema)
            elif args.command == "enroll-recover":
                from .enrollment111 import recover

                result = recover(args.home, args.output)
            else:
                code = sys.stdin.readline(258).strip()
                result = enroll(args.home, args.authority, code, args.profile_digest, args.output)
        else:
            value = read_config(args.config)
            if args.command == "check" or (args.command == "run" and args.dry_run):
                result = dict(valid=True, remote_execution_default=False, opens_runtime=False, capabilities=manifest())
            else:
                if args.home is None or not args.home.is_absolute():
                    raise FleetError("fleet_home_required")
                if args.command == "run" and (
                    not 1 <= args.cycles <= 128 or not 1 <= args.wall_seconds <= 3600 or not 0.1 <= args.interval <= 30
                ):
                    raise FleetError("fleet_operator_bounds_invalid")
                if not args.controller_nonce:
                    raise FleetError("fleet_controller_nonce_required", 409)
                identifier(args.controller_nonce)
                deadline = time.monotonic() + args.wall_seconds if args.command == "run" else None
                runtime = runtime_factory(args.home, value, controller_nonce=args.controller_nonce)
                if args.command == "enable":
                    runtime.enable()
                    result = dict(remote_enabled=True, task_started=False)
                elif args.command == "drain":
                    runtime.agent.drain()
                    result = dict(drained=True, local_only_untouched=True)
                else:
                    result = {}
                    for i in range(args.cycles):
                        if time.monotonic() >= deadline:
                            break
                        result = runtime.agent.cycle(deadline=deadline)
                        if i + 1 < args.cycles:
                            time.sleep(min(args.interval, max(0, deadline - time.monotonic())))
        if runtime is not None:
            closing, runtime = runtime, None
            closing.close()
            result = dict(result, controller_resource_end="unobserved_until_process_exit_and_authoritative_reconcile")
            if getattr(closing, "offline", None) is not None:
                result["offline_cleanup"] = closing.offline.close_result
        print(json.dumps(result, sort_keys=True, ensure_ascii=False))
        return 0
    except Exception as exc:
        # Payloads, filenames, credential refs and remote error text are private.
        code = exc.code if isinstance(exc, FleetError) else "fleet_headless_failed"
        result = dict(error=code, actual_qualification=False)
        if code == "fleet_enrollment_recovery_required":
            result["enrollment_outcome"] = exc.enrollment_outcome
        print(json.dumps(result), file=sys.stderr)
        return 1
    finally:
        if runtime is not None:
            try:
                runtime.close()
            except Exception:
                pass  # Durable holds retained; the primary typed failure is already returned.


if __name__ == "__main__":
    raise SystemExit(main())
