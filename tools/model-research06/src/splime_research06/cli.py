"""No network CLI. Explicit local files only; no automatic model discovery."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import Limits, Refusal, load_json
from .inspect import run, validate_result
from .preflight import inspect


def main() -> int:
    p = argparse.ArgumentParser(description="Data-only local research; production payload budget 0")
    sub = p.add_subparsers(dest="command", required=True)
    pre = sub.add_parser("preflight")
    pre.add_argument("--root", type=Path, required=True)
    pre.add_argument("--needed-disk", type=int, required=True)
    val = sub.add_parser("validate-result")
    val.add_argument("path", type=Path)
    for k in ("archive", "gguf"):
        cmd = sub.add_parser(k)
        cmd.add_argument("--input", type=Path, required=True)
        cmd.add_argument("--identity", type=Path, required=True)
        cmd.add_argument("--root", type=Path, required=True)
        if k == "archive":
            cmd.add_argument("--entry")
    args = p.parse_args()
    try:
        if args.command == "preflight":
            result = inspect(args.root, args.needed_disk)
            result["format_version"] = "splime-research06-preflight/1"
            result["parser_version"] = "0.1.3"
            print(json.dumps(result, sort_keys=True))
            return 0 if result["memory_status"] == result["disk_status"] == "PASS" else 2
        if args.command == "validate-result":
            validate_result(load_json(args.path))
            print('{"format_version":"splime-research06-validation/1","status":"PASS_OUTPUT_CONTRACT"}')
            return 0
        preflight = inspect(args.root, Limits().expanded + Limits().manifest)
        if preflight["memory_status"] != "PASS" or preflight["disk_status"] != "PASS":
            print(
                json.dumps(
                    {
                        "format_version": "splime-research06-diagnostic/1",
                        "status": "BLOCKED",
                        "code": "PREFLIGHT",
                        "observation": preflight,
                    }
                )
            )
            return 2
        result = run(
            args.command, args.input, load_json(args.identity), args.root, entry=getattr(args, "entry", None)
        )
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "OBSERVED" else 2
    except (Refusal, OSError) as e:
        code = e.code if isinstance(e, Refusal) else "FILESYSTEM_IO"
        print(
            json.dumps(
                {
                    "format_version": "splime-research06-diagnostic/1",
                    "parser_version": "0.1.3",
                    "status": "BLOCKED" if isinstance(e, Refusal) and e.blocked else "FAILED",
                    "code": code,
                }
            )
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
