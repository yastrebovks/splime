"""Local inspection API. A successful manifest is never a production profile or executable."""

from __future__ import annotations

import os
import stat
import struct
import json
from importlib.resources import files
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from jsonschema import Draft202012Validator

from . import archive, gguf, macho
from .core import Clock, Limits, Refusal, digest, encoded, identity, read_regular, require
from .workspace import Workspace, failure_dict
from .fd_lifecycle import append_cleanup
from .result_contract import semantics, text_boundary


def validate_result(d: dict[str, Any]) -> None:
    try:
        size = len(encoded(d))
    except (TypeError, ValueError, RecursionError) as e:
        raise Refusal("RESULT_ENCODING") from e
    require(size <= 1048576, "RESULT_SIZE_LIMIT")
    text_boundary(d)
    schema = json.loads(files("splime_research06").joinpath("result-v1.schema.json").read_text())
    error = next(Draft202012Validator(schema).iter_errors(d), None)
    require(error is None, "RESULT_SCHEMA")
    require(
        set(d)
        == {
            "format_version",
            "parser_version",
            "recipe_version",
            "kind",
            "status",
            "input",
            "bounds",
            "fixed_bounds",
            "observations",
            "hash_scope",
            "metrics",
            "failures",
            "known",
            "unknown",
            "blockers",
            "runtime_qualified",
            "profile_complete",
            "production_payload_budget",
            "published_job",
        },
        "RESULT_FIELDS",
    )
    require(
        d["format_version"] == "splime-research06/1"
        and d["parser_version"] in ("0.1.0", "0.1.1", "0.1.2", "0.1.3")
        and d["recipe_version"] == 1,
        "UNSUPPORTED_RESULT_VERSION",
    )
    require(
        d["kind"] in ("archive", "gguf") and d["status"] in ("OBSERVED", "BLOCKED", "FAILED"), "RESULT_STATUS"
    )
    identity(d["input"])
    Limits(**d["bounds"])
    require(
        d["runtime_qualified"] is False
        and d["profile_complete"] is False
        and type(d["production_payload_budget"]) is int
        and d["production_payload_budget"] == 0,
        "RESULT_QUALIFICATION",
    )
    require(
        type(d["metrics"]) is dict and all(type(n) is int and n >= 0 for n in d["metrics"].values()),
        "RESULT_METRICS",
    )
    require(all(type(d[k]) is list for k in ("failures", "known", "unknown", "blockers")), "RESULT_LIST")
    for f in d["failures"]:
        require(
            type(f) is dict
            and set(f) == {"code", "detail", "blocked"}
            and type(f["blocked"]) is bool
            and type(f["code"]) is str
            and type(f["detail"]) is str,
            "RESULT_FAILURE",
        )
    require(d["status"] != "OBSERVED" or not d["failures"], "RESULT_FAILURE_STATE")
    require(type(d["observations"]) is dict and type(d["hash_scope"]) is dict, "RESULT_OBSERVATIONS")
    require(d["published_job"] is None or size <= d["bounds"]["manifest"], "RESULT_SIZE_LIMIT")
    semantics(d)


def run(
    kind: str,
    source: Path,
    provenance: dict[str, Any],
    parent: Path,
    *,
    limits: Limits = Limits(),
    entry: str | None = None,
    cancel: Callable[[], bool] = lambda: False,
    input_binding: dict[str, Any] | None = None,
    job_name: str | None = None,
    bind_job: Callable[[str, tuple[int, int]], None] | None = None,
    before_publish: Callable[[Workspace, bytes], None] | None = None,
    checkpoint: Callable[[], None] = lambda: None,
    end_unknown: Callable[[], None] = lambda: None,
    retain_unknown: bool = False,
) -> dict[str, Any]:
    require(kind in ("archive", "gguf"), "INSPECTION_KIND")
    provenance = identity(provenance)
    clock = Clock(limits.seconds, cancel)
    result: dict[str, Any] = {
        "format_version": "splime-research06/1",
        "parser_version": "0.1.3",
        "recipe_version": 1,
        "kind": kind,
        "status": "FAILED",
        "input": provenance,
        "bounds": asdict(limits),
        "fixed_bounds": {
            "path_characters": 240,
            "component_characters": 100,
            "path_depth": 8,
            "dependency_edges": 4096,
            "aggregate_macho_metadata_bytes": 1048576,
            "incremental_memory_bytes": 134217728,
            "rss_checkpoint_steps": 128,
            "jobs_per_root": 6,
            "expanded_trees_per_root": 1,
        },
        "observations": {},
        "hash_scope": {},
        "metrics": {"input_consumed_bytes": 0, "output_written_bytes": 0},
        "failures": [],
        "known": [],
        "unknown": [],
        "blockers": [],
        "runtime_qualified": False,
        "profile_complete": False,
        "production_payload_budget": 0,
        "published_job": None,
    }
    work = Workspace(
        parent,
        allow_existing=kind == "gguf",
        name=job_name,
        bind=bind_job,
        checkpoint=checkpoint,
        before_publish=before_publish,
        end_unknown=end_unknown,
    )
    result["metrics"]["previous_jobs_retained_logical_bytes"] = work.previous_logical
    result["metrics"]["previous_jobs_retained_allocated_bytes"] = work.previous_allocated
    parser_primary = None
    try:
        clock.check()
        if kind == "gguf":
            data = read_regular(
                source, limits.prefix, result["metrics"], binding=input_binding, checkpoint=clock.check
            )
            response = provenance["response"]
            require(
                response["requested_range"] == f"bytes=0-{len(data) - 1}"
                and response["status"] == 206
                and response["content_range"] == f"bytes 0-{len(data) - 1}/{provenance['full_bytes']}",
                "PREFIX_RESPONSE_IDENTITY",
            )
            result["hash_scope"] = {
                "observed_sha256": digest(data),
                "scope": f"bytes=0-{len(data) - 1}",
                "trusted_full_sha256": provenance["full_sha256"],
                "full_file_integrity": "NOT_VERIFIED",
            }
            observation = gguf.parse(data, provenance["full_bytes"], limits, clock)
            result["observations"] = observation
            result["known"] = ["prefix_bytes_digest", "supported_metadata_layout"]
            result["unknown"] = observation["unknown"]
            result["blockers"] = observation["blockers"]
        else:
            require(
                provenance["response"]["status"] == 200
                and provenance["response"]["requested_range"] is None
                and provenance["response"]["content_range"] is None,
                "ARCHIVE_RESPONSE_IDENTITY",
            )
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            # FileIO borrows the descriptor; the outer owner consumes it once
            # and retains a parser primary if the underlying close also fails.
            with work._reader(fd), os.fdopen(fd, "rb", buffering=0, closefd=False) as f:
                s = os.fstat(f.fileno())
                require(
                    stat.S_ISREG(s.st_mode)
                    and s.st_nlink == 1
                    and s.st_size == provenance["full_bytes"]
                    and s.st_size <= limits.archive_bytes,
                    "ARCHIVE_INPUT",
                )
                if input_binding is not None:
                    require(
                        (s.st_dev, s.st_ino, s.st_size)
                        == (input_binding["dev"], input_binding["ino"], input_binding["bytes"]),
                        "INPUT_BINDING",
                    )
                    require(input_binding["sha256"] == provenance["full_sha256"], "INPUT_BINDING_HASH")
                observation = archive.extract(
                    f, work.fd, limits, clock, work.created, result["metrics"], work.valid, work._unknown
                )
                t = os.fstat(f.fileno())
                require(
                    (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                    == (t.st_dev, t.st_ino, t.st_size, t.st_mtime_ns, t.st_ctime_ns),
                    "INPUT_CHANGED",
                )
            require(observation["archive_sha256"] == provenance["full_sha256"], "ARCHIVE_HASH")
            binaries: dict[str, dict[str, Any]] = {}
            binary_metadata_bytes = 0
            for row in observation["members"]:
                clock.check()
                if row["kind"] != "file":
                    continue
                fd = os.open(row["object"], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=work.fd)
                with work._reader(fd):
                    header = os.read(fd, 32)
                    magic = header[:4]
                    if magic in (
                        b"\xcf\xfa\xed\xfe",
                        b"\xfe\xed\xfa\xcf",
                        b"\xca\xfe\xba\xbe",
                        b"\xbe\xba\xfe\xca",
                        b"\xce\xfa\xed\xfe",
                        b"\xca\xfe\xba\xbf",
                    ):
                        require(len(header) == 32, "MACHO_TRUNCATED")
                        require(magic == b"\xcf\xfa\xed\xfe", "UNSUPPORTED_MACHO_LAYOUT", blocked=True)
                        size = struct.unpack_from("<I", header, 20)[0]
                        require(size <= limits.command_bytes, "MACHO_COMMAND_LIMIT")
                        body = bytearray(header)
                        while len(body) < 32 + size:
                            clock.check()
                            b = os.read(fd, min(limits.chunk, 32 + size - len(body)))
                            require(bool(b), "MACHO_TRUNCATED")
                            body.extend(b)
                        parsed = macho.parse(bytes(body), row["bytes"], limits, clock)
                        binary_metadata_bytes += len(encoded(parsed))
                        require(binary_metadata_bytes <= limits.manifest, "MACHO_AGGREGATE_METADATA_LIMIT")
                        binaries[row["path"]] = parsed
            observation["mach_o"] = binaries
            if entry is not None:
                observation["dependency_closure"] = macho.closure(binaries, entry, clock)
                result["blockers"] = observation["dependency_closure"]["blockers"]
            else:
                result["blockers"] = ["EXECUTABLE_ENTRY_NOT_SELECTED"]
            result["observations"] = observation
            result["hash_scope"] = {
                "observed_sha256": observation["archive_sha256"],
                "scope": "full-distribution",
                "full_file_integrity": "MATCHED_CALLER_PIN_NOT_PUBLISHER_TRUST",
            }
            result["known"] = ["distribution_digest_matches_declared_pin", "exact_inert_member_digests"]
            result["unknown"] = ["dynamic_loads", "runtime_resources", "runtime_self_test", "quality"]
        result["status"] = "BLOCKED" if result["blockers"] else "OBSERVED"
        result["metrics"].update(work.usage())
        result["metrics"]["retained_manifest_bytes"] = 0
        result["metrics"]["parser_steps"] = clock.steps
        result["published_job"] = work.name
        # Fixed point of the manifest length; member retention counters exclude this
        # separately named manifest counter. FS allocation is measured after publication
        # by the delivery audit, never guessed from logical lengths.
        for _ in range(8):
            size = len(encoded(result))
            if result["metrics"]["retained_manifest_bytes"] == size:
                break
            result["metrics"]["retained_manifest_bytes"] = size
        validate_result(result)
        clock.check()
        work.publish(encoded(result))
        clock.check()
    except BaseException as e:
        parser_primary = e
        if not isinstance(e, (Refusal, OSError)):
            raise  # Keep callback/DB primary for independent final cleanup below.
        # This scope still owns Workspace handles. An unmarked metadata/open
        # error is not an end fact yet: every returned reader/writer FD has its
        # own close scope, and Workspace.close below finishes the remaining
        # handles. Propagate only an already established unknown here; never
        # create a sticky unknown that a later positive close cannot undo.
        if getattr(e, "end_unknown", False) is True:
            end_unknown()
        failure = failure_dict(e)
        result.update(status="BLOCKED" if failure["blocked"] else "FAILED", published_job=None)
        result["failures"].append(failure)
        result["observations"] = {}
        # A failed validation/publication must not keep an inconsistent scope
        # from the discarded observation. Older v1 negative reports may retain
        # internally coherent hash facts; new failures take the empty branch.
        result["hash_scope"] = {}
        result["known"] = []
        result["metrics"]["retained_manifest_bytes"] = 0
        for name in ("retained_logical_bytes", "retained_allocated_bytes"):
            result["metrics"].pop(name, None)
        try:
            usage = work.usage()
            result["metrics"].update(usage)
            result["metrics"]["partial_logical_bytes_before_cleanup"] = usage["retained_logical_bytes"]
            result["metrics"]["partial_allocated_bytes_before_cleanup"] = usage["retained_allocated_bytes"]
            if getattr(e, "end_unknown", False) or isinstance(e, OSError) and retain_unknown:
                # A live descriptor may still own these bytes. Keep the partial
                # tree for positive owner-end/review; never erase it on unwind.
                result["blockers"].append("OWNED_CLEANUP_REQUIRES_REVIEW:" + work.name)
            else:
                work.cleanup()
                result["metrics"].update(retained_logical_bytes=0, retained_allocated_bytes=0)
        except (Refusal, OSError) as cleanup:
            # Cleanup metadata errors likewise precede the final owned close.
            # Explicit unknown (including any earlier reader close) stays sticky.
            if getattr(cleanup, "end_unknown", False) is True:
                end_unknown()
            result["failures"].append(failure_dict(cleanup))
            result["blockers"].append("OWNED_CLEANUP_REQUIRES_REVIEW:" + work.name)
        result["metrics"]["parser_steps"] = clock.steps
    finally:
        try:
            work.close()
            if parser_primary is not None and not hasattr(parser_primary, "end_unknown"):
                parser_primary.end_unknown = False  # All owned handles positively closed.
        except (OSError, Refusal) as error:
            end_unknown()
            if parser_primary is not None:
                append_cleanup(parser_primary, list(getattr(error, "cleanup_failures", [])))
                parser_primary.end_unknown = True
                # Include later close failures in the same original parser cause.
                if result["failures"]:
                    result["failures"][0] = failure_dict(parser_primary)
                else:
                    result["failures"].append(failure_dict(parser_primary))
                parser_primary.parser_failures = list(result["failures"])
                raise parser_primary from error
            error.parser_failures = list(result["failures"])
            raise
    validate_result(result)
    return result
