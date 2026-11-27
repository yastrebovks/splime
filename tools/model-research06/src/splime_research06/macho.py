"""Mach-O is read as inert bytes. Static graph is evidence, never a loader test."""

from __future__ import annotations

import posixpath
import struct
from typing import Any

from .archive import member_path
from .core import Clock, Limits, Refusal, require


def parse(data: bytes, full_size: int, limits: Limits, clock: Clock) -> dict[str, Any]:
    require(len(data) >= 32, "MACHO_TRUNCATED")
    require(data[:4] == b"\xcf\xfa\xed\xfe", "UNSUPPORTED_MACHO_LAYOUT", blocked=True)
    _, cpu, subtype, typ, count, size, flags, reserved = struct.unpack_from("<8I", data)
    require(cpu == 0x100000C and subtype == 0, "UNSUPPORTED_MACHO_ARCH", blocked=True)
    require(typ in (2, 6), "UNSUPPORTED_MACHO_TYPE", blocked=True)
    require(reserved == 0, "MACHO_RESERVED")
    require(
        count <= limits.commands and size <= limits.command_bytes and count <= size // 8,
        "MACHO_COMMAND_LIMIT",
    )
    require(size <= full_size - 32 and 32 + size <= len(data), "MACHO_COMMAND_BOUNDS")
    deps: list[dict[str, Any]] = []
    rpaths: list[str] = []
    platform: dict[str, Any] | None = None
    install_name = None
    main = False
    off = 32

    def span(offset: int, n: int) -> None:
        require(0 <= offset <= full_size and 0 <= n <= full_size - offset, "MACHO_FILE_BOUNDS")

    for _ in range(count):
        clock.check()
        require(off + 8 <= 32 + size, "MACHO_COMMAND_BOUNDS")
        cmd, n = struct.unpack_from("<II", data, off)
        require(n >= 8 and n % 8 == 0 and n <= 32 + size - off, "MACHO_COMMAND_BOUNDS")
        b = data[off : off + n]

        def string(minimum: int) -> str:
            require(len(b) >= minimum, "MACHO_STRING_OFFSET")
            s = struct.unpack_from("<I", b, 8)[0]
            require(minimum <= s < n, "MACHO_STRING_OFFSET")
            end = b.find(b"\0", s)
            require(s < end <= s + 1024, "MACHO_STRING_BOUNDS")
            require(not any(b[end:]), "MACHO_STRING_PADDING")
            try:
                v = b[s:end].decode("ascii")
            except UnicodeError as e:
                raise Refusal("MACHO_STRING_ENCODING") from e
            require(not any(ord(c) < 32 for c in v) and "\\" not in v, "MACHO_STRING_ENCODING")
            return v

        if cmd in (0xC, 0x80000018, 0x8000001F, 0x80000023, 0xD):
            name = string(24)
            if cmd == 0xD:
                require(install_name is None and typ == 6, "MACHO_INSTALL_NAME")
                install_name = name
            else:
                deps.append({"name": name, "command": cmd})
        elif cmd == 0x8000001C:
            rpaths.append(string(12))
        elif cmd == 0xE:
            deps.append({"name": string(12), "command": cmd})
        elif cmd == 0x32:
            require(n >= 24, "MACHO_BUILD_VERSION")
            plat, minimum, sdk, tools = struct.unpack_from("<4I", b, 8)
            require(plat == 1, "UNSUPPORTED_MACHO_PLATFORM", blocked=True)
            require(platform is None and tools <= 64 and n == 24 + tools * 8, "MACHO_BUILD_VERSION")
            platform = {"os": "macOS", "platform": plat, "minos_encoded": minimum, "sdk_encoded": sdk}
        elif cmd == 0x80000028:
            require(n == 24 and not main and typ == 2, "MACHO_MAIN")
            entry, stack = struct.unpack_from("<QQ", b, 8)
            span(entry, 1)
            main = True
        elif cmd == 0x19:
            require(n >= 72, "MACHO_SEGMENT")
            vmaddr, vmsize = struct.unpack_from("<QQ", b, 24)
            fileoff, filesize = struct.unpack_from("<QQ", b, 40)
            segment_flags = struct.unpack_from("<I", b, 68)[0]
            require(segment_flags == 0, "UNSUPPORTED_MACHO_SEGMENT_FLAGS", blocked=True)
            require(vmsize <= 2**64 - 1 - vmaddr and filesize <= vmsize, "MACHO_VM_BOUNDS")
            sections = struct.unpack_from("<I", b, 64)[0]
            require(sections <= 64 and n == 72 + sections * 80, "MACHO_SECTION_LIMIT")
            span(fileoff, filesize)
            for i in range(sections):
                clock.check()
                p = 72 + i * 80
                addr, ss, so, align, reloff, nreloc = struct.unpack_from("<QQIIII", b, p + 32)
                sf = struct.unpack_from("<I", b, p + 64)[0] & 255
                require(align <= 31, "MACHO_ALIGNMENT")
                require(b[p + 16 : p + 32] == b[8:24], "MACHO_SECTION_SEGMENT_NAME")
                require(
                    vmaddr <= addr <= vmaddr + vmsize and ss <= vmaddr + vmsize - addr,
                    "MACHO_SECTION_VM_BOUNDS",
                )
                require(addr % (1 << align) == 0, "MACHO_ALIGNMENT")
                require(sf in (0, 1, 12, 18), "UNSUPPORTED_MACHO_SECTION_TYPE", blocked=True)
                if sf == 0:
                    span(so, ss)
                    require(
                        fileoff <= so <= fileoff + filesize and ss <= fileoff + filesize - so,
                        "MACHO_SECTION_SEGMENT_BOUNDS",
                    )
                    require(so % (1 << align) == 0, "MACHO_ALIGNMENT")
                    require(addr - vmaddr == so - fileoff, "UNSUPPORTED_MACHO_SECTION_MAPPING", blocked=True)
                # section_64 specifies a file offset and count of relocation_info
                # records (two uint32 words, 8 bytes). Check arithmetic/spans from
                # metadata only; decoding relocation semantics is unsupported.
                if nreloc:
                    span(reloff, nreloc * 8)
                    require(reloff % 4 == 0, "MACHO_RELOCATION_ALIGNMENT")
                    raise Refusal("UNSUPPORTED_MACHO_RELOCATIONS", blocked=True)
        elif cmd in (0x1B, 0x2A):
            require(n == (24 if cmd == 0x1B else 16), "MACHO_COMMAND_SIZE")
        elif cmd in (0x1D, 0x26, 0x29, 0x80000033, 0x80000034):
            require(n == 16, "MACHO_COMMAND_SIZE")
            span(*struct.unpack_from("<II", b, 8))
        else:
            raise Refusal("UNSUPPORTED_MACHO_COMMAND", str(cmd), blocked=True)
        off += n
    require(off == 32 + size, "MACHO_COMMAND_SUM")
    return {
        "architecture": "arm64",
        "file_type": "executable" if typ == 2 else "shared_library",
        "flags": flags,
        "platform": platform,
        "dependencies": deps,
        "rpaths": rpaths,
        "install_name": install_name,
        "main_observed": main,
        "unknown": ["dynamic_loads", "runtime_resources", "loader_and_signature_applicability"],
        "blockers": ([] if platform else ["PLATFORM_NOT_OBSERVED"])
        + (["ENTRY_NOT_OBSERVED"] if typ == 2 and not main else []),
    }


SYSTEM = ("/usr/lib/", "/System/Library/Frameworks/")


def closure(objects: dict[str, dict[str, Any]], entry: str, clock: Clock) -> dict[str, Any]:
    require(
        entry in objects and objects[entry]["file_type"] == "executable", "ENTRY_NOT_EXECUTABLE", blocked=True
    )
    edges: list[dict[str, Any]] = []
    pending, seen = [entry], set()
    blockers: list[str] = []
    while pending:
        clock.check()
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        obj = objects[path]
        blockers.extend(obj["blockers"])

        def expand(name: str) -> str | None:
            if name.startswith("@loader_path/"):
                v = posixpath.join(posixpath.dirname(path), name[len("@loader_path/") :])
            elif name.startswith("@executable_path/"):
                v = posixpath.join(posixpath.dirname(entry), name[len("@executable_path/") :])
            else:
                return None
            v = posixpath.normpath(v)
            try:
                return member_path(v)
            except Refusal:
                return None

        for dep in obj["dependencies"]:
            clock.check()
            require(len(edges) < 4096, "DEPENDENCY_GRAPH_LIMIT")
            name = dep["name"]
            edge: dict[str, Any] = {
                "from": path,
                "name": name,
                "target": None,
                "classification": "unresolved",
            }
            if any(name.startswith(s) for s in SYSTEM) and posixpath.normpath(name) == name:
                edge["classification"] = "system_policy_assumed"
            else:
                candidates = []
                if name.startswith("@rpath/"):
                    for rp in obj["rpaths"]:
                        r = expand(rp + "/" + name[len("@rpath/") :])
                        if r in objects and r not in candidates:
                            candidates.append(r)
                else:
                    r = expand(name)
                    if r in objects:
                        candidates.append(r)
                if len(candidates) == 1 and objects[candidates[0]]["file_type"] == "shared_library":
                    edge.update(target=candidates[0], classification="packaged")
                    pending.append(candidates[0])
                else:
                    blockers.append(
                        "AMBIGUOUS_DEPENDENCY" if len(candidates) > 1 else "UNRESOLVED_DEPENDENCY"
                    )
            edges.append(edge)
    return {
        "entry": entry,
        "visited": sorted(seen),
        "edges": edges,
        "system_policy": list(SYSTEM),
        "static_closure": "BLOCKED" if blockers else "OBSERVED",
        "blockers": sorted(set(blockers)),
        "unknown": [
            "inherited_rpath_stack_not_inferred",
            "system_libraries_not_read_or_verified",
            "dlopen_and_resources_not_proven",
        ],
        "runtime_test": "NOT_RUN",
    }
