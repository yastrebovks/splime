"""Installed local stdio wrapper: scoped SecretStore → anonymous inherited pipe."""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import os
from pathlib import Path
import stat
import subprocess
import sys

from .dispatch_process import read_bytes
from .errors import ErrorCode, PersonalError
from .mcp_client14 import control_socket, receive, send
from .validation import canonical, loads, new_id, validate

COMPONENT_FILES = frozenset({
    "_client.py", "cli.py", "gpu_hardware.py", "gpu_probe.py",
    "personal/gpu.py", "personal/gpu_runtime.py", "personal/official_cuda.py", "personal/cuda_build.py", "personal/cuda_build_worker.py",
    "personal/model_transport.py",
    'core/node_runtime.py',
    'daemon/docker_pool.py',
    'daemon/docker_source.py',
    'personal/agent_sandbox.py',
    'personal/sandbox.py',
    'personal/sandbox_certificates.py',
    'personal/sandbox_dependencies.py',
    'personal/sandbox_entry.py',
    'personal/sandbox_http.py',
    'personal/sandbox_profile.py',
    'personal/sandbox_proxy.py',

    "personal/model_imports.py", "personal/model_import_source.py", "personal/model_import_profile.py", "personal/model_facts.py",
    "model_client.py", "personal/model_calls.py", "personal/inference_adapter.py",
    "personal/model_pool.py", "personal/model_qualification.py", "personal/model_api.py", "personal/model_api_http.py", "personal/personal_admission.py",
    "personal/cpu_runtime.py", "personal/agents.py", "agent_client.py", "core/entities/agent.py", "core/ir/utils.py", "daemon/metadata.py", "daemon/repositories/object.py", "daemon/repositories/run.py",
    "daemon/heartbeat_service.py", "hardware.py", "personal/local_ai.py", "personal/native_artifacts.py", "personal/local-ai-catalog.json",
    "personal/launch_options.py", "daemon/host_telemetry.py", "daemon/host-v1.json",
    "registry_function_runtime.py", "personal/registry_functions.py", "personal/registry_mcp.py", "personal/registry_mcp_protocol.py",
    "personal/registry_mcp_service.py", "personal/registry_mcp_worker.py",
    "personal/function_dependencies.py", "personal/function_tasks.py", "personal/registry_mcp_config.py",
    "personal/local_python/__init__.py", "personal/local_python/environment.py",
    "personal/local_python/runner.py", "personal/local_python/supervisor.py",
    "personal/local_python/service.py", "personal/local_python/mcp.py", "personal/native_inference.py",
    "fleet/__init__.py", "fleet/terminal115.py", "fleet/delivery110.py", "fleet/enrollment111.py", "fleet/offline114.py", "fleet/transport110.py", "fleet/headless110.py",
    "personal/fleet_target110.py", "personal/fleet_resources110.py", "personal/fleet_context110.py", "personal/fleet_offline114.py", "personal/fleet_console112.py",
    "personal/migrations.py", "personal/database.py", "personal/calendar10.py", "personal/calendar_pin18.py", "personal/timezones18.py",
    "personal/deployment15.py", "personal/restore15.py", "personal/context_retention15.py", "personal/context_guard.py", "personal/launcher_ownership15.py", "personal/launcher.py",
    "personal/mcp_connections14.py", "personal/mcp_resources14.py", "personal/mcp_bridge14.py",
    "personal/mcp_client14.py", "personal/mcp_stdio14.py", "personal/mcp_wrapper14.py",
    "personal/mcp_grants14.py", "daemon/solution_scope85.py",
    "personal/store.py", "personal/domain.py", "personal/accounting_readback97.py", "personal/terminal_admission96.py", "personal/solution_execution85.py",
    "personal/qualification_attempts12.py", "personal/solution_runtime85.py", "personal/body_witness100.py",
    "personal/qualification_actual81.py",
    "personal/qualification_budget81.py",
    "personal/chat.py", "personal/experience.py", "personal/desktop.py", "personal/desktop_control.py", "personal/tray.py",
    "personal/local_service.py", "personal/control.py", "personal/resource_defaults.py", "daemon/host_resources.py", "daemon/resource_boundary.py",
})


def _component_bytes(path: Path, maximum: int) -> bytes:
    # Package managers may hardlink immutable installed files. Keep the
    # single-link rule for private control data; shipped files instead require
    # stable bounded reads followed by the exact component manifest digest.
    from spl.embedded import _read_bounded_regular
    from spl.daemon_client import ClientError
    try:
        return _read_bounded_regular(path, maximum=maximum, label='MCP package file')
    except (OSError, ClientError, ValueError):
        raise PersonalError(ErrorCode.PIN_MISSING) from None


def verify_component() -> dict:
    root = Path(__file__).resolve().parents[1]
    raw = _component_bytes(Path(__file__).with_name("mcp14-component.json"), 65536)
    manifest = loads(raw, max_bytes=65536)
    if type(manifest) is not dict or set(manifest) != {"schema_version", "sdk_version", "protocol_version", "files"} or manifest["schema_version"] != 1 or manifest["protocol_version"] != "2025-11-25" or set(manifest["files"]) != COMPONENT_FILES:
        raise PersonalError(ErrorCode.PIN_MISSING)
    if metadata.version("splime") != manifest["sdk_version"]:
        raise PersonalError(ErrorCode.PIN_MISSING)
    for relative, expected in manifest["files"].items():
        if hashlib.sha256(_component_bytes(root / relative, 262144)).hexdigest() != expected:
            raise PersonalError(ErrorCode.PIN_MISSING)
    return dict(digest=hashlib.sha256(raw).hexdigest(), sdk_version=manifest["sdk_version"], protocol_version=manifest["protocol_version"])


def main() -> None:
    parser = argparse.ArgumentParser(description="Scoped local SPLime MCP stdio component")
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--connection", required=True)
    parser.add_argument("--harness", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    child = None
    read_fd = write_fd = -1
    try:
        validate("personal_id", args.connection)
        home = args.home.absolute()
        if home != home.resolve():
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        st = home.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        verify_component()
        # This dedicated CLI process owns its cwd. The embedding SDK/client
        # never changes cwd; the child inherits the same private home.
        os.chdir(home)
        if os.getpgrp() != os.getpid():
            os.setsid()  # Only this own wrapper/child group, never the client.
        identity = loads(read_bytes(home / "installation.json", 1024))
        bootstrap = new_id()
        with control_socket(home) as conn, conn.makefile("rwb") as stream:
            send(stream, dict(command="open", installation_id=identity["installation_id"], connection_id=args.connection,
                              pid=os.getpid(), bootstrap_key=bootstrap, harness=args.harness))
            descriptor = receive(stream)
            if descriptor["connection_id"] != args.connection or descriptor["installation_id"] != identity["installation_id"] or descriptor["nonce"] != bootstrap:
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            ref = descriptor.pop("secret_ref")
            expected_key = f"personal:{identity['installation_id']}:mcp:{args.connection}:{descriptor['generation']}"
            if not isinstance(ref, str) or ref.split(":", 1)[-1] != expected_key:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            from spl.daemon.secret_store import SecretStore, SecretStoreError
            try:
                credential = SecretStore(home).get(ref)
            except SecretStoreError:
                from .local_auth import LocalFailure
                raise LocalFailure('mcp_binding_missing',409) from None
            read_fd, write_fd = os.pipe()
            # Keep the write end only in this parent after the initial frame.
            # Its later EOF is the child's parent-death/lifetime signal.
            payload = dict(descriptor, home=str(home), credential=credential)
            del credential
            raw = canonical(payload) + b"\n"
            if len(raw) > 4096:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            pending = memoryview(raw)
            while pending:
                written = os.write(write_fd, pending)
                if written <= 0:
                    raise PersonalError(ErrorCode.STORAGE_IO)
                pending = pending[written:]
            env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "SPL_MCP_CREDENTIAL_FD": str(read_fd)}
            child = subprocess.Popen([sys.executable, "-I", "-B", "-m", "spl.personal.mcp_stdio14", "--nonce", bootstrap],
                                     stdin=sys.stdin.buffer, stdout=sys.stdout.buffer, stderr=sys.stderr.buffer,
                                     env=env, pass_fds=(read_fd,), close_fds=True)
            os.close(read_fd)
            read_fd = -1
            send(stream, dict(command="child_ready", pid=child.pid, nonce=bootstrap))
            receive(stream)
            if os.write(write_fd,b'GO\n') != 3:
                raise PersonalError(ErrorCode.STORAGE_IO)
        code = child.wait(timeout=915)
        if code:
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
    except Exception as exc:
        from .mcp_bridge14 import error_code
        print("splime_mcp: " + error_code(exc), file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    finally:
        if read_fd >= 0:
            os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)


if __name__ == "__main__":
    main(), 'personal/chat_settings.py', 'personal/chat_remote.py'
