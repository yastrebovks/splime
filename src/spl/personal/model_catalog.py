"""One bounded bundled catalog; immutable identities use existing metadata rows."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from importlib.resources import files
import json
from pathlib import Path
import sqlite3
from typing import Any, cast, Callable
from urllib.parse import parse_qsl, urlsplit

from jsonschema import Draft202012Validator
from referencing import Registry

from .database import decode, encode
from .errors import PersonalError
from .validation import canonical, digest, loads, new_id, timestamp, utc_now, validate


class ModelError(Exception):
    """Closed public diagnostic, never arbitrary source text/URLs or local paths."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def bundle_digest(artifacts: list[dict[str, Any]]) -> str:
    return digest(
        sorted(
            [{k: f[k] for k in ("name", "roles", "sha256", "bytes", "format")} for f in artifacts],
            key=lambda f: f["name"],
        )
    )


def metadata_url(value: str) -> None:
    try:
        u = urlsplit(value)
        if u.scheme != "https" or not u.hostname or u.username or u.password or u.fragment or u.port not in (None, 443):
            raise ValueError
        if any(ord(c) < 33 or ord(c) > 126 for c in value):
            raise ValueError
        safe_query(u.query)
    except ValueError:
        raise ModelError("source_denied") from None


def safe_query(query: str) -> None:
    try:
        for name, _ in parse_qsl(query, keep_blank_values=True, max_num_fields=32, encoding="utf-8", errors="strict"):
            if "%" in name or name.casefold() in {
                "token",
                "access_token",
                "auth",
                "authorization",
                "password",
                "api_key",
                "key",
            }:
                raise ValueError
    except (ValueError, UnicodeError):
        raise ModelError("source_denied") from None


def validate_catalog(raw: bytes, previous: dict[str, Any] | None = None, *, fixture: bool = False) -> dict[str, Any]:
    try:
        return _validate_catalog(raw, previous, fixture=fixture)
    except PersonalError:
        raise ModelError("catalog_schema_invalid") from None


def _validate_catalog(raw: bytes, previous: dict[str, Any] | None = None, *, fixture: bool = False) -> dict[str, Any]:
    value = loads(raw)
    validator = Draft202012Validator(
        json.loads(files("spl.personal").joinpath("model-catalog-v1.json").read_text()), registry=Registry()
    )
    if not validator.is_valid(value):
        raise ModelError("catalog_schema_invalid")
    if value["digest"] != digest({k: v for k, v in value.items() if k != "digest"}):
        raise ModelError("catalog_digest_invalid")
    if timestamp(value["published_at"]) > timestamp(utc_now()) + timedelta(seconds=300):
        raise ModelError("catalog_time_invalid")
    seen: set[str] = set()
    global_hashes: dict[str, int] = {}
    for entry in value["entries"]:
        if entry["id"] in seen:
            raise ModelError("catalog_duplicate")
        seen.add(entry["id"])
        for k in ("model_card", "license_url"):
            metadata_url(entry["provenance"][k])
        timestamp(entry["provenance"]["checked_at"])
        candidate = entry["candidate"]
        if candidate and candidate["runtime_distribution"]:
            distribution = candidate["runtime_distribution"]
            metadata_url(distribution["url"])
            if (
                distribution["sha256"] in global_hashes
                and global_hashes[distribution["sha256"]] != distribution["bytes"]
            ):
                raise ModelError("catalog_duplicate")
            global_hashes[distribution["sha256"]] = distribution["bytes"]
        technical = entry["technical"]
        artifact_rows = technical["files"] if technical else entry["candidate"]["files"]
        names: set[str] = set()
        hashes: dict[str, int] = {}
        for artifact in artifact_rows:
            if artifact["name"] in names or (
                artifact["sha256"] in hashes and hashes[artifact["sha256"]] != artifact["bytes"]
            ):
                raise ModelError("catalog_duplicate")
            names.add(artifact["name"])
            hashes[artifact["sha256"]] = artifact["bytes"]
            if artifact["sha256"] in global_hashes and global_hashes[artifact["sha256"]] != artifact["bytes"]:
                raise ModelError("catalog_duplicate")
            global_hashes[artifact["sha256"]] = artifact["bytes"]
            if artifact["name"] in {".", ".."}:
                raise ModelError("path_denied")
            for url in artifact["sources"]:
                if fixture and url.startswith("http://127.0.0.1:"):
                    continue
                metadata_url(url)
        if technical:
            ident = validate("model", technical["identity"])
            if (ident["id"], ident["revision"]) != (entry["id"], entry["revision"]):
                raise ModelError("catalog_reference_invalid")
            if (
                ident["files"] != "absent"
                or ident["process"] != "unavailable"
                or ident["evidence"] != "estimated_unqualified"
            ):
                raise ModelError("catalog_false_qualification")
            if (
                technical["bundle_sha256"] != bundle_digest(artifact_rows)
                or ident["artifact_sha256"] != technical["bundle_sha256"]
            ):
                raise ModelError("bundle_digest_invalid")
            roles = {role for f in artifact_rows for role in f["roles"]}
            if not {"weights", "tokenizer", "template", "runtime_binary"} <= roles:
                raise ModelError("catalog_reference_invalid")
            runtime = technical["runtime"]
            if runtime["binary_sha256"] != ident["runtime_digest"] or not any(
                f["sha256"] == runtime["binary_sha256"] and "runtime_binary" in f["roles"] for f in artifact_rows
            ):
                raise ModelError("catalog_reference_invalid")
            if any(h not in hashes for h in runtime["dependency_sha256"]):
                raise ModelError("catalog_reference_invalid")
            for artifact in artifact_rows:
                if artifact.get("archive_member"):
                    from .model_archive import member_path

                    member_path(artifact["archive_member"]["path"])
                    parent = artifact["archive_member"]["archive"]
                    for url in parent["sources"]:
                        metadata_url(url)
                    if (
                        artifact["sources"] != parent["sources"]
                        or artifact["upstream_revision"] != parent["upstream_revision"]
                        or technical.get("materialization_version") != 2
                    ):
                        raise ModelError("catalog_reference_invalid")
            embedded = technical.get("embedded_metadata")
            if embedded and (
                technical.get("materialization_version") != 2
                or not any(
                    f["sha256"] == embedded["weights_sha256"] and "weights" in f["roles"] and f["format"] == "gguf"
                    for f in artifact_rows
                )
            ):
                raise ModelError("catalog_reference_invalid")
            for role, field in [
                ("tokenizer", "tokenizer_digest"),
                ("template", "template_digest"),
                ("projector", "projector_digest"),
            ]:
                expected = ident[field]
                if embedded and role in {"tokenizer", "template"}:
                    if expected != embedded[field]:
                        raise ModelError("catalog_reference_invalid")
                    continue
                if expected is not None and not any(
                    f["sha256"] == expected and role in f["roles"] for f in artifact_rows
                ):
                    raise ModelError("catalog_reference_invalid")
            if ident["context_tokens"] != technical["settings"]["context_tokens"] or ident[
                "serving_settings_digest"
            ] != digest(technical["settings"]):
                raise ModelError("catalog_reference_invalid")
            for k, v in technical["settings"].items():
                if v not in technical["supported_settings"][k]:
                    raise ModelError("settings_unsupported")
            if technical["resource_estimate"] is not None:
                timestamp(technical["resource_estimate"]["checked_at"])
    if previous:
        if value["publisher"] != previous["publisher"] or value["catalog_revision"] < previous["catalog_revision"]:
            raise ModelError("catalog_rollback")
        if value["catalog_revision"] == previous["catalog_revision"] and value["digest"] != previous["digest"]:
            raise ModelError("catalog_revision_reused")
        old = {(e["id"], e["revision"]): e["technical"] for e in previous["entries"] if e["technical"]}
        for e in value["entries"]:
            if (e["id"], e["revision"]) in old and canonical(e["technical"]) != canonical(old[e["id"], e["revision"]]):
                raise ModelError("technical_revision_reused")
    return cast(dict[str, Any], value)


@dataclass(frozen=True)
class RemoteTrust:
    """Result supplied by an external trusted signature verifier, never JSON auth."""

    publisher: str
    revision: int
    digest: str
    expires_at: str


class CatalogProvider:
    def __init__(self, store: Any, *, fixture_snapshot: bytes | None = None):
        self.store = store
        self.fixture = fixture_snapshot is not None
        self.update_error: str | None = None
        raw = (
            fixture_snapshot
            if fixture_snapshot is not None
            else files("spl.personal").joinpath("model-catalog.json").read_bytes()
        )
        try:
            # A fresh installation needs the real published information-only
            # predecessor, not invented executable revision1 metadata. This
            # bounded history is trusted package data and uses normal activate.
            with store.transaction() as conn:
                empty = conn.execute("SELECT 1 FROM model_catalog_current").fetchone() is None
            if empty and not self.fixture:
                history_raw = files("spl.personal").joinpath("model-catalog-history.json").read_bytes()
                if len(history_raw) > 1_048_576:
                    raise ModelError("catalog_schema_invalid")
                history = loads(history_raw)
                if not isinstance(history, list) or not 1 <= len(history) <= 4:
                    raise ModelError("catalog_schema_invalid")
                for predecessor in history:
                    self.activate(canonical(predecessor))
            self.activate(raw)
        except ModelError:
            with store.transaction() as conn:
                if not conn.execute("SELECT 1 FROM model_catalog_current").fetchone():
                    raise
            # A broken new packaged snapshot cannot replace persisted known-good.
            self.update_error = "catalog_update_rejected"
        else:
            self.update_error = None

    def current(self) -> dict[str, Any]:
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT c.body FROM model_catalogs c JOIN model_catalog_current p ON p.revision=c.revision"
            ).fetchone()
            if row is None:
                raise ModelError("catalog_unavailable")
            return decode(row[0])  # type: ignore[no-any-return]

    def activate(self, raw: bytes) -> dict[str, Any]:
        value = validate_catalog(raw, fixture=self.fixture)
        with self.store.transaction() as conn:
            prior = conn.execute(
                "SELECT c.body FROM model_catalogs c JOIN model_catalog_current p ON p.revision=c.revision"
            ).fetchone()
            validate_catalog(raw, decode(prior[0]) if prior else None, fixture=self.fixture)
            for entry in value["entries"]:
                tech = entry["technical"]
                if not tech:
                    # Information-only cards confer no technical/execution pin.
                    continue
                self._register(conn, tech)
            conn.execute(
                "INSERT OR IGNORE INTO model_catalogs VALUES(?,?,?)",
                (value["catalog_revision"], value["digest"], encode(value)),
            )
            conn.execute(
                "INSERT INTO model_catalog_current VALUES(1,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision",
                (value["catalog_revision"],),
            )
            self.store._hit("catalog_before_activate_commit")
        return value

    def activate_remote(self, raw: bytes, verifier: Callable[[bytes], RemoteTrust]) -> dict[str, Any]:
        if len(raw) > 1_048_576:
            raise ModelError("catalog_schema_invalid")
        trust = verifier(raw)
        value = validate_catalog(raw, fixture=self.fixture)
        if not isinstance(trust, RemoteTrust) or (trust.publisher, trust.revision, trust.digest) != (
            value["publisher"],
            value["catalog_revision"],
            value["digest"],
        ):
            raise ModelError("catalog_trust_invalid")
        try:
            if timestamp(trust.expires_at) <= timestamp(utc_now()):
                raise ModelError("catalog_expired")
        except PersonalError:
            raise ModelError("catalog_trust_invalid") from None
        return self.activate(raw)

    @staticmethod
    def _register(conn: sqlite3.Connection, technical: dict[str, Any], derivation: str | None = None) -> None:
        ident = validate("model", technical["identity"])
        key = (ident["id"], ident["revision"])
        old = conn.execute("SELECT digest FROM model_technical WHERE id=? AND revision=?", key).fetchone()
        hashed = digest(technical)
        if old and old[0] != hashed:
            raise ModelError("technical_revision_reused")
        metadata = conn.execute("SELECT body FROM metadata WHERE kind='model' AND id=? AND revision=?", key).fetchone()
        if metadata and canonical(decode(metadata[0])) != canonical(ident):
            raise ModelError("technical_revision_reused")
        maximum = conn.execute(
            "SELECT COALESCE(max(revision),0) FROM metadata WHERE kind='model' AND id=?", (key[0],)
        ).fetchone()[0]
        if not metadata and key[1] != maximum + 1:
            # Information-only cards never fabricated executable metadata. An
            # immediately preceding, published information revision may now
            # acquire its first technical revision without rewriting history.
            prior = conn.execute(
                "SELECT 1 FROM model_catalogs c,json_each(c.body,'$.entries') e WHERE json_extract(e.value,'$.id')=? AND json_extract(e.value,'$.revision')=? AND json_extract(e.value,'$.kind')='information_only' AND json_extract(e.value,'$.technical') IS NULL LIMIT 1",
                (key[0], key[1] - 1),
            ).fetchone()
            if maximum != 0 or key[1] != 2 or not prior:
                raise ModelError("catalog_reference_invalid")
        conn.execute(
            "INSERT OR IGNORE INTO model_technical VALUES(?,?,?,?,?)", (*key, hashed, encode(technical), derivation)
        )
        conn.execute("INSERT OR IGNORE INTO metadata VALUES('model',?,?,?,?)", (*key, digest(ident), encode(ident)))

    def entry(self, model_id: str, revision: int) -> dict[str, Any]:
        validate("personal_id", model_id)
        if type(revision) is not int or revision < 1:
            raise ModelError("catalog_reference_invalid")
        entry = next((e for e in self.current()["entries"] if e["id"] == model_id and e["revision"] == revision), None)
        if entry is None:
            # Catalogue membership is discovery; removal cannot invalidate an
            # already installed exact technical pin. Use its retained metadata,
            # never latest or a newly inferred technical revision.
            with self.store.transaction() as conn:
                row = conn.execute(
                    "SELECT metadata FROM model_installations WHERE state!='deleted' AND json_extract(metadata,'$.id')=? AND json_extract(metadata,'$.revision')=? ORDER BY created_at DESC LIMIT 1",
                    (model_id, revision),
                ).fetchone()
            if row is None:
                raise ModelError("catalog_entry_removed")
            entry = decode(row[0])
        return deepcopy(entry)

    def usable_entries(self) -> list[dict[str, Any]]:
        """Discovery plus exact retained installations; publisher digest stays intact."""
        entries = self.current()["entries"]
        keys = {(e["id"], e["revision"]) for e in entries}
        with self.store.transaction() as conn:
            rows = conn.execute(
                "SELECT metadata FROM model_installations WHERE state!='deleted' ORDER BY created_at"
            ).fetchall()
        for row in rows:
            entry = decode(row[0])
            key = (entry["id"], entry["revision"])
            if key not in keys:
                entries.append(
                    {**entry, "removed_from_catalog": True, "discovery_source": "retained_exact_installation"}
                )
                keys.add(key)
        return entries

    def resolve(self, model_id: str, revision: int, settings: dict[str, Any]) -> dict[str, Any]:
        entry = self.entry(model_id, revision)
        if entry["kind"] != "downloadable_profile":
            raise ModelError("profile_information_only")
        tech = entry["technical"]
        if not isinstance(settings, dict) or set(settings) != set(tech["settings"]):
            raise ModelError("settings_unsupported")
        for k, v in settings.items():
            if type(v) not in (int, float) or isinstance(v, bool) or v not in tech["supported_settings"][k]:
                raise ModelError("settings_unsupported")
        if canonical(settings) == canonical(tech["settings"]):
            return entry
        derived = digest({"profile": model_id, "revision": revision, "settings": settings})
        with self.store.transaction() as conn:
            row = conn.execute("SELECT body FROM model_technical WHERE derivation=?", (derived,)).fetchone()
            if row:
                entry["technical"] = decode(row[0])
                return entry
            if conn.execute("SELECT count(*) FROM model_technical").fetchone()[0] >= 2048:
                raise ModelError("catalog_derivation_limit")
            tech["identity"] = {
                **tech["identity"],
                "id": new_id(),
                "revision": 1,
                "context_tokens": settings["context_tokens"],
                "serving_settings_digest": digest(settings),
            }
            tech["settings"] = deepcopy(settings)
            self._register(conn, tech, derived)
        return entry


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        description="Validate curated catalog data; never downloads or imports into a user store."
    )
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    try:
        raw = args.snapshot.read_bytes()
        prior = validate_catalog(args.previous.read_bytes()) if args.previous else None
        value = validate_catalog(raw, prior)
    except (ModelError, PersonalError) as exc:
        print(json.dumps({"status": "FAIL", "code": exc.code.value if isinstance(exc, PersonalError) else exc.code}))
        raise SystemExit(1) from None
    print(json.dumps({"status": "PASS", "revision": value["catalog_revision"], "entries": len(value["entries"])}))


if __name__ == "__main__":
    main()
