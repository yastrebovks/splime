"""Closed staged research contracts. Plans/metadata are never network grants."""

from __future__ import annotations
from dataclasses import asdict
import hashlib
from importlib.resources import files
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from typing import Any
from .core import Limits, digest, encoded, require

PARSER_LIMITS = Limits(commands=64, command_bytes=65536)
BASE_CONTRACT: dict[str, Any] = dict(
    version=4,
    package="0.3.5",
    receipt=4,
    recipe=4,
    control=2,
    authorization=3,
    parser="0.1.3",
    sdk="0.5.2.dev7",
    host_sqlite=6,
    incremental_bytes=256 << 20,
    cpu_millicores=1000,
    processes=1,
    disk_cap=384 << 20,
    work_cap_seconds=2400,
    request_credit=4096,
    url_limit=4096,
    query_limit=3072,
    query_fields=32,
    fixture_nonce_limit=64,
    header_credit=16384,
    eof_credit=1,
    head_nodes=4,
    get_attempts=3,
    physical_attempts=48,
    replays=6,
    auth_records=48,
    logical_cap=320 << 20,
    rounded_cap=352 << 20,
    allocated_cap=352 << 20,
    object_cap=600,
    regular_cap=536,
    dir_cap=12,
    index_cap=131072,
    ledger_cap=2 << 20,
    journal_cap=2 << 20,
    state_cap=131072,
    report_cap=1 << 20,
    automatic_retries=0,
    automatic_redirects=0,
)

CONTRACT = dict(BASE_CONTRACT, version=5, package="0.3.6", sdk="0.5.3.dev7", recipe=5, authorization=4)
# ASCII HTTP headers can at most double in JSON (quotes/backslashes). Keep finite
# overhead for selected names, relative Location resolution, exact target and timing.
# Auth also reserves worst-case 12-byte JSON escapes for 256-codepoint revision/approval.
# HTTP/request, SQLite/disk and application credits remain unchanged.
AUTHORIZATION_RECORD_LIMIT = 2 * BASE_CONTRACT["url_limit"] + 24 * 256 + 2048
SELECTED_HEADERS_LIMIT = 2 * BASE_CONTRACT["header_credit"] + 1024
OBSERVATION_RECORD_LIMIT = 2 * SELECTED_HEADERS_LIMIT + 4 * BASE_CONTRACT["url_limit"] + 4096
CONTINUATION_RECORD_LIMIT = 65536
REVALIDATION_HEADERS = {"Cache-Control": "no-cache", "Pragma": "no-cache"}

# New execution records declare their own finite metadata bounds. The v4 base
# descriptor above is immutable and still uses its original payload/version pins.
from .freshness import POLICY as FRESHNESS_POLICY

CONTRACT.update(
    authorization_bytes=AUTHORIZATION_RECORD_LIMIT,
    selected_headers_bytes=SELECTED_HEADERS_LIMIT,
    observation_bytes=OBSERVATION_RECORD_LIMIT,
    continuation_bytes=CONTINUATION_RECORD_LIMIT,
    freshness_policy=FRESHNESS_POLICY,
)
SELECTED_HEADER_NAMES = frozenset(
    (
        "content-length",
        "content-encoding",
        "transfer-encoding",
        "content-range",
        "etag",
        "location",
        "date",
        "age",
        "cache-control",
        "expires",
    )
)


def select_headers(headers: dict[str, str]) -> dict[str, str]:
    selected = {k: v for k, v in headers.items() if k in SELECTED_HEADER_NAMES}
    require(len(encoded(selected)) <= SELECTED_HEADERS_LIMIT, "HEADER_OBSERVATION_BOUND")
    return selected


def observation_bytes(record: dict[str, Any]) -> bytes:
    raw = encoded(record)
    require(len(raw) <= OBSERVATION_RECORD_LIMIT, "OBSERVATION_RECORD_BOUND")
    return raw


def sha(value: Any) -> bool:
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None


def url_policy(url: str, *, fixture: bool = False) -> tuple[str, int, str]:
    require(
        type(url) is str and 0 < len(url) <= CONTRACT["url_limit"] and all(33 <= ord(c) <= 126 for c in url),
        "URL_POLICY",
        blocked=True,
    )
    try:
        p = urlsplit(url)
        require(
            p.scheme == "https"
            and p.hostname is not None
            and p.username is None
            and p.password is None
            and len(p.query) <= CONTRACT["query_limit"]
            and "#" not in url
            and "%" not in p.netloc
            and "\\" not in url
            and (p.port in (None, 443) if not fixture else p.port is None or 1 <= p.port <= 65535),
            "URL_POLICY",
            blocked=True,
        )
        host = p.hostname
        require(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", host) is not None,
            "URL_POLICY",
            blocked=True,
        )
        # Inspection only: never use parsed/decoded fields to rebuild the target.
        # The SDK's existing secret-field/32-field policy is the shared boundary.
        from spl.personal.model_catalog import ModelError, safe_query

        try:
            safe_query(p.query)
        except ModelError:
            require(False, "URL_POLICY", blocked=True)
        return host, p.port or 443, (p.path or "/") + ("?" + p.query if "?" in url else "")
    except ValueError:
        require(False, "URL_POLICY", blocked=True)
        raise AssertionError


def envelope(resources: list[dict[str, Any]]) -> int:
    return sum(
        CONTRACT["get_attempts"] * (r["bytes"] + CONTRACT["eof_credit"])
        + (CONTRACT["head_nodes"] + CONTRACT["get_attempts"]) * connection_credit()
        for r in resources
    )


def connection_credit() -> int:
    return int(CONTRACT["request_credit"]) + int(CONTRACT["header_credit"])


def target_summary(target: str) -> dict[str, Any]:
    """Human view only; authority and observation records retain exact private bytes."""
    try:
        host = urlsplit(target).hostname
    except ValueError:
        host = None
    raw = target.encode("utf-8", errors="replace")
    return dict(sha256=digest(raw), host=host, bytes=len(raw))


def human_view(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: target_summary(v)
            if k in ("url", "target", "location") and isinstance(v, str)
            else human_view(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [human_view(v) for v in value]
    if isinstance(value, str) and "https://" in value.lower():
        return target_summary(value)
    return value


def request_bytes(
    r: dict[str, Any],
    target: str,
    phase: str,
    *,
    validator: str | None = None,
    fixture_nonce: str | None = None,
    revalidation: bool = False,
) -> bytes:
    host, port, path = url_policy(target, fixture=fixture_nonce is not None)
    require(phase in ("headers", "body", "refresh"), "REQUEST_PHASE")
    require(type(revalidation) is bool and (not revalidation or phase == "refresh"), "REQUEST_PROFILE")
    require(
        fixture_nonce is None
        or type(fixture_nonce) is str
        and re.fullmatch(r"[a-zA-Z0-9-]{1,64}", fixture_nonce) is not None,
        "FIXTURE_NONCE_BOUND",
    )
    require(
        r["range"] is None
        or type(r["range"]) is str
        and re.fullmatch(r"bytes=0-[0-9]{1,7}", r["range"]) is not None,
        "REQUEST_RANGE",
    )
    extra = f"Range: {r['range']}\r\n" if phase == "body" and r["range"] else ""
    if phase == "body":
        require(
            type(validator) is str and re.fullmatch(r'"[\x21\x23-\x7e]{1,254}"', validator) is not None,
            "STRONG_VALIDATOR_REQUIRED",
        )
        extra += f"If-Match: {validator}\r\n"
    if revalidation:
        extra += "".join(f"{k}: {v}\r\n" for k, v in REVALIDATION_HEADERS.items())
    nonce = f"X-SPLime-Fixture: {fixture_nonce}\r\n" if fixture_nonce is not None else ""
    result = (
        f"{'GET' if phase == 'body' else 'HEAD'} {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
        "Accept-Encoding: identity\r\nConnection: close\r\n" + nonce + extra + "\r\n"
    ).encode("ascii")
    require(len(result) <= CONTRACT["request_credit"], "REQUEST_HEADER_LIMIT", blocked=True)
    return result


def checked_plan(plan: dict[str, Any], origin: Any = None, *, legacy: bool = False) -> dict[str, Any]:
    require(
        type(plan) is dict
        and set(plan)
        == {
            "version",
            "operation",
            "scope",
            "contract",
            "implementation",
            "resources",
            "budget",
            "disk_cap",
            "strict_physical_disk",
            "strict_host_total",
            "store",
        },
        "UPSTREAM_PLAN",
    )
    require(
        type(plan["store"]) is str
        and Path(plan["store"]).is_absolute()
        and ".." not in Path(plan["store"]).parts
        and len(plan["store"]) <= 2048,
        "UPSTREAM_STORE",
    )
    require(
        type(plan["version"]) is int
        and plan["version"] == (4 if legacy else 5)
        and encoded(plan["contract"]) == encoded(BASE_CONTRACT if legacy else CONTRACT),
        "UPSTREAM_CONTRACT",
        blocked=True,
    )
    require(
        plan["scope"] in ("synthetic", "future-real")
        and type(plan["operation"]) is str
        and re.fullmatch(r"op-[a-f0-9]{32}", plan["operation"]) is not None,
        "UPSTREAM_IDENTITY",
    )
    require(
        plan["strict_physical_disk"] is False and plan["strict_host_total"] is False,
        "STRICT_PROFILE_NOT_PROVEN",
        blocked=True,
    )
    require(type(plan["disk_cap"]) is int and plan["disk_cap"] == CONTRACT["disk_cap"], "UPSTREAM_BOUNDS")
    resources = plan["resources"]
    require(type(resources) is list and 1 <= len(resources) <= 6, "UPSTREAM_RESOURCES")
    ids, urls, archives = set(), set(), 0
    for r in resources:
        require(
            type(r) is dict
            and set(r)
            == {
                "id",
                "kind",
                "url",
                "revision",
                "bytes",
                "full_bytes",
                "full_sha256",
                "entry",
                "range",
                "provenance",
            },
            "UPSTREAM_RESOURCE",
        )
        require(
            type(r["id"]) is str
            and re.fullmatch(r"payload-[0-5]", r["id"]) is not None
            and r["id"] not in ids
            and r["url"] not in urls,
            "UPSTREAM_RESOURCE_ID",
        )
        ids.add(r["id"])
        urls.add(r["url"])
        url_policy(r["url"], fixture=plan["scope"] == "synthetic")
        require(
            r["kind"] in ("archive", "gguf")
            and type(r["bytes"]) is int
            and 0 < r["bytes"] <= (16548497 if r["kind"] == "archive" else 4194304)
            and type(r["full_bytes"]) is int
            and r["bytes"] <= r["full_bytes"] < 2**63
            and sha(r["full_sha256"]),
            "UPSTREAM_RESOURCE_PIN",
        )
        require(
            type(r["revision"]) is str
            and 0 < len(r["revision"]) <= 256
            and type(r["provenance"]) is dict
            and len(encoded(r["provenance"])) <= 4096,
            "UPSTREAM_PROVENANCE",
        )
        require(r["entry"] is None or type(r["entry"]) is str and len(r["entry"]) <= 240, "UPSTREAM_ENTRY")
        require(
            r["range"] == (f"bytes=0-{r['bytes'] - 1}" if r["kind"] == "gguf" else None), "UPSTREAM_RANGE"
        )
        if r["kind"] == "archive":
            archives += 1
            require(r["bytes"] == r["full_bytes"], "UPSTREAM_ARCHIVE")
    require(
        archives <= 1 and (plan["scope"] == "synthetic" or len(resources) == 6 and archives == 1),
        "UPSTREAM_RESOURCE_SET",
    )
    require(type(plan["budget"]) is int and 0 <= plan["budget"] <= envelope(resources), "UPSTREAM_BUDGET")
    impl = plan["implementation"]
    require(
        type(impl) is dict
        and set(impl) == {"research_payload", "sdk_payload", "research_wheel_sha256", "sdk_wheel_sha256"}
        and sha(impl["research_wheel_sha256"])
        and sha(impl["sdk_wheel_sha256"]),
        "IMPLEMENTATION_BINDING",
    )
    for k in ("research_payload", "sdk_payload"):
        require(
            type(impl[k]) is dict
            and 1 <= len(impl[k]) <= 256
            and all(
                type(n) is str and not Path(n).is_absolute() and ".." not in Path(n).parts and sha(h)
                for n, h in impl[k].items()
            ),
            "IMPLEMENTATION_BINDING",
        )
    require(len(encoded(plan)) <= 65536, "UPSTREAM_PLAN_SIZE")
    return json.loads(encoded(plan))


def plan_hash(plan: dict[str, Any], origin: Any = None) -> str:
    return digest(
        encoded(
            {
                "domain": "splime-staged-research/" + str(plan["version"]),
                "plan": plan,
                "parser_limits": asdict(PARSER_LIMITS),
            }
        )
    )


def verify_implementation(plan: dict[str, Any]) -> dict[str, str]:
    """Same relative payload hashes on source and installed; never imports model code."""
    result = {}
    for package, key in (("splime_research06", "research_payload"), ("spl", "sdk_payload")):
        root = Path(str(files(package)))
        actual = {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*")
            if p.is_file() and not p.is_symlink() and p.suffix != ".pyc" and "__pycache__" not in p.parts
        }
        require(actual == plan["implementation"][key], "IMPLEMENTATION_COVERAGE", blocked=True)
        for rel, expected in plan["implementation"][key].items():
            p = root / rel
            require(
                not p.is_symlink() and p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == expected,
                "IMPLEMENTATION_DRIFT",
                blocked=True,
            )
            result[package + "/" + rel] = str(p)
    return result


def legacy_authorization(
    plan: dict[str, Any],
    resource: dict[str, Any],
    phase: str,
    target: str,
    *,
    observation: str | None = None,
    approval: str,
) -> dict[str, Any]:
    require(
        phase in ("headers", "body") and type(approval) is str and 1 <= len(approval) <= 256,
        "AUTHORIZATION_APPROVAL",
    )
    url_policy(target, fixture=plan["scope"] == "synthetic")
    require(
        (phase == "headers" and target == resource["url"] and observation is None)
        or sha(observation)
        and (phase == "body" or target != resource["url"]),
        "AUTHORIZATION_OBSERVATION",
    )
    return dict(
        version=3,
        plan_digest=plan_hash(plan),
        operation=plan["operation"],
        scope=plan["scope"],
        resource=resource["id"],
        revision=resource["revision"],
        phase=phase,
        target=target,
        range=resource["range"] if phase == "body" else None,
        observation=observation,
        approval=approval,
    )


def authorization(
    plan: dict[str, Any],
    resource: dict[str, Any],
    phase: str,
    target: str,
    *,
    observation: str | None = None,
    approval: str,
    continuation: str | None = None,
    prior_attempt: int | None = None,
    revalidation: bool = False,
) -> dict[str, Any]:
    require(
        phase in ("headers", "body", "refresh") and type(approval) is str and 1 <= len(approval) <= 256,
        "AUTHORIZATION_APPROVAL",
    )
    url_policy(target, fixture=plan["scope"] == "synthetic")
    require(continuation is None or sha(continuation), "AUTHORIZATION_CONTINUATION")
    require(plan["version"] != 4 or sha(continuation), "CONTINUATION_REQUIRED", blocked=True)
    require(type(revalidation) is bool and (not revalidation or phase == "refresh"), "REQUEST_PROFILE")
    if phase == "refresh":
        require(
            sha(continuation)
            and target == resource["url"]
            and sha(observation)
            and type(prior_attempt) is int
            and prior_attempt > 0,
            "REFRESH_BINDING",
        )
    else:
        require(prior_attempt is None and not revalidation, "REFRESH_BINDING")
        require(
            phase == "headers"
            and target == resource["url"]
            and observation is None
            or sha(observation)
            and (phase == "body" or target != resource["url"]),
            "AUTHORIZATION_OBSERVATION",
        )
    value = dict(
        version=4,
        plan_digest=plan_hash(plan),
        operation=plan["operation"],
        scope=plan["scope"],
        resource=resource["id"],
        revision=resource["revision"],
        phase=phase,
        target=target,
        range=resource["range"] if phase == "body" else None,
        observation=observation,
        approval=approval,
        continuation=continuation,
        prior_attempt=prior_attempt,
        request_headers=dict(REVALIDATION_HEADERS) if revalidation else {},
    )
    require(len(encoded(value)) <= AUTHORIZATION_RECORD_LIMIT, "AUTHORIZATION_RECORD_BOUND")
    return value
