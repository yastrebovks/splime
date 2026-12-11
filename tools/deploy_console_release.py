"""Parameterized production-0.4.12 deploy-console.py atomic exchange pattern.

Verification is safe on macOS/Linux. Deployment/rollback is Linux root-only and
is performed solely by the owner, after the server readiness/version gate.
"""

from pathlib import Path
import argparse
import ctypes
import datetime
import hashlib
import json
import os
import re
import tarfile
import tempfile
import urllib.request


def digest(data):
    return hashlib.sha256(data).hexdigest()


def console_base_version(version):
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:\.post[1-9]\d*)?", version) if isinstance(version, str) else None
    if not match:
        raise ValueError("Console version must be x.y.z or x.y.z.postN")
    return match[1]


def verify_tree(stage, release):
    raw = (stage / "static-integrity.json").read_bytes()
    manifest = json.loads(raw)
    if manifest["schema_version"] != 3 or manifest["release_id"] != "splime-" + console_base_version(release):
        raise ValueError("Console integrity identity mismatch")
    expected = {"static-integrity.json"}
    for name, sha in manifest["assets"].items():
        if not name.startswith("./") or ".." in Path(name).parts or Path(name[2:]).is_absolute():
            raise ValueError("Unsafe Console asset path")
        relative = name[2:]
        expected.add(relative)
        file = stage / relative
        if file.is_symlink() or digest(file.read_bytes()) != sha:
            raise ValueError("Console asset checksum mismatch: " + relative)
    if {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()} != expected:
        raise ValueError("Unexpected Console payload files")
    build = json.loads((stage / "build.json").read_bytes())
    if (
        build.get("release_id") != "splime-" + console_base_version(release)
        or build["version"] != release
        or build["evidence_state"] != "built"
        or build.get("source", {}).get("ref") != "v" + release
    ):
        raise ValueError("Console build identity is not built evidence for this release")
    return raw, manifest


def unpack(archive_path, sha256, destination, release):
    if digest(archive_path.read_bytes()) != sha256:
        raise ValueError("Console archive checksum mismatch")
    with tarfile.open(archive_path) as archive:
        names = set()
        for member in archive.getmembers():
            if not (member.isfile() or member.isdir()) or member.name in names:
                raise ValueError("Unsafe/duplicate Console archive member")
            names.add(member.name)
            if member.name.split("/")[0] != "splime-console-" + release or ".." in Path(member.name).parts:
                raise ValueError("Unexpected Console archive root")
        archive.extractall(destination, filter="data")
    stage = destination / ("splime-console-" + release)
    verify_tree(stage, release)
    return stage


def assert_server_identity(version, console_version):
    base = console_base_version(console_version)
    for key in ("declared", "deployment"):
        authority = version.get(key, {})
        if console_base_version(authority.get("version")) != base or authority.get("release_id") != "splime-" + base:
            raise ValueError("Server declaration/deployment does not match the Console compatibility identity")


def fetch(url):
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status != 200:
            raise ValueError("Console HTTP smoke did not return 200")
        return response.read()


def exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(a), -100, os.fsencode(b), 2):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path)
    p.add_argument("--sha256")
    p.add_argument("--version", default="0.6.0")
    p.add_argument("--previous-version", default="0.4.13")
    p.add_argument("--verify-only", action="store_true")
    p.add_argument("--rollback", action="store_true")
    p.add_argument("--live", type=Path)
    p.add_argument("--releases", type=Path)
    p.add_argument("--backup", type=Path)
    p.add_argument("--public-base")
    p.add_argument("--server-version-url", default="http://127.0.0.1:9876/version")
    p.add_argument("--receipt", type=Path)
    a = p.parse_args()
    try:
        for v in [a.version, a.previous_version]:
            console_base_version(v)
    except ValueError as exc:
        p.error(str(exc))
    if a.verify_only:
        if not a.archive or not a.sha256:
            p.error("--archive and --sha256 are required")
        with tempfile.TemporaryDirectory(prefix="console-verify-") as temp:
            stage = unpack(a.archive, a.sha256, Path(temp), a.version)
            _, manifest = verify_tree(stage, a.version)
            print(json.dumps({"verified": True, "version": a.version, "assets": len(manifest["assets"])}))
        return
    if not all([a.live, a.releases, a.backup, a.public_base, a.receipt]):
        p.error("deploy/rollback requires --live --releases --backup --public-base --receipt")
    if os.geteuid() != 0:
        raise SystemExit("Linux root required")
    if not a.public_base.startswith("https://"):
        raise SystemExit("--public-base must use HTTPS")
    expected_version = a.previous_version if a.rollback else a.version
    version = json.loads(fetch(a.server_version_url))
    assert_server_identity(version, expected_version)
    if a.rollback:
        raw, manifest = verify_tree(a.backup, a.previous_version)
        exchange(a.live, a.backup)
        pending = a.backup
    else:
        if not a.archive or not a.sha256:
            p.error("--archive and --sha256 are required")
        if not a.live.is_dir() or a.backup.exists() or a.backup.is_symlink():
            raise ValueError("Active Console missing or backup path already exists")
        if json.loads((a.live / "build.json").read_bytes())["version"] != a.previous_version:
            raise ValueError("Active Console version differs from --previous-version")
        target = a.releases / f"console-{a.version}-{a.sha256[:12]}"
        pending = a.live.parent / f".{a.live.name}-{a.version}-pending"
        if target.exists() or target.is_symlink() or pending.exists() or pending.is_symlink():
            raise ValueError("Immutable release or pending path already exists")
        with tempfile.TemporaryDirectory(prefix="console-exchange-check-", dir=a.releases) as temp:
            x, y = Path(temp) / "a", Path(temp) / "b"
            x.mkdir()
            (x / "proof").write_text("old")
            y.symlink_to(target)
            exchange(x, y)
            assert x.is_symlink() and (y / "proof").read_text() == "old"
            exchange(x, y)
        with tempfile.TemporaryDirectory(prefix="console-unpack-", dir=a.releases) as temp:
            stage = unpack(a.archive, a.sha256, Path(temp), a.version)
            raw, manifest = verify_tree(stage, a.version)
            for path in [stage, *stage.rglob("*")]:
                path.chmod(0o755 if path.is_dir() else 0o644)
            stage.rename(target)
        pending.symlink_to(target, target_is_directory=True)
        exchange(pending, a.live)
    successful = False
    try:
        base = a.public_base.rstrip("/") + "/"
        if fetch(base + "static-integrity.json?release=" + expected_version) != raw:
            raise ValueError("Published Console manifest differs from verified artifact")
        for name, sha in manifest["assets"].items():
            if digest(fetch(base + name[2:] + "?release=" + expected_version)) != sha:
                raise ValueError("Published Console asset differs: " + name)
        successful = True
    finally:
        if not successful:
            exchange(pending, a.live)
            if not a.rollback:
                pending.unlink()
    if not a.rollback:
        pending.rename(a.backup)
    receipt = {
        "release_id": "splime-" + console_base_version(expected_version),
        "console_version": expected_version,
        "rollback": a.rollback,
        "deployed_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "archive_sha256": a.sha256 if not a.rollback else None,
        "active_path": str(a.live),
        "previous_console_backup": str(a.backup),
        "verified_https_assets": len(manifest["assets"]),
        "build_id": manifest["build_id"],
    }
    a.receipt.write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
