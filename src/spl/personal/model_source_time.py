"""Finite freshness check for observed signed CDN redirects, before follow."""

import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import time
from urllib.parse import parse_qs, urlsplit
from .model_catalog import ModelError


def fresh_redirect(url: str, headers: dict[str, str]) -> None:
    q = parse_qs(urlsplit(url).query, keep_blank_values=True, max_num_fields=32)
    bounds: list[float] = []
    try:
        for key, values in q.items():
            if key in {"Expires", "Policy", "X-Amz-Date", "X-Amz-Expires", "se", "ske", "jwt"} and len(values) != 1:
                raise ValueError
        if "Expires" in q:
            bounds.append(float(int(q["Expires"][0])))
        if "se" in q:
            bounds.append(datetime.fromisoformat(q["se"][0].replace("Z", "+00:00")).timestamp())
        if "X-Amz-Date" in q:
            bounds.append(
                datetime.strptime(q["X-Amz-Date"][0], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()
                + int(q["X-Amz-Expires"][0])
            )
        if "Policy" in q:
            raw = q["Policy"][0].replace("-", "+").replace("_", "=").replace("~", "/")
            policy = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)))
            for statement in policy["Statement"]:
                condition = statement["Condition"]["DateLessThan"]
                keys = set(condition)
                if keys not in ({"EpochTime"}, {"AWS:EpochTime"}):
                    raise ValueError
                bounds.append(float(condition[next(iter(keys))]))
        if "jwt" in q:
            raw = q["jwt"][0].split(".")[1]
            bounds.append(float(json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))["exp"]))
        signed = bool(set(q) & {"Expires", "Policy", "Signature", "X-Amz-Signature", "sig", "jwt"})
        if signed:
            date = parsedate_to_datetime(headers["date"]).timestamp()
            age = int(headers.get("age", "0"))
            if age < 0 or abs(time.time() - date - age) > 10 or not bounds or min(bounds) - time.time() <= 37:
                raise ValueError
    except (ValueError, KeyError, TypeError, IndexError, OverflowError):
        raise ModelError("source_expiry_unknown_or_stale") from None
