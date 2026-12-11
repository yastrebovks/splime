"""Local, no-clobber enrollment persistence; recovery never redeems a code.

The adjacent private receipt records public binding metadata, not a secret.
It is deliberately not a remote transaction: after an uncertain redeem the
owner must read/revoke the Server binding before a new enrollment.
"""

from __future__ import annotations
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import uuid

from . import FleetError, wire


def _write_all(fd, raw):
    view = memoryview(raw)
    while view:
        count = os.write(fd, view)
        if count <= 0 or count > len(view):
            raise OSError("incomplete enrollment write")
        view = view[count:]


class Destination:
    def __init__(self, output):
        output = Path(output).absolute()
        if ".." in output.parts or output.name in ("", ".", ".."):
            raise FleetError("fleet_enrollment_destination_invalid")
        self.name = output.name
        self.receipt = ".splime-enrollment-" + sha256(os.fsencode(self.name)).hexdigest()[:32] + ".json"
        self.fd = os.open(output.anchor, os.O_RDONLY | os.O_DIRECTORY)
        self.stages = {}
        try:
            for part in output.parent.parts[1:]:
                new = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
                os.close(self.fd)
                self.fd = new
            parent = os.fstat(self.fd)
            if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
                raise FleetError("fleet_enrollment_destination_invalid", 409)
        except BaseException:
            os.close(self.fd)
            raise

    def close(self):
        for name, expected in self.stages.items():
            try:
                current = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
                if (current.st_dev, current.st_ino) == expected:
                    os.unlink(name, dir_fd=self.fd)
            except OSError:
                pass  # A leftover own empty stage is not a remote rollback.
        os.close(self.fd)

    def absent(self, name):
        try:
            os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise FleetError("fleet_enrollment_destination_exists", 409)

    def stage(self, raw):
        name = ".splime-enroll-" + uuid.uuid4().hex
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
        info = os.fstat(fd)
        self.stages[name] = (info.st_dev, info.st_ino)
        try:
            _write_all(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        return name

    def read(self, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_size > 32768
            ):
                raise FleetError("fleet_enrollment_recovery_invalid", 409)
            raw = bytearray()
            while len(raw) <= 32768:
                chunk = os.read(fd, 32769 - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > 32768:
                raise FleetError("fleet_enrollment_recovery_invalid", 409)
            return bytes(raw)
        finally:
            os.close(fd)

    def publish(self, raw, *, recovery=False):
        stage = self.stage(raw)
        try:
            os.link(stage, self.name, src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
        except FileExistsError:
            if not recovery or self.read(self.name) != raw:
                raise FleetError("fleet_enrollment_destination_exists", 409)
        os.unlink(stage, dir_fd=self.fd)
        self.stages.pop(stage)
        os.fsync(self.fd)

    def record(self, value, *, initial=False):
        # Only replace our exact nonce-bearing receipt, never an unrelated file.
        if not initial:
            old = json.loads(self.read(self.receipt))
            if old.get("nonce") != value["nonce"]:
                raise FleetError("fleet_enrollment_recovery_invalid", 409)
        raw = wire(value)
        stage = self.stage(raw)
        if initial:
            os.link(stage, self.receipt, src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
        else:
            os.replace(stage, self.receipt, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        os.unlink(stage, dir_fd=self.fd) if initial else None
        self.stages.pop(stage)
        os.fsync(self.fd)


def enroll(home, authority, code, profile_digest, output):
    from .headless110 import OwnerSetup, config
    from .delivery110 import sha
    from .transport110 import FleetTransport
    from spl.daemon.secret_store import SecretStore

    # These checks and a durable staging write precede the one-use operation.
    sha(profile_digest)
    transport = FleetTransport(authority, code)
    destination = Destination(output)
    setup = None
    started = False
    receipt = None
    try:
        destination.absent(destination.name)
        destination.absent(destination.receipt)
        destination.stage(b"")
        setup = OwnerSetup(home)
        receipt = dict(
            schema_version=1,
            nonce=uuid.uuid4().hex,
            output_name=destination.name,
            installation_id=setup.ids[0],
            authority=transport.authority,
            profile_digest=profile_digest,
            state="prepared",
            config=None,
            credential_id=None,
            credential_sha256=None,
        )
        destination.record(receipt, initial=True)
        receipt["state"] = "redeeming"
        destination.record(receipt)
        started = True
        result = transport.call(
            "POST", "/device-fleet/v1/enrollments/redeem", dict(code=code, installation_id=setup.ids[0])
        )
        if result["target"]["installation_id"] != setup.ids[0]:
            raise FleetError("fleet_installation_mismatch", 403)
        # Validate all public config fields before storing the returned secret.
        key = "headless111:" + result["credential_id"]
        value = config(
            dict(
                schema_version=1,
                authority=transport.authority,
                account_id=result["account_id"],
                target=result["target"],
                credential_ref="file:" + key,
                profile_digest=profile_digest,
            )
        )
        secret = result["credential"]
        if not isinstance(secret, str) or not 1 <= len(secret) <= 256:
            raise FleetError("fleet_credential_required", 403)
        receipt.update(
            state="redeemed",
            config=value,
            credential_id=result["credential_id"],
            credential_sha256=sha256(secret.encode()).hexdigest(),
        )
        destination.record(receipt)
        reference = SecretStore(setup.home / "core").put(key, secret)
        value = config(dict(value, credential_ref=reference))
        saved = SecretStore(setup.home / "core").get(reference)
        if not isinstance(saved, str) or sha256(saved.encode()).hexdigest() != receipt["credential_sha256"]:
            raise FleetError("fleet_enrollment_owner_revoke_required", 409)
        receipt.update(state="secret_saved", config=value)
        destination.record(receipt)
        destination.publish(wire(value))
        receipt["state"] = "configured"
        destination.record(receipt)
        return dict(enrolled=True, remote_execution_default=False, target=value["target"], config_written=True)
    except Exception as exc:
        if started:
            # The last fsynced receipt is authoritative about local progress.
            # Even a valid linked config may have uncertain directory durability.
            error = FleetError("fleet_enrollment_recovery_required", 409)
            error.enrollment_outcome = "redeem_may_have_committed_use_enroll_recover_or_owner_revoke"
            raise error from None
        raise
    finally:
        if setup:
            setup.close()
        destination.close()


def recover(home, output):
    from .headless110 import OwnerSetup, config
    from . import closed, identifier
    from .delivery110 import sha
    from spl.daemon.secret_store import SecretStore

    destination = Destination(output)
    setup = None
    try:
        receipt = closed(
            json.loads(destination.read(destination.receipt)),
            {
                "schema_version",
                "nonce",
                "output_name",
                "installation_id",
                "authority",
                "profile_digest",
                "state",
                "config",
                "credential_id",
                "credential_sha256",
            },
        )
        if (
            type(receipt["schema_version"]) is not int
            or receipt["schema_version"] != 1
            or receipt["output_name"] != destination.name
        ):
            raise FleetError("fleet_enrollment_recovery_invalid", 409)
        identifier(receipt["nonce"])
        identifier(receipt["installation_id"])
        if receipt["state"] not in ("redeemed", "secret_saved", "configured"):
            raise FleetError("fleet_enrollment_owner_revoke_required", 409)
        identifier(receipt["credential_id"])
        sha(receipt["credential_sha256"])
        sha(receipt["profile_digest"])
        value = config(receipt["config"])
        if (
            value["target"]["installation_id"] != receipt["installation_id"]
            or value["authority"] != receipt["authority"]
            or value["profile_digest"] != receipt["profile_digest"]
        ):
            raise FleetError("fleet_enrollment_recovery_invalid", 409)
        setup = OwnerSetup(home)
        if setup.ids[0] != receipt["installation_id"]:
            raise FleetError("fleet_installation_mismatch", 403)
        secrets = SecretStore(setup.home / "core")
        # A put may have stored a value before returning an error. Only the same
        # unique credential key and recorded hash can recover that local value.
        key = "headless111:" + receipt["credential_id"]
        candidates = [value["credential_ref"]] if receipt["state"] != "redeemed" else ["keyring:" + key, "file:" + key]
        reference = None
        for candidate in candidates:
            if candidate not in ("keyring:" + key, "file:" + key):
                raise FleetError("fleet_enrollment_recovery_invalid", 409)
            try:
                secret = secrets.get(candidate)
            except Exception:
                continue
            if sha256(secret.encode()).hexdigest() == receipt["credential_sha256"]:
                reference = candidate
                break
        if reference is None:
            raise FleetError("fleet_enrollment_owner_revoke_required", 409)
        value = config(dict(value, credential_ref=reference))
        destination.publish(wire(value), recovery=True)
        receipt.update(state="configured", config=value)
        destination.record(receipt)
        return dict(
            config_recovered=True,
            remote_execution_default=False,
            remote_readiness="NOT_CHECKED",
            target=value["target"],
        )
    finally:
        if setup:
            setup.close()
        destination.close()
