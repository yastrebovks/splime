"""Guest entrypoint only. Never imported/called by the host controller.

Reuses the existing Core worker inside a separately qualified Linux container.
Its own alarm is defence in depth; it is NOT independent hostile-code deadline
proof. A qualified external watchdog/namespace semantics remains mandatory.
"""

from __future__ import annotations


def main():
    import os
    import sys
    import signal
    import math
    import hashlib
    import json
    import contextlib
    from pathlib import Path
    from .validation import loads, canonical

    if sys.platform != "linux" or not Path("/.dockerenv").is_file() or os.getuid() != 65532:
        raise RuntimeError("guest_only_unqualified_on_host")
    if len(sys.argv) != 3 or sys.argv[1] != "--request-json":
        raise RuntimeError("closed_guest_protocol")
    request = loads(sys.argv[2].encode(), max_bytes=65536)
    if (
        set(request) != {"protocol", "binding", "core_refs", "cases", "deadline_ms"}
        or type(request["protocol"]) is not int
        or request["protocol"] != 2
    ):
        raise RuntimeError("closed_guest_protocol")
    deadline = request["deadline_ms"]
    if type(deadline) is not int or not 1 <= deadline <= 30000:
        raise RuntimeError("deadline")
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    signal.setitimer(signal.ITIMER_REAL, deadline / 1000)
    manifest = loads(Path("/inputs/bundle.json").read_bytes(), max_bytes=16384)
    if manifest["manifest_digest"] != request["binding"]["manifest_digest"] or len(request["core_refs"]) != 1:
        raise RuntimeError("prepared_bundle_mismatch")
    ref = request["core_refs"][0]
    source = Path("/inputs") / (ref["version_id"] + ".yaml")
    if manifest.get("schema_version") == 2:
        if (
            set(manifest) != {"schema_version", "manifest_digest", "entrypoint", "core_ref", "source_sha256"}
            or manifest["core_ref"] != ref
        ):
            raise RuntimeError("opaque_core_ref")
        source_hash = manifest["source_sha256"]
    else:
        source_hash = ref["content_hash"]  # legacy controlled fixture protocol
    if source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
        raise RuntimeError("opaque_core_digest")
    from spl.daemon.worker import main as worker
    from spl.daemon.runtime_backend import worker_args

    used = 0
    seq = 0

    def emit(event, case_id, status, value):
        nonlocal used, seq
        seq += 1
        line = (
            canonical(
                dict(
                    protocol=2,
                    binding=request["binding"],
                    seq=seq,
                    event=event,
                    case_id=case_id,
                    status=status,
                    value=value,
                )
            )
            + b"\n"
        )
        used += len(line)
        if used > 65536:
            raise RuntimeError("bounded_record_stream")
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()

    for case in request["cases"]:
        # All paths are guest-owned and fixed. Import/introspection/serialization
        # from candidate happen exclusively in this untrusted execution boundary.
        from .validation import validate

        validate("personal_id", case["id"])
        out = Path("/output") / case["id"]
        out.mkdir()
        (out / "input.json").write_bytes(canonical(dict(args=[], kwargs=case["input"])))
        (out / "remote.json").write_text("{}")
        (out / "env.json").write_text("[]")
        emit("case_started", case["id"], "started", None)
        try:
            with (
                (out / "candidate.log").open("w") as log,
                contextlib.redirect_stdout(log),
                contextlib.redirect_stderr(log),
            ):
                code = worker(
                    worker_args(
                        object_yaml_path=str(source),
                        entrypoint=manifest["entrypoint"],
                        input_path=str(out / "input.json"),
                        result_path=str(out / "result.json"),
                        artifacts_dir=str(out / "artifacts"),
                        env_spec_path=str(out / "env.json"),
                        remote_signatures_path=str(out / "remote.json"),
                        daemon_url="http://127.0.0.1:0",
                    )
                )
            raw = (out / "result.json").read_bytes()
            result = loads(raw, max_bytes=65536)
            if set(result) != {"result", "artifacts"} or result["artifacts"] != {}:
                raise RuntimeError("data_only_result")
            status = "ok" if code == 0 else "runtime_refused"
            value = result["result"]
        except Exception:
            status = "runtime_refused"
            value = None
        emit("case_result", case["id"], status, value)
    emit("batch_end", None, "complete", None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
