"""Supported content-free usage commands. Never prints authentication secrets."""

import argparse
import json
from pathlib import Path
from spl.usage_client import PersonalUsageClient
from .home import default_home
from .local_python.mcp import ClientError


def main(argv=None):
    parser = argparse.ArgumentParser(prog="splime-personal usage", description=__doc__)
    parser.add_argument("action", choices=["status", "preview", "export", "on", "off", "send"])
    parser.add_argument("--home", type=Path, default=default_home())
    args = parser.parse_args(argv)
    try:
        usage = PersonalUsageClient(args.home)
        if args.action in {"on", "off"}:
            status = usage.status()
            result = usage.sharing(args.action == "on", expected_revision=status["revision"])
        else:
            result = getattr(usage, args.action)()
    except (ClientError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
    print(json.dumps(result, indent=2, allow_nan=False))
