"""Optional separate tray owner. No import or polling in the Personal core."""

import argparse
import fcntl
import json
import os
import sys
import time
from threading import Thread
from pathlib import Path


def indicator_namespace(gi):
    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            return name
        except (ValueError, ImportError):
            continue
    return None


def run(home):
    from .desktop import running, handoff, quit_personal, clean_end
    from .desktop_control import rpc as _rpc
    import webbrowser

    descriptor = os.open(home / "tray.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        # Linux pystray uses AppIndicator through GI when present. No X11-only
        # fallback which could claim a non-existent Ubuntu GNOME tray icon.
        if sys.platform.startswith("linux"):
            try:
                import gi

                if indicator_namespace(gi) is None:
                    raise ValueError("No AppIndicator namespace")
                os.environ["PYSTRAY_BACKEND"] = "appindicator"
            except (ImportError, ValueError):
                print("Tray unavailable: AppIndicator is not installed; the desktop launcher still works.", flush=True)
                return
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            print("Tray unavailable: install the optional splime[desktop] extra; the launcher still works.", flush=True)
            return
        image = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((2, 2, 30, 30), 6, fill="#176e62")
        draw.text((12, 7), "s", fill="white")

        def status(item):
            data = running(home)
            return "Running · " + str(data.get("models_loaded", 0)) + " models loaded" if data else "Stopped"

        def unload(icon, item):
            try:
                result = _rpc(home, "unload")
            except (OSError, RuntimeError):
                icon.notify("Model status could not be confirmed. Open Personal to check.", "splime Personal")
                return
            icon.notify(
                "Models unloaded" if result.get("exit_confirmed") else "Models are busy. Stop active work first.",
                "splime Personal",
            )

        def quit_(icon, item):
            try:
                quit_personal(home)
            except (RuntimeError, OSError) as exc:
                icon.notify(str(exc), "splime Personal")
                return
            icon.stop()

        menu = pystray.Menu(
            pystray.MenuItem("Open splime", lambda *_: webbrowser.open(handoff(home)), default=True),
            pystray.MenuItem(status, lambda *_: None, enabled=False),
            pystray.MenuItem("Unload models", unload),
            pystray.MenuItem("Quit splime", quit_),
        )
        owner = running(home)
        if owner is None:
            print("Tray unavailable: Personal is not running; the launcher still works.", flush=True)
            return

        def setup(icon):
            icon.visible = True

            def watch_end():
                end = os.open(home / "control.lock", os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    fcntl.flock(end, fcntl.LOCK_SH)
                finally:
                    os.close(end)
                if clean_end(home, owner["generation"]):
                    icon.stop()
                else:
                    icon.notify(
                        "Personal stopped without a clean END receipt. Open Diagnostics to check owned processes.",
                        "splime Personal",
                    )

            Thread(target=watch_end, daemon=True, name="tray-core-end").start()

        pystray.Icon("splime", image, "splime Personal", menu).run(setup=setup)
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True, type=Path)
    args = parser.parse_args()
    run(args.home)


if __name__ == "__main__":
    main()
