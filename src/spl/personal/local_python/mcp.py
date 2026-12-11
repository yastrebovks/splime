"""Local stdio MCP server for explicitly approved owner Python functions.

It is an ordinary public Personal HTTP/CLI client. It does not run source or
create a second task authority, VM grant, or execution environment.
"""

import argparse
import http.cookiejar
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request


def tools(local_python):
    from ..registry_mcp_service import tools as registry_tools

    return registry_tools(local_python)


def config(home):
    return {
        "mcpServers": {
            "splime-approved-solutions": {
                "command": sys.executable,
                "args": ["-m", "spl.personal.local_python.mcp", "--home", str(home)],
            }
        }
    }


def invoke(local_python, value):
    if set(value) != {"operation_id", "name", "arguments"}:
        from .service import PythonFailure

        raise PythonFailure("invalid_schema", 400, "Provide a tool name, arguments, and operation ID.")
    selected = next((t for t in tools(local_python) if t["name"] == value["name"]), None)
    if selected is None:
        from .service import PythonFailure

        raise PythonFailure("tool_not_approved", 403, "This tool is not an approved owner function.")
    return local_python.run(
        {
            "operation_id": value["operation_id"],
            "solution_id": selected["solution_id"],
            "arguments": value["arguments"],
            "timeout_seconds": 60,
        },
        source="MCP",
    )


class ClientError(RuntimeError):
    pass


class PersonalClient:
    def __init__(self, home):
        from ..desktop_control import rpc

        try:
            grant = rpc(home, "open")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise ClientError("Start Personal for this home with the current launcher, then reconnect.") from exc
        if not isinstance(grant.get("ticket"), str):
            raise ClientError("Restart this Personal home with the current version to connect automatically.")
        self.origin = grant["origin"]
        self.client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.headers = {"Origin": self.origin, "Content-Type": "application/json", "X-Splime-Source": "sdk"}
        self.session = self.call(
            "/bootstrap/launcher", {k: grant[k] for k in ("ticket", "installation_id", "generation")}
        )
        self.headers.update({"X-CSRF-Token": self.session["csrf"], "X-SPL-Generation": grant["generation"]})

    def call(self, path, body=None, *, method=None):
        request = urllib.request.Request(
            self.origin + "/personal/v1" + path,
            data=None if body is None else json.dumps(body).encode(),
            headers=self.headers,
            method=method,
        )
        try:
            with self.client.open(request, timeout=10) as response:
                return json.load(response)["data"]
        except urllib.error.HTTPError as exc:
            error = json.load(exc).get("error", {})
            raise ClientError(error.get("message", "Personal refused the request.")) from None
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ClientError(
                "Personal is unavailable. Start it and reconnect the MCP client; the request was not replayed."
            ) from exc

    def put_bytes(self, path, raw, sha256):
        headers = {**self.headers, "Content-Type": "application/octet-stream", "X-Content-SHA256": sha256}
        request = urllib.request.Request(self.origin + "/personal/v1" + path, data=raw, headers=headers, method="PUT")
        try:
            with self.client.open(request, timeout=60) as response:
                return json.load(response)["data"]
        except urllib.error.HTTPError as exc:
            raise ClientError(
                json.load(exc).get("error", {}).get("message", "Personal refused the media chunk.")
            ) from None

    def download_bytes(self, path, target):
        request = urllib.request.Request(self.origin + "/personal/v1" + path, headers=self.headers)
        with self.client.open(request, timeout=60) as response:
            while chunk := response.read(1 << 20):
                target.write(chunk)


def serve(client, incoming, outgoing):
    from ..registry_mcp import serve_stdio, PersonalRemote

    serve_stdio(PersonalRemote(client, functions_only=True), incoming, outgoing)


def main():
    parser = argparse.ArgumentParser(description="Approved Personal Python functions over local MCP stdio.")
    parser.add_argument("--home", required=True, type=Path)
    args = parser.parse_args()
    try:
        client = PersonalClient(args.home)
        try:
            serve(client, sys.stdin.buffer, sys.stdout)
        finally:
            client.call("/session", method="DELETE")
    except (ClientError, OSError, subprocess.SubprocessError) as exc:
        print("splime-approved-solutions: " + str(exc)[:500], file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
