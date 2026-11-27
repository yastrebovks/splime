"""GGUF v3 prefix inspection. No tensor allocation, runtime import or automatic range expansion."""

from __future__ import annotations

from typing import Any

from .core import Clock, Cursor, Limits, digest, require

SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "B", 10: "Q", 11: "q", 12: "d"}
WIDTHS = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 8: 8, 10: 8, 11: 8, 12: 8}
# ggml.h enum + ggml-common.h block structs, pinned b12063 source commit.
# (elements per block, encoded bytes per block); no tensor values are decoded.
TENSOR_LAYOUTS = {0: (1, 4), 1: (1, 2), 8: (32, 34), 12: (256, 144), 13: (256, 176), 14: (256, 210)}


def parse(data: bytes, full_size: int, limits: Limits, clock: Clock) -> dict[str, Any]:
    require(len(data) <= limits.prefix and len(data) <= full_size, "PREFIX_LIMIT")
    c = Cursor(data, limits, clock)
    require(bytes(c.take(4)) == b"GGUF", "GGUF_MAGIC")
    require(c.num("I") == 3, "UNSUPPORTED_GGUF_VERSION", blocked=True)
    tensors, count = c.num("Q"), c.num("Q")
    require(tensors <= limits.tensors and count <= limits.metadata, "GGUF_COUNT_LIMIT")
    # At least a key length, nonempty key, type and one value byte per metadata item.
    require(count <= (len(data) - c.i) // 14, "INCOMPLETE_PREFIX", blocked=True)
    metadata: dict[str, Any] = {}
    values: dict[str, Any] = {}
    types: dict[str, int] = {}

    def scalar(typ: int) -> Any:
        if typ == 8:
            return c.string(limits.string)
        require(typ in SCALARS, "UNSUPPORTED_GGUF_VALUE_TYPE", blocked=True)
        v = c.num(SCALARS[typ])
        require(typ != 7 or v in (0, 1), "INVALID_BOOL")
        return bool(v) if typ == 7 else v

    for _ in range(count):
        key = c.string(limits.key)
        require(bool(key) and key not in metadata, "DUPLICATE_GGUF_KEY")
        require(all(32 < ord(x) < 127 for x in key), "GGUF_KEY_ENCODING")
        typ = c.num("I")
        types[key] = typ
        start = c.i
        value: Any = None
        elements = None
        element_type = None
        if typ == 9:
            element_type, elements = c.num("I"), c.num("Q")
            require(element_type in WIDTHS and element_type != 9, "UNSUPPORTED_GGUF_ARRAY", blocked=True)
            require(elements <= limits.array, "ARRAY_LIMIT")
            require(elements <= (len(data) - c.i) // WIDTHS[element_type], "INCOMPLETE_PREFIX", blocked=True)
            for _j in range(elements):
                scalar(element_type)  # bounded validation; elements are not retained.
        else:
            value = scalar(typ)
        # Keep a bounded display value; digest always covers on-disk encoded VALUE, including lengths/types.
        display = value if not isinstance(value, str) or len(value) <= 1024 else None
        metadata[key] = {
            "type": typ,
            "value": display,
            "representation": "embedded-gguf-encoded-value",
            "coverage": "complete-value",
            "offset": start,
            "bytes": c.i - start,
            "sha256": digest(memoryview(data)[start : c.i]),
            "array_count": elements,
            "element_type": element_type,
            "external_file": False,
        }
        values[key] = value if display is not None else None
    arch = values.get("general.architecture")
    require(
        type(arch) is str and types.get("general.architecture") == 8,
        "ARCHITECTURE_NOT_OBSERVED",
        blocked=True,
    )
    arch = str(arch)
    require(arch in ("qwen2", "llama"), "UNSUPPORTED_GGUF_ARCHITECTURE", blocked=True)
    for key, typ in types.items():
        if key == "general.alignment" or key == arch + ".context_length":
            require(typ == 4 and type(values[key]) is int and values[key] > 0, "MANDATORY_GGUF_TYPE")
        if key in ("tokenizer.chat_template", "tokenizer.ggml.model"):
            require(typ == 8, "MANDATORY_GGUF_TYPE")
        if key == "tokenizer.ggml.tokens":
            require(typ == 9 and metadata[key]["element_type"] == 8, "MANDATORY_GGUF_TYPE")
    alignment = values.get("general.alignment", 32)
    require(
        type(alignment) is int and 1 <= alignment <= 4096 and alignment & (alignment - 1) == 0,
        "GGUF_ALIGNMENT",
    )
    require(tensors <= (len(data) - c.i) // 32, "INCOMPLETE_PREFIX", blocked=True)
    spans: list[dict[str, Any]] = []
    names = set()
    for _ in range(tensors):
        name = c.string(limits.key)
        require(bool(name) and name not in names, "DUPLICATE_TENSOR")
        names.add(name)
        ndim = c.num("I")
        require(1 <= ndim <= 4, "TENSOR_DIMENSION_LIMIT")
        elements = 1
        first_dimension = 0
        for j in range(ndim):
            dim = c.num("Q")
            require(0 < dim <= (2**63 - 1) // elements, "TENSOR_OVERFLOW")
            elements *= dim
            if j == 0:
                first_dimension = dim
        typ, offset = c.num("I"), c.num("Q")
        require(typ in TENSOR_LAYOUTS, "UNSUPPORTED_TENSOR_TYPE", blocked=True)
        block, width = TENSOR_LAYOUTS[typ]
        require(first_dimension % block == 0, "TENSOR_BLOCK_ALIGNMENT")
        require(elements // block <= (2**63 - 1) // width, "TENSOR_OVERFLOW")
        require(offset % alignment == 0, "TENSOR_ALIGNMENT")
        spans.append(
            {"name": name, "type": typ, "relative_offset": offset, "bytes": elements // block * width}
        )
    base = ((c.i + alignment - 1) // alignment) * alignment if tensors else c.i
    require(base <= full_size, "TENSOR_FILE_BOUNDS")
    # Offsets may refer beyond prefix, but only sizes/ranges, never tensor contents, are checked.
    previous_end = 0
    for t in sorted(spans, key=lambda s: s["relative_offset"]):
        offset, size = t["relative_offset"], t["bytes"]
        require(
            offset >= previous_end and offset <= full_size - base and size <= full_size - base - offset,
            "TENSOR_FILE_BOUNDS",
        )
        previous_end = offset + size
    return {
        "format": "GGUF",
        "version": 3,
        "endianness": "little",
        "metadata": metadata,
        "architecture": arch,
        "context_key": arch + ".context_length",
        "context_observed": values.get(arch + ".context_length"),
        "alignment": alignment,
        "tensor_descriptors": spans,
        "data_base": base,
        "header_metadata_bytes": c.i,
        "additional_tensor_read_bytes": 0,
        "prefix_bytes_at_or_after_data_base": max(0, len(data) - base),
        "full_file_integrity": "NOT_VERIFIED",
        "unknown": ["tensor_content_integrity", "runtime_supported_settings", "quality_and_capabilities"],
        "blockers": [
            k + "_NOT_OBSERVED"
            for k in (arch + ".context_length", "tokenizer.ggml.tokens", "tokenizer.chat_template")
            if k not in metadata
        ],
    }
