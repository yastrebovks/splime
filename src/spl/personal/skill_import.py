"""Local text profile. No archive handling, traversal, resource loading or templates."""
import hashlib
import os
from pathlib import Path
import re
import stat
import unicodedata

import yaml

from .local_python.service import PythonFailure


def invalid():
    raise PythonFailure("skill_format", 422, "Choose a local folder with a plain UTF-8 SKILL.md and flat text fields.")


def snapshot(folder):
    if type(folder) is not str or not folder.startswith("/") or len(folder) > 4096 or "\0" in folder:
        invalid()
    path = Path(folder)
    if ".." in path.parts or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", path.name) or len(path.name) > 64:
        invalid()
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        folder_fd = os.open("/", flags | os.O_DIRECTORY)
        try:
            for component in path.parts[1:]:
                child = os.open(component, flags | os.O_DIRECTORY, dir_fd=folder_fd)
                os.close(folder_fd)
                folder_fd = child
            fd = os.open("SKILL.md", flags | os.O_NONBLOCK, dir_fd=folder_fd)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(fd)
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > 65536:
                    invalid()
                data = stream.read(65537)
                after = os.fstat(fd)
                entry = os.stat("SKILL.md", dir_fd=folder_fd, follow_symlinks=False)
                if (len(data) != before.st_size or before.st_ctime_ns != after.st_ctime_ns
                        or not os.path.samestat(entry, before)):
                    invalid()
        finally:
            os.close(folder_fd)
    except (OSError, UnicodeError):
        invalid()
    return parse(data, path.name)


def parse(raw, folder):
    if len(raw) > 65536:
        invalid()
    try:
        source = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeError:
        invalid()
    if any(unicodedata.category(c) in ("Cf", "Cc") and c not in "\n\t" for c in source):
        invalid()
    head, delimiter, body = source[4:].partition("\n---\n")
    if not source.startswith("---\n") or not delimiter or len(head.encode()) > 4096 or not body.strip():
        invalid()
    permitted = {"name": 64, "description": 1024, "license": 500, "compatibility": 500, "allowed-tools": 500}
    fields = {}
    try:
        depth = 0
        for n, token in enumerate(yaml.scan(head, Loader=yaml.SafeLoader)):
            if n > 32 or token.id not in ("<stream start>", "<stream end>", "<block mapping start>",
                                           "<block end>", "?", ":", "<scalar>"):
                invalid()
            if token.id == "<block mapping start>":
                depth += 1
                if depth != 1:
                    invalid()
        node = yaml.compose(head, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        invalid()
    if not isinstance(node, yaml.MappingNode):
        invalid()
    for key, value in node.value:
        for item in (key, value):
            if not isinstance(item, yaml.ScalarNode) or item.tag != "tag:yaml.org,2002:str":
                invalid()
            if any(unicodedata.category(c) in ("Cf", "Cc", "Cs") and c != "\n" for c in item.value):
                invalid()
        k, v = key.value, value.value.strip()
        if k in fields or not v or len(v) > permitted.get(k, 0):
            invalid()
        fields[k] = v
    if fields.get("name") != folder or not fields.get("description"):
        invalid()
    requirements = sorted(set(fields) & {"compatibility", "allowed-tools"})
    if re.search(r"(?:\b(?:scripts|assets|references)/|https?://|<script\b|\]\((?:[./~]|\w+:))", body, re.I):
        requirements.append("external resources")
    elif "](" in body:
        requirements.append("unsupported link notation")
    return dict(profile=1, fields=fields, body=body.strip(), requirements=requirements,
                source_digest=hashlib.sha256(raw).hexdigest())
