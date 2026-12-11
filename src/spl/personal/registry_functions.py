"""R1 Functions backed by immutable Core Objects, with private approval bindings.

Only bindings/approval/idempotency stay in Personal. Executable definitions live
in Core Object YAML; verified R1 projections retire only after private backup.
"""

from __future__ import annotations

import ast
from copy import deepcopy
import json
import hashlib
import os
import sys
import re
import sqlite3
import time

from .database import decode, encode
from .errors import PersonalError
from .validation import digest, new_id, validate

DEFINITION_KEYS = (
    "operation_id",
    "source",
    "filename",
    "entrypoint",
    "name",
    "dependencies",
    "provenance",
    "input_schema",
    "input_order",
    "source_digest",
    "trust_mode",
    "created_at",
    "notice",
    "side_effects",
    "model_access",
    "code_placement",
    "sandbox_profile",
    "sandbox_digest",
    "sandbox_weakenings",
    "sandbox_warnings",
    "sandbox_warning_details",
    "sandbox_baseline",
    "dependency_lock",
    "dependency_review_id",
    "reviewed_from",
    "dependency_preview",
    "generated_by",
)


def definition(value):
    return {
        **{k: deepcopy(value[k]) for k in DEFINITION_KEYS if k in value},
        "side_effects": value.get("side_effects", True),
    }


def execution_digest(value):
    return digest(
        {
            **{k: value[k] for k in ("source", "filename", "entrypoint", "dependencies", "trust_mode")},
            **({"model_access": value["model_access"]} if "model_access" in value else {}),
            **{
                k: value[k]
                for k in ("code_placement", "sandbox_profile", "sandbox_digest", "dependency_lock", "reviewed_from")
                if k in value
            },
        }
    )


def object_yaml(value):
    """Serialize data into Core's existing Function IR; do not import owner code."""
    import yaml
    from spl.core.entities.function import DFunction
    from spl.core.entities.distribution import DDistribution
    from packaging.requirements import Requirement
    from spl.core.entities.node import InputPort, OutputPort

    saved = definition(value)
    names = set(value["input_schema"]["properties"])

    def fresh(prefix):
        name = prefix
        while name in names:
            name += "_"
        names.add(name)
        return name

    manifest_name, executor_name = fresh("_splime_definition"), fresh("_splime_execute")
    arguments = "{" + ", ".join(repr(name) + ": " + name for name in value["input_order"]) + "}"
    body = (
        manifest_name + " = " + repr(saved) + "\n"
        "from spl.registry_function_runtime import execute_definition as " + executor_name + "\n"
        "return " + executor_name + "(" + manifest_name + ", " + arguments + ")\n"
    )
    entrypoint = value["entrypoint"] if re.fullmatch("[A-Za-z0-9_]+", value["entrypoint"]) else "native_function"
    # Signature metadata mirrors the native form. The wrapper validates the
    # original JSON schema again on a worker before any owner source is run.
    inputs = []
    for name in value["input_order"]:
        spec = value["input_schema"]["properties"][name]
        default = repr(spec.get("default")) if name not in value["input_schema"]["required"] else None
        inputs.append(InputPort(name=name, typ_=None, default=default))
    root = DFunction(name=entrypoint, body=body, inputs=inputs, outputs=[OutputPort(name="default", typ_=None)])
    dependencies = [DDistribution(package="jsonschema", version="4.26.0")]
    for requirement in value["dependencies"]:
        parsed = Requirement(requirement)
        specs = list(parsed.specifier)
        if (
            len(specs) == 1
            and specs[0].operator == "=="
            and "*" not in specs[0].version
            and not parsed.marker
            and not parsed.extras
        ):
            if parsed.name.lower() != "jsonschema":
                dependencies.append(DDistribution(package=parsed.name, version=specs[0].version))
    return yaml.dump_all([[root, *dependencies]], allow_unicode=True, sort_keys=False)


def read_definition(record):
    from spl.daemon.metadata import load_object_ir

    root = load_object_ir(record["yaml"], record["entrypoint"]).root
    first = ast.parse(root.body).body[0]
    if (
        not isinstance(first, ast.Assign)
        or len(first.targets) != 1
        or not isinstance(first.targets[0], ast.Name)
        or not (first.targets[0].id == "definition" or first.targets[0].id.startswith("_splime_definition"))
    ):
        raise ValueError("The Function definition is not a native registry object.")
    value = ast.literal_eval(first.value)
    if not isinstance(value, dict) or set(value) - set(DEFINITION_KEYS):
        raise ValueError("The Function definition is invalid.")
    return value


class Functions:
    def __init__(self, python):
        self.python, self.service, self.store = python, python.service, python.store
        self.core = self.service.registry.store
        self._migration_unavailable = False
        self._migration_backup = None
        try:
            if self.service.restore_pending15:
                self._migration_unavailable = True
            else:
                self.migrate()
        except (OSError, ValueError, sqlite3.Error, PersonalError):
            # Known storage/definition refusals must not make untouched R1
            # source/history unreadable or silently reactivate its approval.
            self._migration_unavailable = True

    @staticmethod
    def legacy_tables(c):
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")} & {
            "python_solutions",
            "python_operations",
        }

    def migrate(self):
        # Retirement is conditional for this home only. Never infer approval or
        # repair damaged source to make a projection eligible for deletion.
        with self.store.transaction() as c:
            tables = self.legacy_tables(c)
            if not tables:
                return
            original_rows = (
                list(c.execute("SELECT id,body FROM python_solutions")) if "python_solutions" in tables else []
            )
            solution_ids = [r[0] for r in original_rows]
            originals = [decode(r[1]) for r in original_rows]
            operations = (
                [list(r) for r in c.execute("SELECT * FROM python_operations")] if "python_operations" in tables else []
            )
            task_rows = list(c.execute("SELECT id,body FROM python_tasks"))
            tasks = [decode(r[1]) for r in task_rows]
            schema = c.execute("PRAGMA user_version").fetchone()[0]
        snapshot = {
            "schema": "splime.function-migration-backup/v1",
            "personal_schema": schema,
            "source_format": "R1 python_solutions/v1",
            "installation_id": self.store.installation_id,
            "owner_id": self.store.owner_id,
            "project_id": self.store.project_id,
            "solutions": originals,
            "tasks": tasks,
            "operations": operations,
            "row_ids": {"solutions": solution_ids, "tasks": [r[0] for r in task_rows]},
        }
        relative = "function-migration-" + new_id() + ".json"
        path = self.store.home / relative
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(snapshot, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        if json.loads(path.read_text()) != snapshot:
            raise ValueError("Function migration backup read-back failed.")
        self._migration_backup = {
            "path": relative,
            "solutions": len(originals),
            "tasks": len(tasks),
            "operations": len(operations),
        }
        with self.store.transaction() as c:
            blocked, imported = [], 0
            for original_id, saved in zip(solution_ids, originals):
                if not isinstance(saved, dict) or saved.get("id") != original_id:
                    blocked.append(original_id)
                    continue
                try:
                    expected = digest({k: saved[k] for k in ("source", "dependencies", "entrypoint")})
                    if expected != saved.get("source_digest") or (
                        saved["state"] == "approved" and saved["provenance"] != "owner"
                    ):
                        blocked.append(saved["id"])
                        continue
                    viewed = self.python._view("solutions", deepcopy(saved))
                    row = c.execute("SELECT id FROM function_versions WHERE id=?", (saved["id"],)).fetchone()
                    if row is None:
                        self.put(viewed, c)
                        imported += 1
                    verified = self.get(saved["id"], c)
                    if (
                        definition(verified) != definition(viewed)
                        or verified["state"] != viewed["state"]
                        or execution_digest(verified) != execution_digest(viewed)
                    ):
                        blocked.append(saved["id"])
                except (KeyError, TypeError, ValueError):
                    blocked.append(original_id)
            # Freeze historical names, including duplicate-name aliases.
            approved = [
                s
                for original_id, s in zip(solution_ids, originals)
                if isinstance(s, dict)
                and s.get("id") == original_id
                and s.get("state") == "approved"
                and s.get("provenance") == "owner"
                and original_id not in blocked
            ]
            old_names = [re.sub("[^A-Za-z0-9_-]", "_", s["entrypoint"])[:64] or "function" for s in approved]
            from .registry_mcp_protocol import REGISTRY_NAMES

            for saved, name in zip(approved, old_names):
                if old_names.count(name) > 1 or name in REGISTRY_NAMES:
                    name = name[:30] + "_" + saved["id"].replace("-", "")
                c.execute("INSERT OR IGNORE INTO function_tool_names VALUES(?,?)", (saved["id"], name))
            conflicts = []
            for row in operations:
                if (
                    not c.execute("SELECT id FROM python_tasks WHERE id=?", (row[2],)).fetchone()
                    and not c.execute("SELECT id FROM function_versions WHERE id=?", (row[2],)).fetchone()
                ):
                    conflicts.append(row[0])
                    continue
                prior = c.execute("SELECT digest,entity FROM function_operations WHERE id=?", (row[0],)).fetchone()
                if prior is not None and tuple(prior) != tuple(row[1:]):
                    conflicts.append(row[0])
                    continue
                c.execute("INSERT OR IGNORE INTO function_operations VALUES(?,?,?)", row)
                if tuple(
                    c.execute("SELECT digest,entity FROM function_operations WHERE id=?", (row[0],)).fetchone()
                ) != tuple(row[1:]):
                    conflicts.append(row[0])
            # Read back the original data again in the same transaction before
            # DROP: the backup and identity checks cover exactly what is removed.
            current_rows = (
                list(c.execute("SELECT id,body FROM python_solutions")) if "python_solutions" in tables else []
            )
            current = [decode(r[1]) for r in current_rows]
            current_ops = (
                [list(r) for r in c.execute("SELECT * FROM python_operations")] if "python_operations" in tables else []
            )
            changed = current != originals or [r[0] for r in current_rows] != solution_ids or current_ops != operations
            complete = not blocked and not conflicts and not changed
            if complete:
                for table in sorted(tables):
                    c.execute("DROP TABLE " + table)
            report = {
                "state": "complete" if complete else "blocked",
                "blocked_ids": blocked,
                "operation_conflicts": conflicts,
                "backup": self._migration_backup,
                "imported": imported,
                "retired_tables": sorted(tables) if complete else [],
                "reason": None if complete else "migration_verification_failed",
                "at": time.time(),
            }
            c.execute("INSERT OR REPLACE INTO function_migrations VALUES('r1',?)", (encode(report),))

    def migration(self):
        with self.store.transaction() as c:
            if self._migration_unavailable:
                blocked = (
                    [
                        r[0]
                        for r in c.execute(
                            "SELECT id FROM python_solutions WHERE id NOT IN (SELECT id FROM function_versions)"
                        )
                    ]
                    if "python_solutions" in self.legacy_tables(c)
                    else []
                )
                return {
                    "state": "blocked",
                    "blocked_ids": blocked,
                    "backup": self._migration_backup,
                    "imported": 0,
                    "reason": "function_migration_unavailable",
                }
            row = c.execute("SELECT body FROM function_migrations WHERE id='r1'").fetchone()
        return decode(row[0]) if row else {"state": "complete", "backup": None, "imported": 0}

    def _row(self, entity, c):
        validate("personal_id", entity)
        row = c.execute("SELECT * FROM function_versions WHERE id=?", (entity,)).fetchone()
        if row is None:
            from .local_python.service import PythonFailure

            raise PythonFailure("missing_entity", 404, "The Function was not found.")
        return row

    def get(self, entity, c=None, *, latest=False):
        if c is None:
            with self.store.transaction() as db:
                return self.get(entity, db, latest=latest)
        validate("personal_id", entity)
        row = c.execute("SELECT * FROM function_versions WHERE id=?", (entity,)).fetchone()
        if row is None:
            old = (
                c.execute("SELECT body FROM python_solutions WHERE id=?", (entity,)).fetchone()
                if "python_solutions" in self.legacy_tables(c)
                else None
            )
            if old is None:
                return self._row(entity, c)  # canonical missing-entity diagnostic
            value = self.python._view("solutions", decode(old[0]))
            return {
                **value,
                "id": entity,
                "kind": "Function",
                "function_id": entity,
                "legacy_state": value.get("state", "unknown"),
                "state": "migration_pending",
                "migration_notice": "Original source is readable. Migration needs review; execution and version changes are disabled.",
            }
        if latest:
            row = c.execute(
                "SELECT * FROM function_versions WHERE function_id=? ORDER BY rowid DESC LIMIT 1", (row["function_id"],)
            ).fetchone()
        binding = decode(row["body"])
        record = self.core.get_object_version(row["version_id"], include_yaml=True)
        value = read_definition(record)
        if hashlib.sha256(record["yaml"].encode()).hexdigest() != record["yaml_sha256"]:
            from .local_python.service import PythonFailure

            raise PythonFailure("function_changed", 409, "The saved Function source changed.")
        if execution_digest(value) != binding["execution_digest"] or record["content_hash"] != binding["content_hash"]:
            from .local_python.service import PythonFailure

            raise PythonFailure(
                "function_changed", 409, "The saved Function version changed. Review it before execution."
            )
        value.update({k: binding[k] for k in ("state", "approved_at") if k in binding})
        if value.get("provenance") == "generated" and not value.get("generated_by"):
            origin = c.execute(
                """SELECT json_extract(r.body,'$.name'),json_extract(r.body,'$.pinned.id'),json_extract(r.body,'$.pinned.version'),r.id,json_extract(r.body,'$.root_run_id')
                FROM agent_runs r,json_each(r.body,'$.trace') step WHERE json_extract(step.value,'$.proposal.solution_id')=? LIMIT 1""",
                (entity,),
            ).fetchone()
            if origin:
                value["generated_by"] = dict(
                    zip(("agent_name", "agent_id", "agent_version", "run_id", "root_run_id"), origin)
                )

        from .source_signature import output_annotation

        parsed = ast.parse(value["source"])
        selected = next(
            (f for f in parsed.body if isinstance(f, ast.FunctionDef) and f.name == value["entrypoint"]), None
        )
        output = output_annotation(selected, value["input_schema"]["properties"]) if selected is not None else None
        return {
            **value,
            "output_schema": output,
            "side_effects": value.get("side_effects", True),
            "id": row["id"],
            "function_id": row["function_id"],
            "kind": "Function",
            "version": record["version"],
            "execution_digest": binding["execution_digest"],
            "function_ref": {
                "object_id": record["id"],
                "version_id": row["version_id"],
                "content_hash": record["content_hash"],
            },
        }

    def list(self, c=None, *, all_versions=False):
        if c is None:
            with self.store.transaction() as db:
                return self.list(db, all_versions=all_versions)
        if all_versions:
            return [
                self.get(row[0], c)
                for row in c.execute(
                    "SELECT id FROM function_versions WHERE json_extract(body,'$.state')!='deleted' ORDER BY rowid DESC"
                )
            ]
        # Rank per family before paging: an unapproved head cannot hide its
        # latest approved predecessor, even after many draft versions.
        rows = c.execute("""SELECT id,function_id FROM (
            SELECT id,function_id,rowid AS position,ROW_NUMBER() OVER (
                PARTITION BY function_id ORDER BY (json_extract(body,'$.state')='approved') DESC,rowid DESC
            ) AS choice FROM function_versions WHERE json_extract(body,'$.state')!='deleted'
        ) WHERE choice=1 ORDER BY position DESC LIMIT 200""").fetchall()
        current = []
        for row in rows:
            selected = self.get(row["id"], c)
            latest = self.get(row["id"], c, latest=True)
            if latest["id"] != selected["id"] and latest["state"] != "approved":
                selected["pending_version"] = {k: latest[k] for k in ("id", "version", "state")}
            current.append(selected)
        pending = (
            [
                self.get(r[0], c)
                for r in c.execute(
                    "SELECT id FROM python_solutions WHERE id NOT IN (SELECT id FROM function_versions) LIMIT 200"
                )
            ]
            if "python_solutions" in self.legacy_tables(c)
            else []
        )
        return current + pending

    def put(self, saved, c, *, function_id=None):
        row = c.execute("SELECT * FROM function_versions WHERE id=?", (saved["id"],)).fetchone()
        if row:
            old = self.get(saved["id"], c)
            if {**definition(old), "side_effects": old.get("side_effects", True)} != {
                **definition(saved),
                "side_effects": saved.get("side_effects", True),
            }:
                raise ValueError("A Function definition is immutable; create a new version.")
            binding = decode(row["body"])
        else:
            function_id = function_id or saved.get("function_id") or saved["id"]
            private_name = "function_" + function_id.replace("-", "")
            yaml_text = object_yaml(saved)
            self.core.register_env("personal-trusted-python", sys.executable)
            existing = self.core.list_objects().get(private_name)
            candidates = self.core.list_object_versions(existing["id"]) if existing else []
            record = next(
                (r for r in candidates if r.get("yaml_sha256") == hashlib.sha256(yaml_text.encode()).hexdigest()), None
            )
            if record is None:
                record = self.core.register_object(
                    private_name,
                    saved["entrypoint"] if re.fullmatch("[A-Za-z0-9_]+", saved["entrypoint"]) else "native_function",
                    "personal-trusted-python",
                    yaml_text=yaml_text,
                    owner_id=self.store.owner_id,
                    library="personal-functions",
                    description="Private native Function; execution requires separate owner approval.",
                )
            binding = {"execution_digest": execution_digest(saved), "content_hash": record["content_hash"]}
            c.execute(
                "INSERT INTO function_versions VALUES(?,?,?,?)",
                (saved["id"], function_id, record["version_id"], encode(binding)),
            )
        binding["state"] = saved["state"]
        if "approved_at" in saved:
            binding["approved_at"] = saved["approved_at"]
        c.execute("UPDATE function_versions SET body=? WHERE id=?", (encode(binding), saved["id"]))
        return self.get(saved["id"], c)

    def draft_cleanup_preview(self, connection=None):
        # A terminal proposal's complete source remains in its trace and registry;
        # deletion is an irreversible Library tombstone, never historical erasure.
        from .agents import TERMINAL
        from contextlib import nullcontext

        with self.store.transaction() if connection is None else nullcontext(connection) as c:
            runs = [decode(r[0]) for r in c.execute("SELECT body FROM agent_runs")]
            agents = [self.service.agents.get(r[0], c) for r in c.execute("SELECT id FROM agent_versions")]
            tasks = [decode(r[0]) for r in c.execute("SELECT body FROM python_tasks")]
            candidates = []
            for row in c.execute("SELECT id FROM function_versions"):
                f = self.get(row[0], c)
                if f["state"] != "draft" or f["provenance"] != "generated" or not f.get("generated_by"):
                    continue
                if any(t.get("solution_id") == f["id"] for t in tasks):
                    continue
                if any(
                    f["id"] == (r.get("pending") or {}).get("solution_id")
                    and (r["state"] not in TERMINAL or not r.get("end_confirmed") and r.get("active"))
                    for r in runs
                ):
                    continue
                if any(
                    any(
                        t.get("function_ref", {}).get("version_id") == f["function_ref"]["version_id"]
                        for t in a["definition"]["tools"]
                    )
                    for a in agents
                ):
                    continue
                candidates.append({k: f[k] for k in ("id", "name", "source_digest", "generated_by")})
        return {
            "candidates": candidates,
            "digest": digest(candidates),
            "notice": "Deletes unused generated drafts from Library. Immutable source and past run traces remain available for audit. Drafts with tasks or Agent references are retained.",
        }

    def delete_drafts(self, value):
        from .local_python.service import PythonFailure, operation_id

        self.python._mutation()
        if (
            type(value) is not dict
            or set(value) != {"operation_id", "preview_digest", "ids", "consent"}
            or value["consent"] is not True
            or type(value["ids"]) is not list
            or not value["ids"]
            or len(value["ids"]) > 200
            or any(not isinstance(x, str) for x in value["ids"])
            or len(set(value["ids"])) != len(value["ids"])
        ):
            raise PythonFailure(
                "consent_required", 403, "Review and explicitly confirm the exact unused generated drafts to delete."
            )
        operation_id(value["operation_id"])
        # Same lock order as Agent dispatch: no in-flight approval can acquire a
        # draft between the eligibility recheck and the tombstone transaction.
        with self.service.agents.lock, self.python.lock, self.store.transaction() as c:
            request = {**value, "kind": "generated_draft_cleanup"}
            if self.python._prior(c, request):
                return {
                    "deleted": value["ids"],
                    "notice": "Deleted from Library; immutable source and run traces remain available for audit.",
                }
            preview = self.draft_cleanup_preview(c)
            if preview["digest"] != value["preview_digest"] or not set(value["ids"]) <= {
                x["id"] for x in preview["candidates"]
            }:
                raise PythonFailure(
                    "drafts_changed", 409, "Drafts or references changed. Review the deletion list again."
                )
            for entity in value["ids"]:
                row = self._row(entity, c)
                binding = decode(row["body"])
                binding["state"] = "deleted"
                c.execute("UPDATE function_versions SET body=? WHERE id=?", (encode(binding), entity))
            self.python._record(c, request, value["ids"][0])
        return {"deleted": value["ids"], "notice": preview["notice"]}

    def versions(self, entity):
        with self.store.transaction() as c:
            row = self._row(entity, c)
            return [
                self.get(r[0], c)
                for r in c.execute(
                    "SELECT id FROM function_versions WHERE function_id=? ORDER BY rowid", (row["function_id"],)
                )
            ]

    def export(self, entity):
        saved = self.get(entity)
        if saved.get("trust_mode") == "docker_sandbox":
            from .local_python.service import PythonFailure

            raise PythonFailure(
                "worker_sandbox_unavailable",
                409,
                "Docker source Functions currently require the Personal sandbox owner. Keep this Function local; generic worker export cannot carry its Docker profile and END ownership.",
            )
        if saved.get("model_access"):
            from .local_python.service import PythonFailure

            raise PythonFailure(
                "worker_model_access_unavailable",
                409,
                "Functions with model access require the Personal task-scoped model owner. Keep this Function local; generic worker export cannot carry that capability.",
            )
        if saved["state"] != "approved" or saved["provenance"] != "owner":
            from .local_python.service import PythonFailure

            raise PythonFailure(
                "approval_required", 403, "Approve this exact Function version before exporting executable code."
            )
        from packaging.requirements import Requirement

        for requirement in saved["dependencies"]:
            parsed = Requirement(requirement)
            specs = list(parsed.specifier)
            if parsed.name.lower() == "jsonschema" and (
                len(specs) != 1 or specs[0].version != "4.26.0" or specs[0].operator != "=="
            ):
                from .local_python.service import PythonFailure

                raise PythonFailure(
                    "worker_dependency_conflict",
                    409,
                    "This worker bridge requires jsonschema==4.26.0. Keep this Function local or approve a compatible dependency version.",
                )
            if (
                len(specs) != 1
                or specs[0].operator != "=="
                or "*" in specs[0].version
                or parsed.marker
                or parsed.extras
            ):
                from .local_python.service import PythonFailure

                raise PythonFailure(
                    "dependency_lock_required",
                    409,
                    "For worker export, create and approve a version with exact package==version dependencies (without extras or markers): "
                    + parsed.name,
                )
        record = self.core.get_object_version(saved["function_ref"]["version_id"], include_yaml=True)
        return {
            "kind": "Function",
            "function_ref": saved["function_ref"],
            "yaml": record["yaml"],
            "entrypoint": record["entrypoint"],
            "notice": "Publishing this code to a worker is a separate owner-authorized SDK operation. Personal approval grants no team rights.",
        }
