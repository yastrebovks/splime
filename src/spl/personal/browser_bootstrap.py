"""Owner-only, one-use POST handoff. No credential appears in a URL or argv."""

from html import escape
import os
from pathlib import Path
import stat
import time
from uuid import uuid4


def handoff(home, auth):
    directory = Path(home) / "browser-bootstrap"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("unsafe_browser_bootstrap")
    # Expired bootstrap files contain no usable credential. Bound abandoned
    # handoffs without following links or touching other home data.
    for path in directory.glob("*.html"):
        info = path.lstat()
        if (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and time.time() - info.st_mtime > 120
        ):
            path.unlink()
    path = directory / (uuid4().hex + ".html")
    ticket = auth.issue_ticket()
    fields = {"ticket": ticket, "installation_id": auth.installation, "generation": auth.generation}
    inputs = "".join(
        '<input type="hidden" name="' + k + '" value="' + escape(v, quote=True) + '">' for k, v in fields.items()
    )
    page = (
        '<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
        "<title>Opening splime Personal</title><p>Opening Personal…</p>"
        '<form method="post" action="'
        + escape(auth.origin + "/personal/v1/bootstrap/launcher", quote=True)
        + '">'
        + inputs
        + "<noscript><button>Open Personal</button></noscript></form><script>document.forms[0].submit();</script>"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, page.encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    auth.ticket_files[ticket] = path
    return path.as_uri()
