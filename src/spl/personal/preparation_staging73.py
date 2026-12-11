"""Private verified staging, no Core/Solution import and no shared mounts."""

import hashlib
import json
import os
import stat
import tarfile
import io
import shutil
from pathlib import Path, PurePosixPath
from .validation import canonical
from .sandbox_adapter12 import BackendError

from contextlib import contextmanager
from .preparation_deadline75 import check as check_deadline


@contextmanager
def _owned(resource):
    primary = None
    try:
        yield resource
    except BaseException as exc:
        primary = exc
        raise
    finally:
        try:
            resource.close()
        except BaseException as exc:
            code = "stage_close:" + type(exc).__name__
            if primary is not None:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (code,)
            else:
                raise BackendError("preparation_stage_close_unknown", unknown=True, cleanup_errors=[code]) from exc


class _Reader:
    def __init__(self, file, deadline, phase):
        self.file, self.deadline, self.phase = file, deadline, phase
        self.count = 0

    def read(self, n=-1):
        chunks = []
        left = n
        while left != 0:
            check_deadline(self.deadline, self.phase, bytes_observed=self.count)
            data = self.file.read(min(1 << 20, left) if left > 0 else 1 << 20)
            self.count += len(data)
            check_deadline(self.deadline, self.phase, bytes_observed=self.count)
            chunks.append(data)
            if left > 0:
                left -= len(data)
            if not data:
                break
        return b"".join(chunks)

    def seek(self, *a):
        check_deadline(self.deadline, self.phase)
        out = self.file.seek(*a)
        check_deadline(self.deadline, self.phase)
        return out

    def __getattr__(self, name):
        return getattr(self.file, name)


def pin(path, *, deadline=None):
    h = hashlib.sha256()
    n = 0
    check_deadline(deadline, "stage_hash_open")
    with _owned(path.open("rb")) as f:
        while True:
            check_deadline(deadline, "stage_hash_read", bytes_observed=n)
            b = f.read(1 << 20)
            check_deadline(deadline, "stage_hash_read", bytes_observed=n + len(b))
            if not b:
                break
            h.update(b)
            n += len(b)
    check_deadline(deadline, "stage_hash_complete", bytes_observed=n)
    return dict(sha256=h.hexdigest(), bytes=n)


def extract_lima(archive, target, cap=768 << 20, *, deadline=None):
    check_deadline(deadline, "stage_extract_begin")
    target.mkdir(mode=0o700)
    total = 0
    seen = set()
    with (
        _owned(archive.open("rb")) as raw,
        _owned(tarfile.open(fileobj=_Reader(raw, deadline, "stage_archive_read"), mode="r:gz")) as t,
    ):
        for item in t:
            check_deadline(deadline, "stage_extract_member", bytes_observed=total)
            name = PurePosixPath(item.name)
            if str(name) == "share/doc/lima/templates" and item.issym() and item.linkname == "../../lima/templates":
                continue
            if name.is_absolute() or ".." in name.parts or str(name) in seen or not (item.isdir() or item.isfile()):
                raise BackendError("preparation_archive_member")
            seen.add(str(name))
            out = target.joinpath(*name.parts)
            out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if item.isdir():
                out.mkdir(exist_ok=True, mode=0o700)
                continue
            total += item.size
            if total > cap:
                raise BackendError("preparation_archive_cap")
            mode = 0o700 if item.mode & 0o111 else 0o600
            with (
                _owned(t.extractfile(item)) as src,
                _owned(
                    os.fdopen(os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode), "wb")
                ) as dst,
            ):
                left = item.size
                while left:
                    check_deadline(deadline, "stage_extract_read")
                    b = src.read(min(1 << 20, left))
                    check_deadline(deadline, "stage_extract_write")
                    if not b:
                        raise BackendError("preparation_archive_truncated")
                    dst.write(b)
                    left -= len(b)
                    check_deadline(deadline, "stage_extract_written")
                dst.flush()
                check_deadline(deadline, "stage_extract_flush")
                os.fsync(dst.fileno())
                check_deadline(deadline, "stage_extract_fsync")
    check_deadline(deadline, "stage_extract_complete")
    if not (target / "bin/limactl").is_file():
        raise BackendError("preparation_lima_layout")
    return {
        str(p.relative_to(target)): dict(**pin(p, deadline=deadline), mode=stat.S_IMODE(p.stat().st_mode))
        for p in target.rglob("*")
        if p.is_file()
    }


def stage(d, *, deadline=None):
    p = Path(d.identity["prefix"])
    check_deadline(deadline, "stage_inputs_begin")
    import yaml

    config = yaml.safe_load((p / "inputs/lima.yaml").read_text())
    check_deadline(deadline, "stage_config_read")
    if config != lima_template(d.plan):
        raise BackendError("preparation_Lima_config_changed")
    recipe = json.loads((p / "inputs/recipe.json").read_text())
    check_deadline(deadline, "stage_recipe_read")
    if (
        recipe.get("schema_version") != 1
        or recipe.get("engine") != "27.5.1"
        or recipe.get("api") != "1.47"
        or recipe.get("build") != "closed-rootfs-image-import-no-pull"
    ):
        raise BackendError("preparation_recipe_changed")
    from .preparation_bridge73 import control_root

    cp = control_root(d)
    cp.mkdir(mode=0o700)
    cs = cp.lstat()
    # Ownership receipt is committed before a deadline check can abort after the
    # create syscall. No new effect occurs while a timed-out worker runs on.
    d.backend._event(
        d, "control_root_created", "observed", dict(control_binding=dict(dev=cs.st_dev, ino=cs.st_ino), phase="created")
    )
    check_deadline(deadline, "stage_control_created")
    for name in ("lima", "cache", "home"):
        check_deadline(deadline, "stage_control_directories")
        (cp / name).mkdir(mode=0o700)
        if name == "home":
            hs = (cp / name).lstat()
            d.backend._event(
                d,
                "command_home_created",
                "observed",
                dict(
                    path=str(cp / name),
                    binding=dict(dev=hs.st_dev, ino=hs.st_ino),
                    control_binding=dict(dev=cs.st_dev, ino=cs.st_ino),
                ),
            )
    for name in ("components", "cache", "docker-client"):
        check_deadline(deadline, "stage_task_directories")
        (p / name).mkdir(mode=0o700)
    inventory = extract_lima(p / "artifacts/lima.tar.gz", p / "components/lima", deadline=deadline)
    check_deadline(deadline, "stage_after_extract")
    config["images"][0]["location"] = str(p / "artifacts/ubuntu.img")
    config["images"][0]["digest"] = "sha256:" + d.plan["artifacts"]["ubuntu.img"]["sha256"]
    rendered = p / "lima-rendered.yaml"
    rendered.write_text(yaml.safe_dump(config))
    rendered.chmod(0o600)
    check_deadline(deadline, "stage_rendered_config")
    bundle = p / "bundle.tar"
    with (
        _owned(os.fdopen(os.open(bundle, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")) as dst,
        _owned(tarfile.open(fileobj=dst, mode="w")) as t,
    ):
        entries = [("plan.json", p / "plan.json")]
        for group in ("inputs", "artifacts"):
            entries.extend(
                (group + "/" + n, p / group / n) for n in d.plan[group] if n not in {"lima.tar.gz", "ubuntu.img"}
            )
        for name, path in entries:
            check_deadline(deadline, "stage_bundle_entry")
            i = tarfile.TarInfo(name)
            i.size = path.stat().st_size
            i.mode = 0o600
            i.uid = i.gid = 0
            with _owned(path.open("rb")) as src:
                t.addfile(i, _Reader(src, deadline, "stage_bundle_copy"))
        check_deadline(deadline, "stage_bundle_payload_complete")
    check_deadline(deadline, "stage_bundle_closed")
    out = dict(
        control_binding=dict(dev=cs.st_dev, ino=cs.st_ino),
        limactl=inventory["bin/limactl"],
        inventory=inventory,
        bundle=pin(bundle, deadline=deadline),
        config=pin(rendered, deadline=deadline),
    )
    b = canonical(out)
    f = p / "stage-receipt.json"
    check_deadline(deadline, "stage_receipt")
    f.write_bytes(b)
    f.chmod(0o600)
    check_deadline(deadline, "stage_before_outputs")
    d.backend._event(d, "stage_outputs", "observed", out)
    check_deadline(deadline, "stage_outputs_complete")
    return out


def verify_home(d, *, deadline=None, rows=None):
    """Reopen the saved private HOME without following a replaced path; no mkdir."""
    from .preparation_bridge73 import control_root

    rows = d.backend._saved(d) if rows is None else rows
    saved = rows.get("command_home_created", {})
    if saved.get("state") != "observed":
        raise BackendError("preparation_HOME_binding_missing")
    value = saved["receipt"]
    root = control_root(d)
    home = root / "home"
    if value.get("path") != str(home):
        raise BackendError("preparation_HOME_foreign")
    handles = []
    primary = None
    try:
        check_deadline(deadline, "command_HOME_open")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        handles.append(fd)
        child = os.open("home", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        handles.append(child)
        for descriptor, binding in [(fd, value["control_binding"]), (child, value["binding"])]:
            st = os.fstat(descriptor)
            if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
                raise BackendError("preparation_HOME_foreign")
            if (st.st_dev, st.st_ino) != (binding["dev"], binding["ino"]):
                raise BackendError("preparation_HOME_replaced")
        linked = os.stat("home", dir_fd=fd, follow_symlinks=False)
        if (linked.st_dev, linked.st_ino) != (value["binding"]["dev"], value["binding"]["ino"]) or not stat.S_ISDIR(
            linked.st_mode
        ):
            raise BackendError("preparation_HOME_replaced")
        check_deadline(deadline, "command_HOME_verified")
        return str(home)
    except OSError as exc:
        primary = BackendError("preparation_HOME_unavailable")
        primary.errno = exc.errno
        raise primary from exc
    except BaseException as exc:
        primary = exc
        raise
    finally:
        errors = []
        for fd in reversed(handles):
            try:
                os.close(fd)
            except BaseException as exc:
                errors.append("HOME_close:" + type(exc).__name__)
        if errors:
            if primary is not None:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(errors)
            else:
                raise BackendError("preparation_HOME_close_unknown", unknown=True, cleanup_errors=errors)


def lima_template(plan):
    return dict(
        minimumLimaVersion="2.0.3",
        vmType="vz",
        arch="aarch64",
        os="Linux",
        base=[],
        images=[
            dict(
                location="PINNED_LOCAL_UBUNTU",
                arch="aarch64",
                digest="sha256:" + plan["artifacts"]["ubuntu.img"]["sha256"],
            )
        ],
        cpus=2,
        memory="2GiB",
        disk="16GiB",
        mounts=[],
        mountInotify=False,
        plain=True,
        containerd=dict(system=False, user=False),
        upgradePackages=False,
        provision=[],
        probes=[],
        rosetta=dict(enabled=False, binfmt=False),
        ssh=dict(loadDotSSHPubKeys=False, forwardAgent=False, forwardX11=False, overVsock=False),
        propagateProxyEnv=False,
        hostResolver=dict(enabled=False),
        networks=[],
        portForwards=[dict(guestIP="0.0.0.0", guestPortRange=[1, 65535], proto="any", ignore=True)],
        user=dict(name="splime73", uid=1000, home="/home/splime73"),
    )


# Executed ONLY in the separately granted own guest by explicit system Python.
# The archive digest is a trusted host-derived output, not an HTTP ready switch.
BOOTSTRAP = r"""
import sys,os,json,hashlib,tarfile,re
from pathlib import Path,PurePosixPath
g,pd,sha,size=sys.argv[1:];assert os.geteuid()==0 and re.fullmatch('[A-Za-z0-9-]{1,64}',g) and re.fullmatch('[a-f0-9]{64}',pd) and re.fullmatch('[a-f0-9]{64}',sha)
root=Path('/opt/splime-inputs')/g;root.mkdir(mode=0o700,parents=True,exist_ok=False)
(root/'receipts').mkdir(mode=0o700);(root/'intents').mkdir(mode=0o700)
(root/'intents/stage_guest').write_text(pd);os.chmod(root/'intents/stage_guest',0o600)
archive=root/'input.tar';h=hashlib.sha256();left=int(size);assert 0<left<512<<20
with archive.open('xb') as f:
 os.chmod(archive,0o600)
 while left:
  b=sys.stdin.buffer.read(min(1<<20,left));assert b;f.write(b);h.update(b);left-=len(b)
 f.flush();os.fsync(f.fileno())
assert h.hexdigest()==sha
seen=set()
with tarfile.open(archive,'r:') as t:
 for i in t:
  n=PurePosixPath(i.name);assert i.isfile() and not n.is_absolute() and '..'not in n.parts and str(n)not in seen and i.size<128<<20
  seen.add(str(n));out=root.joinpath(*n.parts);out.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
  with t.extractfile(i) as src,out.open('xb') as dst:
   os.chmod(out,0o600)
   while b:=src.read(1<<20):dst.write(b)
p=json.loads((root/'plan.json').read_text())
assert hashlib.sha256((root/'plan.json').read_bytes()).hexdigest()==pd
# Host pins plan and archive; each guest script independently verifies all pins.
r=dict(status='prepared',step='stage_guest',generation=g,plan_digest=pd,bundle_sha256=sha,bundle_bytes=int(size))
f=root/'receipts/stage_guest.json';f.write_text(json.dumps(r));os.chmod(f,0o600);print(json.dumps(r))
"""
