"""Exact prep85 derivative of accepted read-only descriptor END predicate81."""

from .qualification_end81 import REMOTE as _REMOTE

REMOTE = _REMOTE.replace(
    "{'prep81e','prep81f','prep81g','prep82a','prep82b','prep82c','prep83a','prep83b'}",
    "{'prep85a','prep85b','prep85c'}",
)


def command(d):
    return d.backend.ssh(d, ["sudo", "-n", "/usr/bin/python3", "-c", REMOTE, d.plan["generation"]])
