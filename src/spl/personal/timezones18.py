"""Explicit, byte-pinned installation tzdb. Never consult the host TZPATH."""

from importlib.resources import files
from io import BytesIO
import hashlib
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def rules(name: str) -> tuple[ZoneInfo, dict]:
    try:
        import tzdata

        index = json.loads(files(__package__).joinpath("timezones18.json").read_bytes())
        if (tzdata.__version__, tzdata.IANA_VERSION) != (index["version"], index["iana_version"]):
            raise ValueError("tzdb_version_mismatch")
        if not isinstance(name, str) or name not in index["zones"]:
            raise ValueError("unlisted_timezone")
        raw = files("tzdata.zoneinfo").joinpath(*name.split("/")).read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        if not raw.startswith(b"TZif") or len(raw) > 65536 or actual != index["zones"][name]:
            raise ValueError("tzdb_integrity_mismatch")
        pin = {k: index[k] for k in ("provider", "version", "iana_version", "inventory_sha256")}
        pin.update(zone=name, tzif_sha256=actual)
        return ZoneInfo.from_file(BytesIO(raw), key=name), pin
    except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
        raise ZoneInfoNotFoundError("pinned_installation_timezone_unavailable") from exc


def zone(name: str) -> ZoneInfo:
    return rules(name)[0]
