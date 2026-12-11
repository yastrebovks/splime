"""Bounded prep85 derivative of accepted read-only guest observation81."""

from .qualification_read81 import REMOTE as _REMOTE

REMOTE = (
    _REMOTE.replace("r'prep(?:81[a-z0-9-]{1,32}|82[abc]|83[ab])'", "r'prep85[abc]'")
    .replace("load('config.json',16384)", "load('config.json',32768)")
    .replace("{'prep82a','prep82b','prep82c','prep83a','prep83b'}", "{'prep85a','prep85b','prep85c'}")
)


def command(d):
    return d.backend.ssh(d, ["sudo", "-n", "/usr/bin/python3", "-c", REMOTE, d.plan["generation"]])
