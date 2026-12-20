"""Per-home interface languages. Catalogs are local data, never executable assets."""
import re
import unicodedata

from .database import decode, encode
from .local_python.service import PythonFailure

BUILTIN = ("en", "ru")
MAX_BYTES = 384 * 1024
MAX_PACKS = 32
_LOCALE = re.compile(r"[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-[A-Z]{2}|-[0-9]{3})?")
_SLOT = re.compile(r"\{[a-zA-Z_]+\}")


def _invalid():
    raise PythonFailure("invalid_language_pack", 422, "Choose a valid Personal language pack.")


def _plain(text):
    # Some UI labels also occur in quoted attributes. Accept text only.
    return (isinstance(text, str) and 0 < len(text) <= 4096 and text.strip()
            and not any(c in '<>&"\'' or unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in text))


def validate_pack(pack):
    if (not isinstance(pack, dict) or set(pack) != {"version", "locale", "strings"}
            or type(pack["version"]) is not int or pack["version"] != 1):
        _invalid()
    locale, strings = pack["locale"], pack["strings"]
    if (not isinstance(locale, str) or not _LOCALE.fullmatch(locale)
            or locale.split("-")[0] in (*BUILTIN, "und", "zxx")
            or not isinstance(strings, dict) or not 1 <= len(strings) <= 4096):
        _invalid()
    for source, target in strings.items():
        if (not isinstance(source, str) or not source.strip() or len(source) > 4096
                or source in {"__proto__", "constructor", "prototype"}
                or any(unicodedata.category(c) == "Cs" for c in source)
                or not _plain(target) or sorted(_SLOT.findall(source)) != sorted(_SLOT.findall(target))):
            _invalid()
    if len(encode(pack).encode("utf-8")) > MAX_BYTES:
        _invalid()
    return locale


def languages(store, change=None):
    """Snapshot, select or install and select. Update both records in one transaction."""
    with store.transaction() as conn:
        def read(key, default):
            row = conn.execute("SELECT body FROM experience WHERE id=?", (key,)).fetchone()
            return decode(row[0]) if row else default

        def write(key, value):
            conn.execute("INSERT INTO experience VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                         (key, encode(value)))

        index = read("interface_languages", {"selected": "en", "installed": []})
        installed = index["installed"]
        if change is not None:
            if not isinstance(change, dict):
                _invalid()
            if set(change) == {"install"}:
                pack = change["install"]
                code = validate_pack(pack)
                if code not in installed:
                    if len(installed) >= MAX_PACKS:
                        raise PythonFailure("language_limit", 422, "The language pack limit has been reached.")
                    installed.append(code)
                write("interface_pack." + code, pack["strings"])
            elif set(change) == {"select"} and change["select"] in (*BUILTIN, *installed):
                code = change["select"]
            else:
                _invalid()
            index["selected"] = code
            write("interface_languages", index)
        selected = index["selected"]
        strings = read("interface_pack." + selected, {}) if selected in installed else {}
        return {**index, "strings": strings}
