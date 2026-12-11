"""Standalone trusted guest setup input; literal source bytes are never imported.

Only closed offline registered volume identities authorize the new WD boundary.
This module also exposes pure checks to source/installed fixture tests.
"""

import os
import stat
import json
import hashlib
import re
from pathlib import Path


def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(x):
    return hashlib.sha256(canonical(x)).hexdigest()


def literal_file(path, pin):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    primary = None
    try:
        st = os.fstat(fd)
        raw = os.read(fd, 131073)
        now = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
            != (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns)
            or len(raw) > 131072
            or pin != dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        ):
            raise ValueError("solution_input_changed85")
        return raw
    except BaseException as e:
        primary = e
        raise
    finally:
        try:
            os.close(fd)
        except BaseException as e:
            if primary is None:
                raise
            primary.add_note("independent_input_close85:" + repr(e))


def checked(value):
    if (
        type(value) is not dict
        or set(value) != {"schema_version", "kind", "registrations"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or value["kind"] != "TRUSTED_OFFLINE_SOLUTION_INPUTS85"
        or type(value["registrations"]) is not list
        or not 1 <= len(value["registrations"]) <= 16
    ):
        raise ValueError("solution_registration_schema85")
    seen = set()
    for r in value["registrations"]:
        if (
            set(r)
            != {
                "solution_ref",
                "installation_id",
                "owner_id",
                "manifest_digest",
                "core_ref",
                "source_sha256",
                "dependency_digests",
                "input_volume",
                "files",
                "bundle_digest",
                "digest",
                "input_names",
            }
            or r["manifest_digest"] != r["solution_ref"]["digest"]
            or r["manifest_digest"] in seen
        ):
            raise ValueError("solution_registration_identity85")
        seen.add(r["manifest_digest"])
        if (
            r["input_volume"] != "splime-q12-" + r["manifest_digest"]
            or digest({k: v for k, v in r.items() if k not in {"digest", "input_names"}}) != r["digest"]
            or type(r["files"]) is not dict
            or not 2 <= len(r["files"]) <= 4
            or set(r["files"]) != set(r["input_names"])
        ):
            raise ValueError("solution_registration_digest85")
        for name, pin in r["files"].items():
            if name != "bundle.json" and not re.fullmatch("[a-f0-9]{32}\\.yaml", name):
                raise ValueError("solution_registration_path85")
            if (
                not re.fullmatch("[a-zA-Z0-9_.-]{1,127}", r["input_names"][name])
                or set(pin) != {"bytes", "sha256"}
                or type(pin["bytes"]) is not int
                or not 1 <= pin["bytes"] <= 32768
                or not re.fullmatch("[a-f0-9]{64}", pin["sha256"])
            ):
                raise ValueError("solution_registration_pin85")
    return value


def verify_dependencies(root, plan, dependencies):
    # Trusted offline recipe has already installed/merged the exact locked wheels.
    # Compare actual rootfs bytes to that wheel's RECORD; digest membership alone
    # never establishes name/version availability. No imports/installer/probe.
    import zipfile
    import csv
    import io
    import base64
    import email

    site = Path("/opt/splime73/python-distribution/python/lib/python3.13/site-packages")
    if len(dependencies) > 8:
        raise ValueError("solution_dependency_bound85")
    for dep in dependencies:
        matches = [(n, p) for n, p in plan["artifacts"].items() if p["sha256"] == dep["digest"]]
        if len(matches) != 1 or matches[0][1]["bytes"] > 134217728:
            raise ValueError("solution_dependency_unprepared85")
        name, pin = matches[0]
        raw = literal_dependency(root / "artifacts" / name, pin)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            md = [n for n in names if n.endswith(".dist-info/METADATA")]
            records = [n for n in names if n.endswith(".dist-info/RECORD")]
            if (
                len(names) > 10000
                or len(names) != len(set(names))
                or len(md) != 1
                or len(records) != 1
                or sum(i.file_size for i in infos) > 268435456
                or any(
                    i.file_size > 134217728
                    or i.flag_bits & 1
                    or i.filename.startswith("/")
                    or ".." in Path(i.filename).parts
                    for i in infos
                )
                or z.getinfo(md[0]).file_size > 262144
                or z.getinfo(records[0]).file_size > 2097152
            ):
                raise ValueError("solution_dependency_wheel85")
            rows = list(csv.reader(io.StringIO(z.read(records[0]).decode())))
            listed = [r[0] for r in rows if len(r) == 3]
            payload = {i.filename for i in infos if not i.is_dir()}
            optional = {records[0] + ".jws", records[0] + ".p7s"}
            if len(listed) != len(rows) or len(listed) != len(set(listed)) or set(listed) != (payload - optional):
                raise ValueError("solution_dependency_record85")
            metadata = email.message_from_bytes(z.read(md[0]))
            normalize = lambda n: re.sub("[-_.]+", "-", n).lower()
            if normalize(metadata["Name"]) != normalize(dep["name"]) or metadata["Version"] != dep["version"]:
                raise ValueError("solution_dependency_identity85")
            total = 0
            for n, h, size in rows:
                if n == records[0]:
                    if h or size:
                        raise ValueError("solution_dependency_record85")
                    continue
                if not h or not size:
                    raise ValueError("solution_dependency_record85")
                if n.startswith("/") or ".." in Path(n).parts or ".data" in n.split("/")[0]:
                    raise ValueError("solution_dependency_layout85")
                count = int(size)
                total += count
                if count < 0 or total > 268435456 or not h.startswith("sha256="):
                    raise ValueError("solution_dependency_bound85")
                path = site / n
                if any(p.is_symlink() for p in [path, *path.parents]):
                    raise ValueError("solution_dependency_path85")
                with path.open("rb") as f:
                    data = f.read(count + 1)
                if len(data) != count or h != "sha256=" + base64.urlsafe_b64encode(
                    hashlib.sha256(data).digest()
                ).decode().rstrip("="):
                    raise ValueError("solution_dependency_installed_mismatch85")


def literal_dependency(path, pin):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    primary = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size != pin["bytes"]:
            raise ValueError("solution_dependency_file85")
        chunks = []
        left = pin["bytes"] + 1
        while left:
            b = os.read(fd, min(left, 1048576))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        raw = b"".join(chunks)
        now = os.fstat(fd)
        if (
            (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) != (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns)
            or len(raw) != pin["bytes"]
            or hashlib.sha256(raw).hexdigest() != pin["sha256"]
        ):
            raise ValueError("solution_dependency_file85")
        return raw
    except BaseException as e:
        primary = e
        raise
    finally:
        try:
            os.close(fd)
        except BaseException as e:
            if primary is None:
                raise
            primary.add_note("independent_dependency_close85:" + repr(e))


def materialize(root, plan, engine):
    pin = plan["inputs"]["solutions85.json"]
    raw = literal_file(root / "inputs/solutions85.json", pin)
    value = checked(json.loads(raw))
    for r in value["registrations"]:
        blobs = {}
        for name, pin in r["files"].items():
            input_name = r["input_names"][name]
            if plan["inputs"].get(input_name) != pin:
                raise ValueError("solution_unplanned_source85")
            blobs[name] = literal_file(root / "inputs" / input_name, pin)
        b = json.loads(blobs["bundle.json"])
        if (
            digest(b) != r["bundle_digest"]
            or b["manifest_digest"] != r["manifest_digest"]
            or b["core_ref"] != r["core_ref"]
            or b["source_sha256"] != r["source_sha256"]
            or [d["digest"] for d in b["dependencies"]] != r["dependency_digests"]
        ):
            raise ValueError("solution_bundle_changed85")
        verify_dependencies(root, plan, b["dependencies"])
        vol = engine(
            "POST",
            "/volumes/create",
            dict(
                Name=r["input_volume"],
                Labels={"splime.q12.manifest": r["manifest_digest"], "splime.q12.preparation": digest(plan)},
            ),
        )
        mount = Path(vol["Mountpoint"])
        expected = Path("/opt/splime73/docker-data/volumes") / r["input_volume"] / "_data"
        if mount != expected or any(p.is_symlink() for p in [mount, *mount.parents]):
            raise ValueError("solution_volume_path85")
        if list(mount.iterdir()):
            raise ValueError("solution_volume_exists85")
        for name, raw in blobs.items():
            fd = os.open(mount / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
            try:
                with os.fdopen(fd, "wb") as f:
                    fd = None
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
            finally:
                if fd is not None:
                    os.close(fd)
    return value


def require_container(config, binding, raw):
    value = checked(config["solutions85"])
    if digest(value) != config["solutions85_digest"]:
        raise ValueError("solution_registration_replaced85")
    matches = [r for r in value["registrations"] if r["manifest_digest"] == binding.get("manifest_digest")]
    if len(matches) != 1:
        raise ValueError("solution_not_registered85")
    r = matches[0]
    mounts = raw.get("HostConfig", {}).get("Mounts")
    expected = [
        dict(Type="volume", Source=r["input_volume"], Target="/inputs", ReadOnly=True, VolumeOptions=dict(NoCopy=True))
    ]
    if mounts != expected:
        raise ValueError("solution_volume_substitution85")
    labels = raw.get("Config", {}).get("Labels", {})
    if labels.get("splime.sol85.registration") != r["digest"]:
        raise ValueError("solution_registration_label85")
    return r
