"""Exact persisted ChatDrafts scopes, including drafts of archived Task turns."""
import re

from .errors import ErrorCode, PersonalError

_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_CHAT = re.compile(
    rf"chat-({_ID})-(?:{_ID}-)?"
    rf"(?:composer-v2|text|media|(?:question|save|name|repeat-[1-9][0-9]*)-{_ID})"
)


def owner(scope):
    match = _CHAT.fullmatch(scope)
    return match.group(1) if match else None


def require_owner(conn, scope):
    chat = owner(scope)
    if chat and not conn.execute("SELECT 1 FROM chats WHERE id=?", (chat,)).fetchone():
        raise PersonalError(ErrorCode.MISSING_ENTITY)


def remove(conn, chat):
    rows = conn.execute("SELECT scope FROM input10 WHERE scope GLOB ?", (f"chat-{chat}-*",)).fetchall()
    conn.executemany("DELETE FROM input10 WHERE scope=?", [(s,) for s, in rows if owner(s) == chat])
