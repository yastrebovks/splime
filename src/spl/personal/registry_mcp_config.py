"""Owner-invoked client config generation/installation. Never runs at import."""

import argparse
import difflib
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4


def stable_python(value=None):
    candidate = str(Path(value).expanduser().absolute()) if value else sys.executable
    if value and (not Path(candidate).is_absolute() or not Path(candidate).is_file()):
        raise ValueError("Choose an existing absolute Python path from a stable environment.")
    if (
        any(part in {"uvx", "archive-v0", "environments-v2"} for part in Path(candidate).parts)
        or "/.cache/uv/" in candidate
        or "/Caches/uv/" in candidate
    ):
        stable = Path.home() / ".local/share/splime/mcp-venv/bin/python"
        raise ValueError(
            "Temporary uv/uvx interpreter: client configuration would break when its cache is cleaned. Install splime into a stable environment, then pass --python "
            + str(stable)
        )
    return candidate


def config(home, python=None):
    return {
        "mcpServers": {
            "splime-functions": {
                "command": stable_python(python),
                "args": ["-m", "spl.personal.registry_mcp", "--home", str(Path(home).expanduser().resolve())],
            }
        }
    }


def client_path(client):
    if client == "cursor":
        return Path.home() / ".cursor/mcp.json"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    base = Path(os.environ.get("APPDATA", Path.home() / ".config"))
    return base / "Claude/claude_desktop_config.json"


def main(argv):
    parser = argparse.ArgumentParser(description="Configure approved Functions for an MCP client.")
    parser.add_argument("action", choices=["config", "install"])
    parser.add_argument("--client", choices=["claude-desktop", "cursor"], required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--config-path", type=Path, help="Override the client configuration path.")
    parser.add_argument(
        "--python", help="Existing absolute Python interpreter in a stable environment with splime installed."
    )
    args = parser.parse_args(argv)
    try:
        block = config(args.home, args.python)
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")
    if args.action == "config":
        print(json.dumps(block, indent=2))
        return
    target = (args.config_path or client_path(args.client)).expanduser().absolute()
    if target.is_symlink():
        parser.exit(1, "Refusing a symbolic-link config. Choose its actual owner-controlled path.\n")
    original = target.read_bytes() if target.exists() else None
    try:
        current = json.loads(original) if original is not None else {}
    except (ValueError, UnicodeError):
        parser.exit(1, "Invalid JSON in the client config. Fix the JSON syntax before installing; no changes made.\n")
    if type(current) is not dict or type(current.get("mcpServers", {})) is not dict:
        parser.exit(1, "The existing config must contain a JSON object and an mcpServers object.\n")
    updated = {**current, "mcpServers": {**current.get("mcpServers", {}), **block["mcpServers"]}}
    rendered = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode()
    before = (
        {"splime-functions": "<existing private configuration>"}
        if "splime-functions" in current.get("mcpServers", {})
        else {}
    )
    after = block["mcpServers"]
    print(
        "Semantic diff: only the splime-functions entry changes; other configuration values stay private.",
        file=sys.stderr,
    )
    print(
        "".join(
            difflib.unified_diff(
                (json.dumps(before, indent=2) + "\n").splitlines(True),
                (json.dumps(after, indent=2) + "\n").splitlines(True),
                fromfile=str(target),
                tofile=str(target) + " (proposed)",
            )
        ),
        file=sys.stderr,
    )
    print("Write this config and keep a private backup? Type yes: ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip() != "yes":
        parser.exit(1, "No changes made.\n")
    if target.is_symlink() or (target.read_bytes() if target.exists() else None) != original:
        parser.exit(1, "Config changed during confirmation. No changes made; review again.\n")
    target.parent.mkdir(parents=True, exist_ok=True)
    if original is not None:
        backup = target.with_name(target.name + ".backup-" + str(uuid4()))
        with os.fdopen(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
        print("Backup: " + str(backup), file=sys.stderr)
    fd, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(rendered)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print("Installed splime-functions. Reconnect the client.", file=sys.stderr)
