"""One registry MCP protocol, selected by an owner launch/configuration.

Compatibility launchers delegate here. No stdout diagnostics, implicit model
calls, auto replay, or shell/config installation is performed.
"""

from __future__ import annotations

import argparse
from importlib.metadata import version
from pathlib import Path
import sys
import os
import selectors
import time

from .errors import PersonalError
from .local_auth import LocalFailure
from .registry_mcp_protocol import Protocol
from .validation import canonical, loads
from .local_python.mcp import ClientError


class PersonalRemote:
    registry = True

    def __init__(self, client, *, functions_only=False):
        self.client = client
        self.functions_only = functions_only

    @property
    def answer_available(self):
        return not self.functions_only

    def call(self, method, params):
        from .local_python.mcp import ClientError

        try:
            return self.client.call(
                "/registry/mcp/rpc", {"method": method, "params": params, "functions_only": self.functions_only}
            )
        except ClientError as exc:
            raise LocalFailure("mcp_request_refused", 409) from exc


def stdio_frames(incoming, *, watch_fd=None, deadline=None):
    if watch_fd is None:
        while line := incoming.readline(262145):
            yield line
        return
    buffer = bytearray()
    with selectors.DefaultSelector() as ready:
        ready.register(incoming, selectors.EVENT_READ, "protocol")
        ready.register(watch_fd, selectors.EVENT_READ, "parent")
        while time.monotonic() < deadline:
            for key, _ in ready.select(min(0.5, max(0, deadline - time.monotonic()))):
                if key.data == "parent":
                    return
                chunk = os.read(incoming.fileno(), 65536)
                if not chunk:
                    return
                buffer.extend(chunk)
                while b"\n" in buffer:
                    line, _, tail = buffer.partition(b"\n")
                    buffer = bytearray(tail)
                    yield bytes(line) + b"\n"
                if len(buffer) > 262144:
                    yield bytes(buffer)
                    return


def serve_stdio(remote, incoming, outgoing, *, watch_fd=None, deadline=None, sdk_version=None):
    protocol = Protocol(remote, sdk_version or version("splime"))
    for line in stdio_frames(incoming, watch_fd=watch_fd, deadline=deadline):
        if len(line) > 262144 or not line.endswith(b"\n" if isinstance(line, bytes) else "\n"):
            result = Protocol._error(None, -32600, "MCP message exceeds 256 KB or is incomplete.")
        else:
            try:
                message = loads(line.encode() if isinstance(line, str) else line, max_bytes=262144)
                result = protocol.handle(message)
            except PersonalError:
                result = Protocol._error(None, -32700, "Invalid JSON.")
        if result is not None:
            outgoing.write(canonical(result).decode() + "\n")
            outgoing.flush()


def main():
    if len(sys.argv) > 1 and sys.argv[1] in {"config", "install"}:
        from .registry_mcp_config import main as configure

        configure(sys.argv[1:])
        return
    parser = argparse.ArgumentParser(
        description="Approved registry Functions over MCP. Use config or install to configure a client.",
        epilog="Commands: config --client CLIENT --home HOME; install --client CLIENT --home HOME. Run each command with --help for options.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--home", type=Path)
    group.add_argument("--daemon-home", type=Path)
    parser.add_argument("--function", action="append", default=[])
    parser.add_argument("--target")
    args = parser.parse_args()
    try:
        if args.home:
            if args.function or args.target:
                parser.error("Personal scope is selected by its saved approved Functions.")
            from .local_python.mcp import PersonalClient

            client = PersonalClient(args.home)
            try:
                serve_stdio(PersonalRemote(client), sys.stdin.buffer, sys.stdout)
            finally:
                client.call("/session", method="DELETE")
        else:
            if not 1 <= len(args.function) <= 16:
                parser.error("Select 1–16 explicit registry Functions with --function.")
            from .registry_mcp_worker import CoreBackend

            backend = CoreBackend(args.daemon_home, args.function, args.target)
            try:
                serve_stdio(backend, sys.stdin.buffer, sys.stdout)
            finally:
                backend.close()
    except ClientError:
        print("splime-functions: Start Personal for the selected home, then reconnect the MCP client.", file=sys.stderr)
        raise SystemExit(1) from None
    except (LocalFailure, PersonalError, OSError, ValueError) as exc:
        print("splime-functions: " + str(getattr(exc, "code", "mcp_unavailable")), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
