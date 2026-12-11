"""Append-only metadata, exact-context resolution and persistent authorization."""

from __future__ import annotations

import sqlite3
from typing import Any, cast

from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry

from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .files import FileStore
from .validation import (
    BODY_BYTES,
    canonical,
    digest,
    integer,
    next_counter,
    revision_integer,
    schema,
    text_bytes,
    timestamp,
    utc_now,
    validate,
)


class MetadataStore(FileStore):
    def put_metadata(
        self, kind: str, body: dict[str, Any], *, input_refs: list[str] | None = None, _before_commit: Any = None
    ) -> dict[str, Any]:
        if not isinstance(kind, str) or not isinstance(body, dict):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if kind not in {"model", "policy", "solution", "tool", "validator"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if kind in {"model", "policy", "solution"}:
            body = validate(kind, body)
        else:
            fields = (
                {"id", "revision", "digest", "object_version_id", "argument_schema", "effects", "targets"}
                if kind == "tool"
                else {"id", "revision", "digest", "criteria"}
            )
            if set(body) != fields:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            validate("personal_id", body["id"])
            body = {
                **body,
                "revision": validate("revision_ref", {"id": body["id"], "revision": body["revision"]})["revision"],
            }
            if len(canonical(body)) > BODY_BYTES:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            if kind == "tool":
                validate("core_object_version_id", body["object_version_id"])
                if body["effects"] != "read_selected_write_task" or body["targets"] != [
                    "selected_inputs",
                    "task_outputs",
                ]:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                self._argument_schema(body["argument_schema"])
            elif (
                not isinstance(body["criteria"], list)
                or not body["criteria"]
                or any(not isinstance(c, str) or not c for c in body["criteria"])
            ):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if kind == "validator":
            if len(body["criteria"]) > 32:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            for criterion in body["criteria"]:
                text_bytes(criterion, nonempty=True)
        body = decode(encode(body))
        record_digest = digest(body)
        if kind == "policy":
            if body["digest"] != digest(body["template"]):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if body["active_for_new_tasks"] and body["state"] != "approved":
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if kind in {"solution", "tool", "validator"}:
            excluded = (
                {"digest", "approval_digest", "state", "test_evidence_refs"} if kind == "solution" else {"digest"}
            )
            if body["digest"] != digest({k: v for k, v in body.items() if k not in excluded}):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if kind == "solution":
            self._argument_schema(body["input_schema"])
            if body["state"] == "approved" and (
                body["approval_digest"] != body["digest"] or not body["test_evidence_refs"]
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
        with self.transaction() as conn:
            if (
                kind == "solution"
                and body["state"] != "draft"
                and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='solution12_manifests'"
                ).fetchone()
                and conn.execute("SELECT 1 FROM solution12_manifests WHERE id=? LIMIT 1", (body["id"],)).fetchone()
            ):
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
            current = (
                conn.execute("SELECT max(revision) FROM metadata WHERE kind=? AND id=?", (kind, body["id"])).fetchone()[
                    0
                ]
                or 0
            )
            old = conn.execute(
                "SELECT body FROM metadata WHERE kind=? AND id=? AND revision=?", (kind, body["id"], body["revision"])
            ).fetchone()
            if old:
                if canonical(decode(old["body"])) != canonical(body):
                    raise PersonalError(ErrorCode.REVISION_CONFLICT)
                if _before_commit is not None:
                    _before_commit(conn, True)
                return self._metadata_view(kind, decode(old["body"]))
            if body["revision"] != next_counter(current):
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=current)
            if kind in {"solution", "tool"}:
                versions = body["object_version_ids"] if kind == "solution" else [body["object_version_id"]]
                if not all(self.core_version_exists(v) for v in versions):
                    raise PersonalError(ErrorCode.PIN_MISSING)
            conn.execute(
                "INSERT INTO metadata VALUES(?,?,?,?,?)",
                (kind, body["id"], body["revision"], record_digest, encode(body)),
            )
            if kind == "solution" and body["state"] == "approved":
                for artifact_id in input_refs or []:
                    self._pin(conn, artifact_id, "solution", f"{body['id']}:{body['revision']}")
            if kind == "policy" and body["active_for_new_tasks"]:
                conn.execute(
                    "INSERT INTO metadata_current VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET revision=excluded.revision",
                    (kind, body["id"], body["revision"]),
                )
            if _before_commit is not None:
                _before_commit(conn, False)
        return body

    def metadata(self, kind: str, entity_id: str, revision: int | float) -> dict[str, Any]:
        with self.transaction() as conn:
            return self._metadata(conn, kind, entity_id, revision)

    @staticmethod
    def _metadata(conn: sqlite3.Connection, kind: str, entity_id: str, revision: int | float) -> dict[str, Any]:
        revision = revision_integer(revision, minimum=1)
        row = conn.execute(
            "SELECT body FROM metadata WHERE kind=? AND id=? AND revision=?", (kind, entity_id, revision)
        ).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.PIN_MISSING)
        return MetadataStore._metadata_view(kind, decode(row["body"]))

    @staticmethod
    def _metadata_view(kind: str, body: dict[str, Any]) -> dict[str, Any]:
        if kind in {"model", "policy", "solution"}:
            return cast(dict[str, Any], validate(kind, body))
        return {**body, "revision": revision_integer(body["revision"], minimum=1)}

    @staticmethod
    def _argument_schema(value: dict[str, Any]) -> None:
        """Deliberately bounded initial Solution schema subset, fail closed."""
        allowed = {"type", "properties", "required", "additionalProperties"}
        if (
            not isinstance(value, dict)
            or set(value) - allowed
            or value.get("type") != "object"
            or value.get("additionalProperties") is not False
        ):
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        props = value.get("properties", {})
        required = value.get("required", [])
        if (
            not isinstance(props, dict)
            or len(props) > 32
            or not isinstance(required, list)
            or any(not isinstance(name, str) for name in required)
            or set(required) - set(props)
        ):
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        for key, prop in props.items():
            validate("typed_arguments", {key: {"type": "string", "value": ""}})
            MetadataStore._argument_property(prop)
        try:
            Draft202012Validator.check_schema(value)
        except SchemaError:
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT) from None

    @staticmethod
    def _argument_property(prop: Any) -> None:
        if isinstance(prop, dict) and "default" in prop:
            plain = {k: v for k, v in prop.items() if k != "default"}
            MetadataStore._argument_property(plain)
            from .solution_qualification12 import literal

            literal(prop["default"])
            if not Draft202012Validator(plain, registry=Registry()).is_valid(prop["default"]):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            return
        if not isinstance(prop, dict) or set(prop) - {
            "type",
            "minLength",
            "maxLength",
            "minimum",
            "maximum",
            "items",
            "maxItems",
            "enum",
            "$ref",
        }:
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        if prop == {"$ref": "#/$defs/artifact_pin"}:
            return
        if "$ref" in prop:
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        if "items" in prop and prop.get("type") != "array":
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        if not isinstance(prop.get("type"), str):
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        if prop.get("type") == "array":
            MetadataStore._argument_property(prop.get("items"))
            if prop["items"].get("type") not in {"string", "integer", "number", "boolean"}:
                raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        elif prop.get("type") not in {"string", "integer", "number", "boolean"}:
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)

    def _resolve_context(self, conn: sqlite3.Connection, context: dict[str, Any]) -> str:
        context = validate("execution_context", context)
        if any(k in context for k in ("resource_profile", "policy_ref", "context_plan_digest")):
            guard = getattr(self, "context09_guard", None)
            if guard is None or not all(
                k in context for k in ("resource_profile", "policy_ref", "context_plan_digest")
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            guard(conn, context)
        versions = context["object_version_ids"]
        if not all(self.core_version_exists(v) for v in versions):
            raise PersonalError(ErrorCode.PIN_MISSING)
        pin = context["model_pin"]
        if pin is not None:
            model = self._metadata(conn, "model", pin["id"], pin["revision"])
            if any(model[k] != pin[k] for k in ("artifact_sha256", "runtime_digest")):
                raise PersonalError(ErrorCode.PIN_MISSING)
            # Files/runtime qualification is a later consumer check; exact identity is checked here.
            policies = [decode(r[0]) for r in conn.execute("SELECT body FROM metadata WHERE kind='policy'")]
            if not any(
                p["digest"] == pin["prompt_digest"] and p["state"] == "approved" and model["id"] in p["model_refs"]
                for p in policies
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
        for kind, key in (("tool", "tool_digests"), ("validator", "validator_digests")):
            records = [decode(r[0]) for r in conn.execute("SELECT body FROM metadata WHERE kind=?", (kind,))]
            for expected in context[key]:
                matches = [r for r in records if r["digest"] == expected]
                if not matches or (kind == "tool" and any(r["object_version_id"] not in versions for r in matches)):
                    raise PersonalError(ErrorCode.PIN_MISSING)
        ref = context["solution_ref"]
        managed_solution = ref is not None and getattr(self, "solution12_guard", lambda *_: False)(conn, context)
        if ref is not None and not managed_solution:
            solution = self._metadata(conn, "solution", ref["id"], ref["revision"])
            if (
                solution["state"] != "approved"
                or solution["digest"] != ref["digest"]
                or solution["approval_digest"] != ref["digest"]
                or solution["object_version_ids"] != versions
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            catalogs = {
                kind: [decode(r[0]) for r in conn.execute("SELECT body FROM metadata WHERE kind=?", (kind,))]
                for kind in ("model", "tool", "validator")
            }
            required_models: set[str] = set()
            for dependency in solution["dependency_digests"]:
                kinds = [
                    kind
                    for kind, records in catalogs.items()
                    if any(r["artifact_sha256" if kind == "model" else "digest"] == dependency for r in records)
                ]
                if len(kinds) != 1:
                    raise PersonalError(ErrorCode.PIN_MISSING)
                kind = kinds[0]
                if kind == "model":
                    required_models.add(dependency)
                elif dependency not in context[kind + "_digests"]:
                    raise PersonalError(ErrorCode.PIN_MISSING)
            if (pin is None and required_models) or (pin is not None and required_models != {pin["artifact_sha256"]}):
                raise PersonalError(ErrorCode.PIN_MISSING)
        value_digest = digest(context)
        conn.execute("INSERT OR IGNORE INTO contexts VALUES(?,?)", (value_digest, encode(context)))
        return value_digest

    def _payload(self, conn: sqlite3.Connection, payload: dict[str, Any]) -> None:
        validate("draft_payload", payload)
        for ref in payload["input_refs"]:
            if self._artifact(conn, ref["id"]) != ref:
                raise PersonalError(ErrorCode.PIN_MISSING)
        if payload["kind"] == "solution":
            ref = payload["solution_ref"]
            solution = self._metadata(conn, "solution", ref["id"], ref["revision"])
            if (
                solution["state"] != "approved"
                or solution["digest"] != ref["digest"]
                or digest(solution["input_schema"]) != payload["input_schema_digest"]
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            self._argument_schema(solution["input_schema"])
            arg_schema = {**solution["input_schema"], "$defs": schema()["$defs"]}
            for name, argument in payload["arguments"].items():
                prop = solution["input_schema"].get("properties", {}).get(name)
                if not prop:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                if prop.get("$ref") == "#/$defs/artifact_pin":
                    expected_type = "input_ref"
                elif prop.get("type") == "array":
                    expected_type = prop["items"]["type"] + "_array"
                else:
                    expected_type = prop["type"]
                if argument["type"] != expected_type:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
            values = {k: v["value"] for k, v in payload["arguments"].items()}
            if not Draft202012Validator(arg_schema, registry=Registry()).is_valid(values):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)

    def put_authorization(self, body: dict[str, Any], *, expected_revision: int) -> dict[str, Any]:
        integer(expected_revision)
        body = validate("authorization_template", body)
        with self.transaction() as conn:
            self._put_authorization(conn, body, expected_revision)
        return body

    def _put_authorization(self, conn: sqlite3.Connection, body: dict[str, Any], expected_revision: int) -> None:
        integer(expected_revision)
        if (
            body["installation_id"] != self.installation_id
            or body["owner_id"] != self.owner_id
            or body["issuer_id"] != self.owner_id
        ):
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        old = conn.execute("SELECT revision FROM authorization_current WHERE id=?", (body["id"],)).fetchone()
        current = old[0] if old else 0
        if expected_revision != current or body["revision"] != next_counter(current):
            raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=current)
        if current:
            prior = self._authorization(conn, {"id": body["id"], "revision": current}, current=False)
            if prior["binding"] != body["binding"]:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        for export in body["exports"]:
            self._resolve_context(conn, export["context"])
        if body["input_scope"]["kind"] == "selected":
            for ref in body["input_scope"]["input_refs"]:
                if self._artifact(conn, ref["id"])["sha256"] != ref["sha256"]:
                    raise PersonalError(ErrorCode.PIN_MISSING)
        conn.execute("INSERT INTO authorizations VALUES(?,?,?)", (body["id"], body["revision"], encode(body)))
        conn.execute(
            "INSERT INTO authorization_current VALUES(?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision",
            (body["id"], body["revision"]),
        )

    def _authorization(self, conn: sqlite3.Connection, ref: dict[str, Any], *, current: bool = True) -> dict[str, Any]:
        row = conn.execute(
            "SELECT body FROM authorizations WHERE id=? AND revision=?", (ref["id"], ref["revision"])
        ).fetchone()
        if not row:
            raise PersonalError(ErrorCode.PIN_MISSING)
        body = validate("authorization_template", decode(row[0]))
        if current:
            latest = conn.execute("SELECT revision FROM authorization_current WHERE id=?", (ref["id"],)).fetchone()[0]
            if (
                latest != ref["revision"]
                or body["revoked"]
                or not timestamp(body["issued_at"]) <= timestamp(utc_now()) < timestamp(body["expires_at"])
            ):
                raise PersonalError(ErrorCode.REVOKED)
        return body  # type: ignore[no-any-return]
