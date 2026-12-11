"""Small user-owned launchers. No system installer or embedded browser required."""

from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import plistlib
import platform
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import time
import webbrowser


def paths(home, user_home=None, system=None):
    root = Path(user_home or Path.home()).absolute()
    system = system or platform.system()
    suffix = hashlib.sha256(str(home).encode()).hexdigest()[:8]
    if system == "Darwin":
        launcher = root / "Applications" / ("splime Personal " + suffix + ".app")
        return (
            launcher,
            launcher / "Contents/MacOS/splime",
            root / "Library/LaunchAgents" / ("io.splime.personal." + suffix + ".plist"),
        )
    if system == "Linux":
        launcher = root / ".local/share/applications" / ("splime-personal-" + suffix + ".desktop")
        return launcher, root / ".local/share/splime" / suffix / "launch", root / ".config/autostart" / launcher.name
    raise ValueError("Desktop integration is supported on macOS and Linux. Windows is not supported.")


def _write(path, data, mode=0o600):
    from .database import safe_directory

    fd = safe_directory(path.parent.absolute())
    os.close(fd)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, mode)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("The launcher file must belong exclusively to your user.")
        os.ftruncate(descriptor, 0)
        os.write(descriptor, data)
        os.fchmod(descriptor, mode)
    finally:
        os.close(descriptor)


def install(home, *, user_home=None, system=None, python=None):
    from .registry_mcp_config import stable_python
    from .launcher import control_home

    home = control_home(Path(home))
    interpreter = stable_python(python)
    launcher, entry, auto = paths(home, user_home, system)
    config = entry.parent / "desktop.json"
    if config.exists() and json.loads(config.read_text()).get("home") != str(home):
        raise ValueError("This launcher belongs to another Personal home.")
    command = [interpreter, "-m", "spl.personal.launcher", "desktop", "launch", "--home", str(home)]
    _write(entry, ("#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n').encode(), 0o700)
    _write(config, json.dumps({"home": str(home), "python": interpreter, "launcher": str(launcher)}).encode())
    from importlib.resources import files

    svg = files("spl.personal").joinpath("console/assets/logo.svg").read_bytes()
    if (system or platform.system()) == "Darwin":
        _write(
            launcher / "Contents/Info.plist",
            plistlib.dumps(
                {
                    "CFBundleName": "splime Personal",
                    "CFBundleIdentifier": "io.splime.personal." + launcher.stem.rsplit(" ", 1)[-1],
                    "CFBundleExecutable": "splime",
                    "CFBundlePackageType": "APPL",
                    "LSUIElement": False,
                }
            ),
        )
        _write(launcher / "Contents/Resources/splime.svg", svg)
    else:
        icon = entry.parent / "splime.svg"
        _write(icon, svg)
        # Desktop Entry quoting is distinct from shell quoting; executable is our
        # fixed script, with no interpolation of user-controlled CLI arguments.
        quoted = (
            '"'
            + str(entry)
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("`", "\\`")
            .replace("$", "\\$")
            .replace("%", "%%")
            + '"'
        )
        _write(
            launcher,
            (
                "[Desktop Entry]\nType=Application\nName=splime Personal\nComment=Local functions, models and chat\nExec="
                + quoted
                + "\nIcon="
                + str(icon)
                + "\nTerminal=false\nCategories=Development;Utility;\n"
            ).encode(),
        )
    return {"installed": True, "launcher": str(launcher), "entrypoint": str(entry), "autostart": auto.exists()}


def uninstall(home, *, user_home=None, system=None):
    launcher, entry, auto = paths(home, user_home, system)
    config = entry.parent / "desktop.json"
    if not config.is_file():
        return {"installed": False}
    saved = json.loads(config.read_text())
    if saved.get("home") != str(Path(home).absolute()):
        raise ValueError("This launcher belongs to another home.")
    set_autostart(home, False, user_home=user_home, system=system)
    # Remove only this generated integration, never the Personal home or models.
    if (system or platform.system()) == "Darwin":
        for child in [entry, config, launcher / "Contents/Info.plist", launcher / "Contents/Resources/splime.svg"]:
            child.unlink(missing_ok=True)
        for folder in [entry.parent, launcher / "Contents/Resources", launcher / "Contents", launcher]:
            try:
                folder.rmdir()
            except OSError:
                pass  # Retain any unrelated owner files.
    else:
        launcher.unlink(missing_ok=True)
        for child in [entry, config, entry.parent / "splime.svg"]:
            child.unlink(missing_ok=True)
        try:
            entry.parent.rmdir()
        except OSError:
            pass
    return {"installed": False}


def status(home):
    launcher, entry, auto = paths(home)
    return {"installed": launcher.exists(), "launcher": str(launcher), "autostart": auto.exists()}


def set_autostart(home, enabled, *, user_home=None, system=None):
    launcher, entry, target = paths(home, user_home, system)
    if not enabled:
        target.unlink(missing_ok=True)
        return {"autostart": False}
    if not launcher.exists():
        raise ValueError("Install the desktop launcher before enabling autostart.")
    if (system or platform.system()) == "Darwin":
        config = json.loads((entry.parent / "desktop.json").read_text())
        _write(
            target,
            plistlib.dumps(
                {
                    "Label": target.stem,
                    "ProgramArguments": [
                        config["python"],
                        "-m",
                        "spl.personal.launcher",
                        "desktop",
                        "launch",
                        "--home",
                        str(home),
                        "--background",
                    ],
                    "RunAtLoad": True,
                }
            ),
        )
    else:
        data = launcher.read_text().replace("\nTerminal=false", " --background\nTerminal=false")
        _write(target, data.encode())
    return {"autostart": True}


def running(home):
    from .desktop_control import rpc as _rpc

    try:
        return _rpc(home, "status")
    except (OSError, RuntimeError, ValueError):
        return None


def ensure_running(home, *, port=18903, reserve=10_737_418_240, dispatch_profile=None):
    from .launcher import control_home
    from .database import safe_directory
    from .registry_mcp_config import stable_python

    home = control_home(Path(home))
    fd = safe_directory(home)
    try:
        if os.fstat(fd).st_uid != os.getuid():
            raise ValueError("Personal home must belong to your user.")
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    descriptor = os.open(home / "desktop-start.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Unsafe Personal startup lock.")
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        current = running(home)
        if current:
            return current
        log = os.open(home / "personal.log", os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(log)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise ValueError("Unsafe Personal log.")
            os.fchmod(log, 0o600)
            child = subprocess.Popen(
                [
                    stable_python(),
                    "-m",
                    "spl.personal.launcher",
                    "serve",
                    "--home",
                    str(home),
                    "--port",
                    str(port),
                    "--auto-port",
                    "--reserve-bytes",
                    str(reserve),
                    "--quiet",
                    *(["--dispatch-profile", dispatch_profile] if dispatch_profile else []),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            os.close(log)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            current = running(home)
            if current:
                return current
            if child.poll() is not None:
                raise RuntimeError("Personal could not start. Review personal.log in its home.")
            time.sleep(0.1)
        raise RuntimeError("Personal startup timed out. Review personal.log; no second server was started.")
    finally:
        os.close(descriptor)


def handoff(home):
    from .desktop_control import rpc as _rpc

    ensure_running(home)
    value = _rpc(home, "browser")
    return value["browser_url"]


def open_window(url):
    try:
        import webview
    except ImportError:
        webbrowser.open(url)
        return
    logger = logging.getLogger("pywebview")
    disabled = logger.disabled
    logger.disabled = True
    try:
        webview.create_window("splime Personal", url, width=1200, height=800, min_size=(375, 600))
        webview.start()
    except (RuntimeError, OSError, ImportError, webview.WebViewException):
        webbrowser.open(url)
    finally:
        logger.disabled = disabled


def clean_end(home, generation):
    try:
        descriptor = os.open(home / "desktop-shutdown.json", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or info.st_mode & 0o077
            ):
                return False
            raw = os.read(descriptor, 4097)
            return len(raw) <= 4096 and json.loads(raw) == {"generation": generation, "end_confirmed": True}
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        return False


def quit_personal(home, seconds=30):
    from .desktop_control import rpc as _rpc

    reply = _rpc(home, "stop")
    deadline = time.monotonic() + seconds
    descriptor = os.open(home / "control.lock", os.O_RDWR | os.O_NOFOLLOW)
    try:
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not clean_end(home, reply["generation"]):
                    raise RuntimeError(
                        "Shutdown END is not confirmed. Review personal.log and Diagnostics; no clean exit was claimed."
                    )
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Shutdown END is not confirmed. Personal is still stopping; it was not killed.")
                time.sleep(0.1)
    finally:
        os.close(descriptor)


def start_tray(home):
    # Dedicated process; a lock in tray.py prevents duplicate icons on reclick.
    log = os.open(home / "desktop.log", os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        subprocess.Popen(
            [sys.executable, "-m", "spl.personal.tray", "--home", str(home)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        os.close(log)


def main(argv):
    parser = argparse.ArgumentParser(description="Install and launch splime Personal for this user.")
    parser.add_argument("action", choices=["install", "uninstall", "launch"])
    from .home import default_home

    parser.add_argument("--home", type=Path, default=default_home(), help="Data directory (default: ~/splime-personal)")
    parser.add_argument("--background", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "install":
            print(json.dumps(install(args.home)))
        elif args.action == "uninstall":
            print(json.dumps(uninstall(args.home)))
        else:
            home = args.home.absolute()
            ensure_running(home)
            start_tray(home)
            if not args.background:
                open_window(handoff(home))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, str(exc) + "\n")
