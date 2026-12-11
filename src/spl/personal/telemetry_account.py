"""Explicit owner-driven Console authorization; no background account polling.

Only the native owner sees the PKCE verifier and narrow capability. The browser
receives a short-lived request ID and ordinary Console URL. Existing collector
installation + account proofs remain the authority for every management action.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from .local_python.service import PythonFailure
from .telemetry_delivery import NoRedirect, collector_origin, manage

CONTRACT = "spl.telemetry.account_authorization.v1"
SCOPES = {
    "claim": "telemetry:claim",
    "unlink": "telemetry:claim",
    "history": "telemetry:history",
    "export": "telemetry:account:export",
    "delete": "telemetry:account:delete",
}


def pending_reviews(t):
    """Bound active reviews separately from small replay receipts.

    Export proofs remain usable for pagination until expiry. A completed page
    stream does not consume an unfinished authorization slot; its read-only
    proof is retained with the same bounded, recent completion cache.
    """
    pending = {k: v for k, v in getattr(t, "account_pending", {}).items() if v["expires_at"] > time.time()}
    completed = [k for k, v in pending.items() if v.get("completed") or "receipt" in v]
    for key in completed[:-8]:
        pending.pop(key)
    t.account_pending = pending
    return pending


def request(origin, path, body=None):
    """Bounded JSON transport to a single explicit authority, without redirects."""
    headers = {"Accept": "application/json", "Cache-Control": "no-store"}
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body, allow_nan=False).encode()
    req = Request(origin + path, data=payload, headers=headers, method="POST" if payload is not None else "GET")
    try:
        with build_opener(NoRedirect).open(req, timeout=5) as response:
            raw = response.read(2**20 + 1)
            if len(raw) > 2**20:
                raise PythonFailure(
                    "authorization_unavailable", 502, "The account authority returned an oversized response."
                )
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError("shape")
            return value
    except HTTPError as error:
        status = error.code
        error.close()
        code = (
            "unsupported"
            if status == 404
            else "authorization_expired"
            if status == 410
            else "authorization_denied"
            if status == 403
            else "authorization_unavailable"
        )
        raise PythonFailure(
            code,
            409 if status < 500 else 503,
            "Account authorization is unavailable or expired. Start again explicitly; local work and sharing settings are kept.",
        ) from None
    except (URLError, TimeoutError, OSError):
        raise PythonFailure(
            "connection_lost",
            503,
            "The account authority could not be reached. Local work and sharing settings are kept.",
        ) from None
    except (ValueError, TypeError, RecursionError):
        raise PythonFailure(
            "authorization_unavailable", 502, "The account authority returned an unsupported response."
        ) from None


def start(t, value):
    if not isinstance(value, dict) or set(value) - {
        "server_origin",
        "action",
        "historical_from",
        "historical_to",
        "historical_consent",
        "delete_consent",
    }:
        raise PythonFailure("invalid_schema", 422, "Choose a supported account action.")
    action = value.get("action", "claim")
    if not isinstance(action, str) or action not in SCOPES:
        raise PythonFailure("invalid_schema", 422, "Choose a supported account action.")
    origin = collector_origin(value.get("server_origin"))
    if not t.status()["collector_origin"]:
        raise PythonFailure(
            "collector_not_configured",
            409,
            "Configure the independent statistics collector in Advanced diagnostics before connecting an account. Sharing and local work are unchanged.",
        )
    discovery = request(origin, "/telemetry-authority/v1/discovery")
    authorization = discovery.get("authorization")
    if (
        not isinstance(authorization, dict)
        or authorization.get("contract") != CONTRACT
        or authorization.get("start_path") != "/telemetry-authority/v1/authorize"
        or authorization.get("code_challenge_method") != "S256"
        or SCOPES[action] not in authorization.get("scopes", [])
    ):
        raise PythonFailure(
            "unsupported",
            409,
            "This Server does not support Connect account. Update the Server or use local Personal without an account.",
        )
    state = t.status()
    association = state["association"]
    revision = association["revision"]
    if action in {"unlink", "history"} and association["state"] != "linked":
        raise PythonFailure("account_unlinked", 409, "Connect an account before this action.")
    extra = {}
    if action == "history":
        from datetime import datetime

        try:
            begin, end = (
                datetime.fromisoformat(value[k].replace("Z", "+00:00")) for k in ("historical_from", "historical_to")
            )
            if (
                value.get("historical_consent") is not True
                or begin.tzinfo is None
                or end.tzinfo is None
                or begin >= end
            ):
                raise ValueError("interval")
        except (KeyError, ValueError, TypeError, AttributeError):
            raise PythonFailure(
                "invalid_schema", 422, "Choose the anonymous interval and explicitly approve its association."
            ) from None
        extra = {k: value[k] for k in ("historical_from", "historical_to")}
    if action == "delete" and value.get("delete_consent") is not True:
        raise PythonFailure("invalid_schema", 422, "Explicitly approve deletion of collected data.")
    with t.lock:
        if sum(not (v.get("completed") or "receipt" in v) for v in pending_reviews(t).values()) >= 8:
            raise PythonFailure("authorization_busy", 429, "Finish or wait for the existing account reviews to expire.")
    nonce = None
    if action in {"claim", "unlink"}:
        if action == "claim" and association["state"] == "linked":
            raise PythonFailure(
                "account_linked",
                409,
                "Unlink the current account before connecting another. Previous account history is kept separate.",
            )
        challenge = manage(t, {"action": "challenge", "expected_binding_revision": revision})
        nonce = challenge.get("nonce")
        revision = challenge.get("expected_binding_revision", challenge.get("binding_revision", revision))
    with t.lock:
        with t.store.transaction() as c:
            installation = t._read(c)["telemetry_installation_id"]
    verifier = secrets.token_urlsafe(48)
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    result = request(
        origin,
        authorization["start_path"],
        {
            "scope": SCOPES[action],
            "operation": action,
            "installation_id": installation,
            "code_challenge": digest,
            "code_challenge_method": "S256",
            **({"nonce": nonce} if nonce else {}),
        },
    )
    rid = result.get("request_id")
    url = result.get("authorization_url")
    console = authorization.get("console_url")
    if (
        not isinstance(rid, str)
        or not re.fullmatch("[A-Za-z0-9_-]{20,100}", rid)
        or not isinstance(console, str)
        or url != console + "#telemetry-connect/" + rid
    ):
        raise PythonFailure(
            "authorization_unavailable", 502, "The account authority returned an invalid authorization link."
        )
    parts = urlsplit(console)
    if (
        parts.scheme not in {"https", "http"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or parts.scheme == "http"
        and parts.hostname not in {"localhost", "127.0.0.1", "::1"}
    ):
        raise PythonFailure("authorization_unavailable", 502, "The Console authorization address is unsafe.")
    with t.lock:
        pending = pending_reviews(t)
        if sum(not (v.get("completed") or "receipt" in v) for v in pending.values()) >= 8:
            raise PythonFailure("authorization_busy", 429, "Finish or wait for the existing account reviews to expire.")
        pending[rid] = {
            "origin": origin,
            "verifier": verifier,
            "nonce": nonce,
            "action": action,
            "revision": revision,
            "installation": installation,
            "collector_origin": state["collector_origin"],
            "issuer": discovery.get("issuer"),
            "expires_at": time.time()
            + min(300, max(1, result["expires_in"] if type(result.get("expires_in")) is int else 300)),
            "extra": extra,
        }
        t.account_pending = pending
    return {"request_id": rid, "authorization_url": url, "action": action, "status": "awaiting_authorization"}


def complete(t, value):
    if (
        not isinstance(value, dict)
        or set(value) - {"request_id", "cursor"}
        or not isinstance(value.get("request_id"), str)
        or not re.fullmatch("[A-Za-z0-9_-]{20,100}", value["request_id"])
    ):
        raise PythonFailure("invalid_schema", 422, "Use the account review opened by this Personal instance.")
    rid = value.get("request_id")
    with t.lock:
        pending = getattr(t, "account_pending", {}).get(rid)
        if pending is None or pending["expires_at"] <= time.time():
            raise PythonFailure(
                "authorization_expired", 409, "This account review expired. Start Connect account again."
            )
        if "receipt" in pending:
            return pending["receipt"]
        with t.store.transaction() as c:
            s = t._read(c)
        if (s["telemetry_installation_id"], s["collector_origin"], s["binding_revision"]) != (
            pending["installation"],
            pending["collector_origin"],
            pending["revision"],
        ):
            raise PythonFailure(
                "binding_conflict", 409, "The account association changed. Refresh and review it again."
            )
        proof = pending.get("proof") or request(
            pending["origin"],
            "/telemetry-authority/v1/authorize/" + rid + "/exchange",
            {"code_verifier": pending["verifier"]},
        )
        if proof.get("status") == "awaiting_authorization":
            return {"request_id": rid, "status": "awaiting_authorization"}
        if (
            proof.get("status") != "approved"
            or proof.get("scope") != SCOPES[pending["action"]]
            or proof.get("request_id") != rid
            or proof.get("issuer") != pending["issuer"]
            or proof.get("operation", pending["action"]) != pending["action"]
            or not isinstance(proof.get("capability"), str)
        ):
            raise PythonFailure(
                "authorization_denied", 403, "Account authorization was not confirmed. No association was changed."
            )
        pending["proof"] = proof
        result = manage(
            t,
            {
                "action": pending["action"],
                "capability": proof["capability"],
                "expected_binding_revision": pending["revision"],
                **({"nonce": pending["nonce"]} if pending["nonce"] else {}),
                **(
                    {"cursor": value["cursor"]}
                    if pending["action"] == "export" and value.get("cursor") is not None
                    else {}
                ),
                **pending["extra"],
            },
        )
        if pending["action"] in {"claim", "unlink"}:
            with t.store.transaction() as c:
                state = t._read(c)
                state["account_label"] = proof.get("account") if pending["action"] == "claim" else None
                t._write(c, state)
        receipt = {
            "request_id": rid,
            "status": "completed",
            "action": pending["action"],
            "result": result,
            "privacy": t.status(),
        }
        pending.pop("verifier", None)
        if pending["action"] != "export":
            pending["receipt"] = receipt
            pending["completed"] = True
            pending.pop("proof", None)
        else:
            pending["completed"] = result.get("next_cursor") is None
        pending_reviews(t)
        return receipt
