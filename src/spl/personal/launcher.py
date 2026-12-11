"""Explicit owned control entrypoint. No import side effects or runtime children."""

from __future__ import annotations
import argparse
import asyncio
import errno
import fcntl
import os
from pathlib import Path
import signal
import socket
import stat
import sys
from typing import Any
import webbrowser

_QUIET_DESKTOP = False

from hypercorn.asyncio import serve
from hypercorn.config import Config

from .control import create_local_app
from .database import safe_directory
from .errors import PersonalError
from .local_auth import LocalAuth
from .local_service import LocalService
from .validation import canonical, loads, new_id, validate

IDENTITY = "installation.json"
SOCKET = "control.sock"


def control_home(path: Path) -> Path:
    """Resolve only macOS's root-owned system aliases; reject user symlinks."""
    home = path.absolute()
    if ".." in home.parts:
        raise ValueError(f"Unsafe Personal home {home}: use an absolute path without '..'.")
    if sys.platform == "darwin" and len(home.parts) > 1 and home.parts[1] in {"var", "tmp"}:
        prefix = Path("/") / home.parts[1]
        info = prefix.lstat()
        if stat.S_ISLNK(info.st_mode):
            expected = Path("/private") / home.parts[1]
            if info.st_uid != 0 or prefix.resolve(strict=True) != expected:
                raise ValueError(f"Unsafe symlink {prefix}: choose a home under a real directory you own.")
            home = expected.joinpath(*home.parts[2:])
    current = Path(home.anchor)
    for part in home.parts[1:]:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(
                f"Unsafe symlink {current}: choose a home under a real directory you own; remove this symlink from the path."
            )
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Personal home component {current} is not a directory; choose a directory you own.")
    return home


def identity(home: Path) -> tuple[str, str, str]:
    path = home / IDENTITY
    if not path.exists():
        raw = canonical({k: new_id() for k in ["installation_id", "project_id", "owner_id"]})
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("unsafe_installation_identity")
    value = loads(path.read_bytes())
    if set(value) != {"installation_id", "project_id", "owner_id"}:
        raise RuntimeError("unsafe_installation_identity")
    for part in value.values():
        validate("personal_id", part)
    return value["installation_id"], value["project_id"], value["owner_id"]


def _rpc(home: Path, command: str) -> dict[str, Any]:
    from .desktop_control import rpc

    return rpc(home, command)


def _show(value: dict[str, Any], open_browser: bool) -> None:
    if value.get("stopping"):
        print("Local shell shutdown requested.", flush=True)
        return
    print(f"splime Personal: {value['origin']}", flush=True)
    if open_browser:
        webbrowser.open(value.get("browser_url", value["origin"]))


async def _run(
    home: Path,
    port: int,
    reserve: int,
    open_browser: bool,
    dispatch_profile: str | None = None,
    native_parent: int | None = None,
    auto_port=False,
) -> None:
    # The listener is a prerequisite, not a late readiness check. In particular
    # LocalService may resume persisted workers in its constructor.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    previous_host = os.environ.get("SPL_PERSONAL_HOST_ROOT")
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            if not auto_port or exc.errno != errno.EADDRINUSE:
                raise
            listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        if (home / "maintenance15.json").exists() or (home / "moved15.json").exists():
            raise RuntimeError("maintenance_pending")
        await _serve_owned(home, port, reserve, open_browser, dispatch_profile, listener, native_parent)
    finally:
        listener.close()
        if previous_host is None:
            os.environ.pop("SPL_PERSONAL_HOST_ROOT", None)
        else:
            os.environ["SPL_PERSONAL_HOST_ROOT"] = previous_host


async def _serve_owned(
    home: Path,
    port: int,
    reserve: int,
    open_browser: bool,
    dispatch_profile: str | None,
    listener: socket.socket,
    native_parent: int | None = None,
) -> None:
    from .request_executor import install as install_request_executor

    install_request_executor()
    new_home = not (home / IDENTITY).exists()
    ids = identity(home)
    from .linux_memory import attach_scope
    from .local_python.environment import write_json

    write_json(home / "personal-memory-scope.json", attach_scope(home, role="personal", memory_bytes=512 << 20))
    origin = f"http://127.0.0.1:{port}"
    auth = LocalAuth(ids[0], new_id(), origin, home=home)
    shutdown = asyncio.Event()
    from .local_python.environment import write_json

    def write_shutdown(ended):
        path = home / "desktop-shutdown.json"
        write_json(path, {"generation": auth.generation, "end_confirmed": ended})
        path.chmod(0o600)

    write_shutdown(False)
    os.chdir(home)
    if Path(SOCKET).exists() or Path(SOCKET).is_symlink():
        info = Path(SOCKET).lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeError("unsafe_control_socket")
        Path(SOCKET).unlink()  # Home lock is held; only stale owned socket.
    # Capture trusted cleanup at verified startup, before any service exists.
    # Explicit repair may later replace damaged on-disk modules; graceful END
    # must not depend on a fresh import from that damaged release.
    from .launcher_ownership15 import register as register_native, close as close_native

    if native_parent is not None:
        if not register_native(home, native_parent):
            raise RuntimeError("native_owner_unavailable")
    from .launcher_host import binding

    os.environ["SPL_PERSONAL_HOST_ROOT"] = binding(home, new_home=new_home)
    service = LocalService(home, ids, reserve_bytes=reserve, dispatch_profile=dispatch_profile)

    async def control(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=3)
            value = loads(raw.rstrip(b"\n"), max_bytes=4096)
            if (
                set(value) not in ({"command", "installation_id"}, {"command", "installation_id", "native_parent"})
                or value["installation_id"] != ids[0]
            ):
                return
            command = value["command"]
            if command not in {"open", "browser", "stop", "status", "unload", "repair-runtime"}:
                return
            if "native_parent" in value:
                if (
                    command not in {"open", "browser"}
                    or type(value["native_parent"]) is not int
                    or value["native_parent"] <= 1
                ):
                    return
                if not register_native(home, value["native_parent"]):
                    return
            reply: dict[str, Any] = {
                "status": "ok",
                "installation_id": ids[0],
                "generation": auth.generation,
                "origin": origin,
            }
            if command == "status":
                runtime = service.local_ai.runtime()
                reply["models_loaded"] = sum(m.get("state") == "loaded" for m in runtime.get("models", [runtime]))
            if command == "unload":
                from .local_python.service import PythonFailure

                try:
                    result = await asyncio.to_thread(service.local_ai.unload)
                    reply["exit_confirmed"] = result.get("exit_confirmed", False)
                except PythonFailure as exc:
                    if exc.code != "model_busy":
                        raise
                    reply["exit_confirmed"] = False
            if command == "repair-runtime":
                result = await asyncio.to_thread(service.local_ai.force_stop)
                reply["exit_confirmed"] = result.get("exit_confirmed", False)
                reply["message"] = (
                    "Owned runtimes checked. END confirmed."
                    if reply["exit_confirmed"]
                    else "END needs checking; resources remain reserved."
                )
            if command == "stop":
                if not close_native(home):
                    return
                reply["stopping"] = True
                shutdown.set()
            elif command == "open":
                reply["ticket"] = auth.issue_ticket()
            elif command == "browser":
                from .browser_bootstrap import handoff

                reply["browser_url"] = handoff(home, auth)
            writer.write(canonical(reply) + b"\n")
            await writer.drain()
        except Exception:
            pass  # No secret or path logging; bounded private Unix request.
        finally:
            writer.close()
            await writer.wait_closed()

    server = None
    owned = None
    loop = asyncio.get_running_loop()
    signal_handlers: dict[signal.Signals, Any] = {}
    try:
        # With an explicit shutdown_trigger Hypercorn delegates signal handling
        # to this owner. Terminating the interpreter would skip service.close().
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous = signal.getsignal(signum)
            loop.add_signal_handler(signum, shutdown.set)
            signal_handlers[signum] = previous
        server = await asyncio.start_unix_server(control, path=SOCKET, limit=4097)
        os.chmod(SOCKET, 0o600)
        owned = Path(SOCKET).stat()
        app = create_local_app(service, auth)

        @app.before_serving
        async def record_successful_startup():
            service.telemetry.record(
                "personal_started",
                service.telemetry.process_session_id,
                {"startup": "successful"},
                marker="startup:" + service.telemetry.process_session_id,
            )
            service.telemetry.startup_policy_sync()
            if service.telemetry.recovery_kind:
                service.telemetry.record(
                    "recovery",
                    service.telemetry.process_session_id,
                    {"kind": service.telemetry.recovery_kind, "status": "ready"},
                    marker="recovery:" + service.telemetry.process_session_id,
                )

        config = Config()
        config.bind = [f"fd://{os.dup(listener.fileno())}"]
        config.accesslog = None
        config.errorlog = None
        config.use_reloader = False
        config.graceful_timeout = 3
        config.shutdown_timeout = 3
        if service.engine is not None:
            service.engine.start()
        if not _QUIET_DESKTOP:
            _show({"origin": origin}, False)
        if open_browser:
            from .browser_bootstrap import handoff

            url = handoff(home, auth)
            # Run after Hypercorn has entered the serving loop.
            loop.call_later(0.1, lambda: asyncio.create_task(asyncio.to_thread(webbrowser.open, url)))
        if not _QUIET_DESKTOP:
            print(
                "Closing the terminal stops Personal. For background use, open the desktop launcher or run desktop launch.",
                flush=True,
            )
        await serve(app, config, shutdown_trigger=shutdown.wait)
    finally:
        errors = []
        try:
            if server is not None:
                server.close()
                await server.wait_closed()
        except BaseException as exc:
            errors.append(exc)
        try:
            if owned is not None and Path(SOCKET).exists() and Path(SOCKET).stat().st_ino == owned.st_ino:
                Path(SOCKET).unlink()
        except BaseException as exc:
            errors.append(exc)
        try:
            service.close()
        except BaseException as exc:
            errors.append(exc)
        for signum, previous in signal_handlers.items():
            try:
                loop.remove_signal_handler(signum)
                signal.signal(signum, previous)
            except (OSError, RuntimeError, ValueError) as exc:
                errors.append(exc)
        if errors:
            write_shutdown(False)
            import sys

            primary = sys.exception()
            raise BaseExceptionGroup("Owned launcher cleanup incomplete", ([primary] if primary else []) + errors)
        write_shutdown(True)


def main() -> None:
    global _QUIET_DESKTOP
    if len(sys.argv) > 1 and sys.argv[1] == "usage":
        from .usage_cli import main as usage_main

        usage_main(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "desktop":
        from .desktop import main as desktop_main

        desktop_main(sys.argv[2:])
        return
    from .home import default_home

    parser = argparse.ArgumentParser(
        description="Start Personal in the background and open your browser.",
        epilog="Examples: splime-personal; splime-personal --home '/absolute/path/My Personal'; splime-personal --no-browser. Use serve for a foreground technical server. Usage/privacy: splime-personal usage status|on|off|preview|export|send [--home PATH]. Desktop: splime-personal desktop install|launch [--home PATH]",
    )
    parser.add_argument("command", nargs="?", default="open", choices=["serve", "open", "stop", "repair-runtime"])
    parser.add_argument(
        "--home",
        type=Path,
        default=default_home(),
        help="Data directory (default: ~/splime-personal, independent of the current directory)",
    )
    parser.add_argument("--port", type=int, default=18903)
    parser.add_argument("--reserve-bytes", type=int, default=10_737_418_240)
    browser = parser.add_mutually_exclusive_group()
    browser.add_argument(
        "--browser", action="store_true", default=None, help="Open the browser (default for ordinary launch and open)"
    )
    browser.add_argument(
        "--no-browser", dest="browser", action="store_false", help="Start/reuse Personal without opening a browser"
    )
    parser.add_argument("--auto-port", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--native-parent", type=int)
    parser.add_argument(
        "--dispatch-profile", help="Explicit server-owned trusted profile digest; default execution off"
    )
    args = parser.parse_args()
    _QUIET_DESKTOP = args.quiet
    try:
        home = control_home(args.home)
        root_fd = safe_directory(home)
    except (ValueError, OSError, PersonalError) as exc:
        parser.error(f"Cannot use Personal home {args.home}: {exc}. Choose a real directory owned by your user.")
    try:
        if os.fstat(root_fd).st_uid != os.getuid():
            parser.error(f"Personal home {home} belongs to another user. Choose a directory you own.")
        os.fchmod(root_fd, 0o700)
    finally:
        os.close(root_fd)
    if not 1024 <= args.port <= 65535:
        parser.error("--port must be between 1024 and 65535; port 0 is not supported")
    if args.reserve_bytes < 0:
        parser.error("--reserve-bytes must be non-negative")
    if args.command == "open":
        from .desktop import ensure_running, handoff

        try:
            reply = ensure_running(
                home, port=args.port, reserve=args.reserve_bytes, dispatch_profile=args.dispatch_profile
            )
            if args.browser is not False and not args.quiet:
                reply = {**reply, "browser_url": handoff(home)}
            if not args.quiet:
                _show(reply, args.browser is not False)
            return
        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(1, str(exc) + "\n")
    # File lock belongs to control lifecycle, independent of storage's per-TX guard.
    fd = os.open(home / "control.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        os.close(fd)
        raise SystemExit("unsafe_control_lock")
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if args.command == "repair-runtime":
                from .desktop_control import rpc

                print(rpc(home, "repair-runtime"))
                return
            reply = _rpc(home, args.command if args.command != "serve" else "browser" if args.browser else "status")
            if not _QUIET_DESKTOP:
                _show(reply, bool(args.browser))
            return
        if args.command == "stop":
            raise SystemExit("control_unavailable")
        if args.command == "repair-runtime":
            # LocalService holds the same controller lock as serve, restores
            # every runtime, and never replays interrupted work.
            service = LocalService(home, identity(home), reserve_bytes=args.reserve_bytes, task_executor=False)
            try:
                result = service.local_ai.force_stop()
                print(
                    {
                        "models": [
                            {k: m.get(k) for k in ("profile_id", "state", "exit_confirmed")}
                            for m in result.get("models", [result])
                        ]
                    }
                )
                for task in service.task_models.unfinished():
                    if not task.get("end_confirmed"):
                        checked = service.task_models.cancel(task["id"], force=True)
                        print({k: checked.get(k) for k in ("id", "name", "state", "end_confirmed")})
            finally:
                service.close()
            return
        asyncio.run(
            _run(
                home,
                args.port,
                args.reserve_bytes,
                bool(args.browser),
                args.dispatch_profile,
                args.native_parent,
                args.auto_port,
            )
        )
    except (OSError, RuntimeError) as exc:
        # A foreground technical server keeps the requested port. Ordinary
        # launch already selects a free port without affecting another instance.
        if isinstance(exc, OSError) and exc.errno == errno.EADDRINUSE:
            raise SystemExit(
                f"Port {args.port} is already in use. Choose another --port for serve, or start without serve to select a free port automatically."
            ) from None
        # Do not reflect filesystem paths/exception contents.
        raise SystemExit("local_control_unavailable") from None
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
