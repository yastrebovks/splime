"""Addressed derived-copy removal only after independently proven owner end."""

import os
import stat
from .sandbox_adapter12 import BackendError

NAMES = (
    "components",
    "cache",
    "docker-client",
    "lima",
    "bundle.tar",
    "lima-rendered.yaml",
    "known_hosts",
    "docker.sock",
    "engine-control.sock",
    "artifacts",
    "inputs",
    "plan.json",
    "stage-receipt.json",
)


def remove_owned(prefix, *, already_intended=False, binding=None):
    fd = os.open(prefix, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    removed = []

    def walk(parent, name):
        s = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if s.st_uid != os.getuid() or stat.S_ISLNK(s.st_mode) or s.st_nlink != 1 and not stat.S_ISDIR(s.st_mode):
            raise BackendError("preparation_storage_foreign", unknown=True)
        if stat.S_ISDIR(s.st_mode):
            child = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
            try:
                for entry in os.listdir(child):
                    walk(child, entry)
            finally:
                os.close(child)
            os.rmdir(name, dir_fd=parent)
        elif stat.S_ISREG(s.st_mode) or stat.S_ISSOCK(s.st_mode):
            os.unlink(name, dir_fd=parent)
        else:
            raise BackendError("preparation_storage_foreign", unknown=True)

    try:
        st = os.fstat(fd)
        if binding is not None and (st.st_dev, st.st_ino) != (binding["dev"], binding["ino"]):
            raise BackendError("preparation_storage_replaced", unknown=True)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise BackendError("preparation_storage_foreign")
        # After an uncertain deletion do not blindly repeat rm. Require explicit
        # addressed absence, preserving any residue for independent recovery.
        if already_intended:
            if any(name in os.listdir(fd) for name in NAMES):
                raise BackendError("preparation_storage_removal_unknown", unknown=True)
        else:
            for name in NAMES:
                if name in os.listdir(fd):
                    walk(fd, name)
                    removed.append(name)
        os.fsync(fd)
        if any(name in os.listdir(fd) for name in NAMES):
            raise BackendError("preparation_storage_removal_unknown", unknown=True)
        return dict(prefix_device=st.st_dev, prefix_inode=st.st_ino, absent=list(NAMES), removed=removed)
    finally:
        os.close(fd)


def check_control(root, binding, *, already_intended=False):
    try:
        st = root.lstat()
    except FileNotFoundError:
        if already_intended or binding is None:
            return dict(absent=True, no_owned_creation=binding is None)
        raise BackendError("preparation_control_storage_unknown", unknown=True)
    if binding is None:
        raise BackendError("preparation_control_storage_unknown", unknown=True)
    if (
        stat.S_ISLNK(st.st_mode)
        or (st.st_dev, st.st_ino) != (binding["dev"], binding["ino"])
        or st.st_uid != os.getuid()
        or stat.S_IMODE(st.st_mode) != 0o700
    ):
        raise BackendError("preparation_control_storage_foreign", unknown=True)
    return dict(absent=False, device=st.st_dev, inode=st.st_ino)


def remove_control(root, binding, *, already_intended=False):
    view = check_control(root, binding, already_intended=already_intended)
    if view["absent"]:
        return view
    st = root.lstat()
    import shutil

    if already_intended and any(root.iterdir()):
        raise BackendError("preparation_control_storage_unknown", unknown=True)

    def check(p):
        s = p.lstat()
        if s.st_uid != os.getuid() or stat.S_ISLNK(s.st_mode):
            raise BackendError("preparation_control_storage_foreign", unknown=True)
        if p.is_dir():
            for f in p.iterdir():
                check(f)
        elif not (stat.S_ISREG(s.st_mode) or stat.S_ISSOCK(s.st_mode)):
            raise BackendError("preparation_control_storage_foreign", unknown=True)

    check(root)
    shutil.rmtree(root)
    return dict(absent=True, device=st.st_dev, inode=st.st_ino)
