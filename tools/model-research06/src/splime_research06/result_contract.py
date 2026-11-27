"""Document-only v1 invariants; no payload reads, authenticity or admission claims."""

from __future__ import annotations

from typing import Any

from .archive import member_path
from .core import Refusal, encoded, require
from .gguf import SCALARS, WIDTHS, TENSOR_LAYOUTS
from .macho import closure
from .core import Clock


COMMON = {
    "input_consumed_bytes",
    "output_written_bytes",
    "previous_jobs_retained_logical_bytes",
    "previous_jobs_retained_allocated_bytes",
    "retained_manifest_bytes",
    "parser_steps",
}
RETAINED = {"retained_logical_bytes", "retained_allocated_bytes"}
PARTIAL = {"partial_logical_bytes_before_cleanup", "partial_allocated_bytes_before_cleanup"}


def text_boundary(d: dict[str, Any]) -> None:
    """Bounded document walk before schema/semantic operations encode strings.

    Called only after canonical JSON size/encoding checks (including cycles).
    JSON escapes are syntax, not permission to use non-scalar Unicode. A valid
    escaped surrogate pair becomes one scalar in load_json; lone code units in
    direct Python strings are refused without normalizing the supplied report.
    """
    pending: list[tuple[Any, int]] = [(d, 0)]
    nodes = 0
    while pending:
        value, depth = pending.pop()
        nodes += 1
        require(nodes <= 262144 and depth <= 32, "RESULT_COMPLEXITY")
        if isinstance(value, str):
            try:
                value.encode("utf-8", "strict")
            except UnicodeEncodeError as e:
                raise Refusal("RESULT_UNICODE") from e
        elif isinstance(value, dict):
            for key, child in value.items():
                pending.append((key, depth + 1))
                pending.append((child, depth + 1))
        elif isinstance(value, (list, tuple)):
            pending.extend((child, depth + 1) for child in value)


def emitted_bound(d: dict[str, Any]) -> None:
    m, b = d["metrics"], d["bounds"]
    emitted, cap = m["decompressed_emitted_bytes"], b["expanded"] + b["tar_overhead"]
    require(m["output_written_bytes"] <= emitted, "RESULT_EMITTED_ACCOUNTING")
    if emitted <= cap:
        return
    # Old readers could start at emitted==cap, then emit <=chunk. Preserve their
    # truthful bounded diagnostic, never as an observation or limit-compliance
    # proof. New readers precheck; they cannot use this historical exception.
    require(
        d["parser_version"] in ("0.1.0", "0.1.1")
        and d["status"] == "FAILED"
        and bool(d["failures"])
        and d["failures"][0] == {"code": "EMITTED_LIMIT", "detail": "", "blocked": False}
        and not d["hash_scope"]
        and cap < emitted <= cap + b["chunk"]
        and 0 < m["input_consumed_bytes"] <= min(b["archive_bytes"], d["input"]["full_bytes"])
        and m["parser_steps"] > 0
        and m.get("partial_logical_bytes_before_cleanup", 0) <= m["output_written_bytes"]
        and m.get("retained_logical_bytes", 0) <= m["output_written_bytes"],
        "RESULT_EMITTED_BOUND",
    )


def semantics(d: dict[str, Any]) -> None:
    o, h, m, b, inp = (d[k] for k in ("observations", "hash_scope", "metrics", "bounds", "input"))
    archive = d["kind"] == "archive"
    allowed = COMMON | RETAINED | PARTIAL | ({"decompressed_emitted_bytes"} if archive else set())
    require(COMMON <= set(m) <= allowed, "RESULT_METRIC_FIELDS")
    require(bool(RETAINED & set(m)) == (RETAINED <= set(m)), "RESULT_RETAINED_PAIR")
    require(bool(PARTIAL & set(m)) == (PARTIAL <= set(m)), "RESULT_PARTIAL_PAIR")
    require(
        m["output_written_bytes"] <= b["expanded"] if archive else m["output_written_bytes"] == 0,
        "RESULT_WRITTEN_BOUND",
    )
    # A failed bounded EOF probe may consume one byte beyond the declared input.
    require(
        m["input_consumed_bytes"] <= (b["archive_bytes"] if archive else b["prefix"]) + 1,
        "RESULT_CONSUMED_BOUND",
    )
    if "decompressed_emitted_bytes" in m:
        emitted_bound(d)
    if RETAINED <= set(m):
        require(
            m["retained_logical_bytes"]
            <= m["output_written_bytes"] + (b["manifest"] if d["failures"] else 0),
            "RESULT_RETENTION",
        )
    if PARTIAL <= set(m):
        # A publication failure may include a temporary manifest in the measured
        # partial footprint. Its size is bounded separately from extracted data.
        require(
            m["partial_logical_bytes_before_cleanup"] <= m["output_written_bytes"] + b["manifest"],
            "RESULT_PARTIAL_BOUND",
        )
    response = inp["response"]
    if h:
        if archive:
            require(
                set(h) == {"observed_sha256", "scope", "full_file_integrity"}
                and h["scope"] == "full-distribution"
                and h["observed_sha256"] == inp["full_sha256"]
                and m["input_consumed_bytes"] == inp["full_bytes"]
                and response["status"] == 200
                and response["requested_range"] is None
                and response["content_range"] is None,
                "RESULT_ARCHIVE_IDENTITY",
            )
        else:
            n = m["input_consumed_bytes"]
            require(
                set(h) == {"observed_sha256", "scope", "trusted_full_sha256", "full_file_integrity"}
                and 0 < n <= min(inp["full_bytes"], b["prefix"])
                and response["status"] == 206
                and response["requested_range"] == h["scope"] == f"bytes=0-{n - 1}"
                and response["content_range"] == f"bytes 0-{n - 1}/{inp['full_bytes']}"
                and h["trusted_full_sha256"] == inp["full_sha256"],
                "RESULT_PREFIX_IDENTITY",
            )
    if d["failures"]:
        require(
            d["status"] == ("BLOCKED" if d["failures"][0]["blocked"] else "FAILED")
            and d["published_job"] is None
            and not o
            and not d["known"]
            and m["retained_manifest_bytes"] == 0,
            "RESULT_FAILURE_STATE",
        )
        unknown = any(x.startswith("OWNED_CLEANUP_REQUIRES_REVIEW:job-") for x in d["blockers"])
        require(
            unknown
            or RETAINED <= set(m)
            and m["retained_logical_bytes"] == m["retained_allocated_bytes"] == 0,
            "RESULT_CLEANUP_STATE",
        )
        return
    require(
        d["status"] in ("OBSERVED", "BLOCKED")
        and bool(o)
        and bool(h)
        and type(d["published_job"]) is str
        and RETAINED <= set(m)
        and not PARTIAL & set(m),
        "RESULT_PUBLICATION_STATE",
    )
    require((d["status"] == "BLOCKED") == bool(d["blockers"]), "RESULT_BLOCKER_STATE")
    require(m["retained_manifest_bytes"] == len(encoded(d)), "RESULT_MANIFEST_ACCOUNTING")
    if archive:
        archive_semantics(d)
    else:
        gguf_semantics(d)


def archive_semantics(d: dict[str, Any]) -> None:
    o, m, b = (d[k] for k in ("observations", "metrics", "bounds"))
    require("members" in o and "metadata" not in o, "RESULT_KIND")
    require(
        d["known"] == ["distribution_digest_matches_declared_pin", "exact_inert_member_digests"]
        and d["unknown"] == ["dynamic_loads", "runtime_resources", "runtime_self_test", "quality"],
        "RESULT_SCOPE_FACTS",
    )
    require(len(o["members"]) <= b["members"], "RESULT_MEMBER_BOUND")
    paths: dict[str, str] = {}
    spellings: dict[str, str] = {}
    files: set[str] = set()
    total = 0
    for i, row in enumerate(o["members"]):
        path = member_path(row["path"])
        require(path.casefold() not in paths and row["bytes"] <= b["member_bytes"], "RESULT_MEMBER_IDENTITY")
        for j in range(1, len(path.split("/")) + 1):
            spelled = "/".join(path.split("/")[:j])
            require(spellings.get(spelled.casefold(), spelled) == spelled, "RESULT_MEMBER_COLLISION")
            spellings[spelled.casefold()] = spelled
        for prior, kind in paths.items():
            require(
                not path.casefold().startswith(prior + "/") or kind == "directory", "RESULT_MEMBER_COLLISION"
            )
            require(
                row["kind"] == "directory" or not prior.startswith(path.casefold() + "/"),
                "RESULT_MEMBER_COLLISION",
            )
        paths[path.casefold()] = row["kind"]
        if row["kind"] == "file":
            require(
                row["object"] == f"member-{i:04d}"
                and row["sha256"] is not None
                and row["permissions"] == "0600",
                "RESULT_MEMBER_OBJECT",
            )
            files.add(path)
            total += row["bytes"]
        else:
            require(
                row["bytes"] == 0
                and row["sha256"] is row["object"] is None
                and row["permissions"] == "logical-only",
                "RESULT_DIRECTORY_OBJECT",
            )
    require(
        total == o["expanded_bytes"] == m["output_written_bytes"] == m["retained_logical_bytes"]
        and total <= b["expanded"],
        "RESULT_EXPANDED_ACCOUNTING",
    )
    require(
        o["compressed_bytes"] == m["input_consumed_bytes"] == d["input"]["full_bytes"]
        and o["compressed_bytes"] <= b["archive_bytes"]
        and o["archive_sha256"] == d["hash_scope"]["observed_sha256"],
        "RESULT_ARCHIVE_ACCOUNTING",
    )
    require(
        o["tar_emitted_bytes"] == m.get("decompressed_emitted_bytes")
        and o["tar_emitted_bytes"] == total + o["tar_overhead_bytes"]
        and o["tar_overhead_bytes"] <= b["tar_overhead"]
        and o["tar_emitted_bytes"] % 512 == 0,
        "RESULT_TAR_ACCOUNTING",
    )
    binaries = o["mach_o"]
    require(
        set(binaries) <= files and len(encoded(binaries)) <= b["manifest"] + 512 * 244, "RESULT_BINARY_BOUND"
    )
    require(sum(len(encoded(x)) for x in binaries.values()) <= b["manifest"], "RESULT_BINARY_BOUND")
    for obj in binaries.values():
        require(
            obj["blockers"]
            == ([] if obj["platform"] else ["PLATFORM_NOT_OBSERVED"])
            + (
                ["ENTRY_NOT_OBSERVED"]
                if obj["file_type"] == "executable" and not obj["main_observed"]
                else []
            ),
            "RESULT_BINARY_BLOCKERS",
        )
        require(
            obj["unknown"] == ["dynamic_loads", "runtime_resources", "loader_and_signature_applicability"]
            and (obj["file_type"] != "shared_library" or not obj["main_observed"])
            and (obj["file_type"] != "executable" or obj["install_name"] is None),
            "RESULT_BINARY_SCOPE",
        )
        require(
            all(x["command"] in (12, 0x80000018, 0x8000001F, 0x80000023, 14) for x in obj["dependencies"]),
            "RESULT_DEPENDENCY_COMMAND",
        )
        require(len(obj["dependencies"]) + len(obj["rpaths"]) <= b["commands"], "RESULT_COMMAND_BOUND")
    if "dependency_closure" in o:
        c = o["dependency_closure"]
        require(len(c["edges"]) <= d["fixed_bounds"]["dependency_edges"], "RESULT_GRAPH_BOUND")
        # Reconstruct the bounded graph from the document's exact dependencies.
        # Never inspect system libraries, inherited search paths or any payload.
        expected = closure(binaries, c["entry"], Clock(b["seconds"]))
        require(c == expected and d["blockers"] == c["blockers"], "RESULT_GRAPH")
    else:
        require(d["blockers"] == ["EXECUTABLE_ENTRY_NOT_SELECTED"], "RESULT_ENTRY_STATE")


def gguf_semantics(d: dict[str, Any]) -> None:
    o, m, b = (d[k] for k in ("observations", "metrics", "bounds"))
    require("metadata" in o and "members" not in o, "RESULT_KIND")
    require(
        d["known"] == ["prefix_bytes_digest", "supported_metadata_layout"]
        and d["unknown"] == o["unknown"]
        and d["blockers"] == o["blockers"],
        "RESULT_SCOPE_FACTS",
    )
    require(
        o["unknown"]
        == ["tensor_content_integrity", "runtime_supported_settings", "quality_and_capabilities"],
        "RESULT_GGUF_SCOPE",
    )
    n, header, base = m["input_consumed_bytes"], o["header_metadata_bytes"], o["data_base"]
    alignment = o["alignment"]
    require(1 <= alignment <= 4096 and alignment & (alignment - 1) == 0, "RESULT_ALIGNMENT")
    require(
        24 <= header <= n
        and base <= d["input"]["full_bytes"]
        and base == ((header + alignment - 1) // alignment * alignment if o["tensor_descriptors"] else header)
        and o["prefix_bytes_at_or_after_data_base"] == max(0, n - base)
        and m["retained_logical_bytes"] == m["retained_allocated_bytes"] == 0,
        "RESULT_PREFIX_ACCOUNTING",
    )
    metadata = o["metadata"]
    require(
        len(metadata) <= b["metadata"] and len(o["tensor_descriptors"]) <= b["tensors"],
        "RESULT_GGUF_COUNT_BOUND",
    )
    spans = []
    for key, row in metadata.items():
        require(0 < len(key.encode()) <= b["key"] and all(32 < ord(c) < 127 for c in key), "RESULT_KEY_BOUND")
        start, size, typ = row["offset"], row["bytes"], row["type"]
        require(24 <= start <= header and 0 < size <= header - start, "RESULT_METADATA_SPAN")
        spans.append((start, start + size, len(key.encode())))
        if typ == 9:
            require(
                row["value"] is None
                and row["element_type"] in WIDTHS
                and type(row["array_count"]) is int
                and row["array_count"] <= b["array"]
                and 12 + row["array_count"] * WIDTHS[row["element_type"]] <= size,
                "RESULT_ARRAY_BOUND",
            )
            if row["element_type"] == 8:
                require(size <= 12 + row["array_count"] * (8 + b["string"]), "RESULT_ARRAY_BOUND")
            else:
                require(size == 12 + row["array_count"] * WIDTHS[row["element_type"]], "RESULT_ARRAY_BOUND")
        else:
            require(
                row["array_count"] is row["element_type"] is None and typ in {*SCALARS, 8},
                "RESULT_METADATA_TYPE",
            )
            v = row["value"]
            if typ == 8:
                require(
                    8 <= size <= 8 + b["string"]
                    and (
                        v is None
                        and size > 1032
                        or type(v) is str
                        and len(v.encode()) == size - 8
                        and "\0" not in v
                    ),
                    "RESULT_STRING_BOUND",
                )
            else:
                require(size == WIDTHS[typ] and type(v) in (int, float, bool), "RESULT_SCALAR_TYPE")
                if typ == 7:
                    require(type(v) is bool, "RESULT_SCALAR_TYPE")
                elif typ in (6, 12):
                    require(type(v) in (float, int), "RESULT_SCALAR_TYPE")
                elif typ not in (6, 12):
                    width = WIDTHS[typ] * 8
                    signed = typ in (1, 3, 5, 11)
                    require(
                        type(v) is int
                        and (-(2 ** (width - 1)) <= v < 2 ** (width - 1) if signed else 0 <= v < 2**width),
                        "RESULT_SCALAR_RANGE",
                    )
    previous = 24
    for start, end, key_bytes in sorted(spans):
        require(start == previous + 8 + key_bytes + 4, "RESULT_METADATA_OFFSETS")
        previous = end
    tensor_headers_min = sum(32 + len(t["name"].encode()) for t in o["tensor_descriptors"])
    require(
        previous + tensor_headers_min
        <= header
        <= previous + tensor_headers_min + 24 * len(o["tensor_descriptors"])
        and (header - previous - tensor_headers_min) % 8 == 0,
        "RESULT_HEADER_ACCOUNTING",
    )
    arch = o["architecture"]
    require(
        o["context_key"] == arch + ".context_length"
        and metadata.get("general.architecture", {}).get("value") == arch
        and metadata["general.architecture"]["type"] == 8,
        "RESULT_ARCHITECTURE",
    )
    context = metadata.get(o["context_key"])
    require(
        o["context_observed"] == (context["value"] if context else None)
        and (
            context is None or context["type"] == 4 and type(context["value"]) is int and context["value"] > 0
        ),
        "RESULT_CONTEXT",
    )
    require(alignment == metadata.get("general.alignment", {}).get("value", 32), "RESULT_ALIGNMENT")
    if "general.alignment" in metadata:
        require(metadata["general.alignment"]["type"] == 4, "RESULT_ALIGNMENT")
    for key in ("tokenizer.chat_template", "tokenizer.ggml.model"):
        require(key not in metadata or metadata[key]["type"] == 8, "RESULT_TOKENIZER_TYPE")
    require(
        "tokenizer.ggml.tokens" not in metadata
        or metadata["tokenizer.ggml.tokens"]["type"] == 9
        and metadata["tokenizer.ggml.tokens"]["element_type"] == 8,
        "RESULT_TOKENIZER_TYPE",
    )
    require(
        o["blockers"]
        == [
            k + "_NOT_OBSERVED"
            for k in (arch + ".context_length", "tokenizer.ggml.tokens", "tokenizer.chat_template")
            if k not in metadata
        ],
        "RESULT_GGUF_BLOCKERS",
    )
    previous, names = 0, set()
    for tensor in sorted(o["tensor_descriptors"], key=lambda t: t["relative_offset"]):
        name, off, size = tensor["name"], tensor["relative_offset"], tensor["bytes"]
        _, width = TENSOR_LAYOUTS[tensor["type"]]
        require(
            0 < len(name.encode()) <= b["key"] and "\0" not in name and name not in names,
            "RESULT_TENSOR_NAME",
        )
        names.add(name)
        require(
            off % alignment == 0
            and off >= previous
            and 0 < size
            and size % width == 0
            and off <= d["input"]["full_bytes"] - base
            and size <= d["input"]["full_bytes"] - base - off,
            "RESULT_TENSOR_SPAN",
        )
        previous = off + size
