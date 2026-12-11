"""Owner-scoped MCP connections over the existing Task/authorization authorities.

Connection metadata is not an executor, queue, Task budget or acceptance ledger.
Credentials never enter the public projection. Transport sessions cannot create
or widen an authorization; accepted Tasks retain their separate derived grant.
"""

from __future__ import annotations

import base64
import copy
import hashlib
from datetime import timedelta
from pathlib import Path
import secrets
import sys
import time
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry

from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .local_auth import LocalFailure
from .solutions12 import closed
from .validation import canonical, digest, integer, new_id, text_bytes, timestamp, utc_now, validate

PROTOCOL = "2025-11-25"
MAX_CONNECTIONS = 64
MAX_EXPORTS = 16
MAX_ARGUMENT_BYTES = 4096  # Existing SolutionExecution85 bound, not a larger MCP allowance.
SESSION_SECONDS = 900


def failure(code: str) -> LocalFailure:
    # Browser authorization may still be valid: binding errors are domain
    # conflicts, never a spurious global browser-session logout.
    return LocalFailure(code, 409)


class MCPConnections:
    def __init__(self, service: Any, *, secret_store: Any = None):
        self.service, self.store = service, service.store
        self._secrets = secret_store
        self.sessions: dict[str, dict[str, Any]] = {}
        self.bridge = None
        self.store.connection14_parent = self.parent
        self.store.connection14_start = self.start_guard

    @property
    def secrets(self) -> Any:
        if self._secrets is None:
            from spl.daemon.secret_store import SecretStore

            self._secrets = SecretStore(self.store.home)
        return self._secrets

    def _connection(self, c: Any, entity: str) -> dict[str, Any]:
        validate("personal_id", entity)
        row = c.execute("SELECT body FROM mcp14_connections WHERE id=?", (entity,)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        body = decode(row[0])
        if (body["installation_id"], body["owner_id"], body["project_id"]) != (
            self.store.installation_id,
            self.store.owner_id,
            self.store.project_id,
        ):
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        return body

    def _prior(self, c: Any, body: dict[str, Any]) -> dict[str, Any] | None:
        validate("personal_id", body["operation_id"])
        row = c.execute("SELECT digest,result FROM mcp14_commands WHERE id=?", (body["operation_id"],)).fetchone()
        if row is None:
            return None
        if row["digest"] != digest(body):
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        return decode(row["result"])

    def _record(self, c: Any, request: dict[str, Any], body: dict[str, Any], *, fresh: bool = False) -> dict[str, Any]:
        if fresh:
            c.execute("INSERT INTO mcp14_connections VALUES(?,?,?)", (body["id"], body["revision"], encode(body)))
        else:
            c.execute(
                "UPDATE mcp14_connections SET revision=?,body=? WHERE id=?",
                (body["revision"], encode(body), body["id"]),
            )
        event = {k: v for k, v in body.items() if k not in {"exports"}}
        event.update(operation_id=request["operation_id"], action=request["kind"], at=utc_now())
        c.execute("INSERT INTO mcp14_events VALUES(?,?,?)", (body["id"], body["revision"], encode(event)))
        result = self._view(c, body)
        c.execute(
            "INSERT INTO mcp14_commands VALUES(?,?,?)", (request["operation_id"], digest(request), encode(result))
        )
        return result

    def _binding(self, c: Any, body: dict[str, Any], *, current: bool = True) -> dict[str, Any]:
        row = c.execute(
            "SELECT body FROM mcp14_bindings WHERE connection_id=? AND generation=?",
            (body["id"], body["binding_generation"]),
        ).fetchone()
        if row is None:
            raise failure("mcp_binding_missing")
        binding = decode(row[0])
        if current:
            from .restore15 import old_binding

            if old_binding(self.store.home, body):
                raise failure("mcp_rebind_required")
            if body["revoked"]:
                raise failure("mcp_binding_revoked")
            if timestamp(utc_now()) >= timestamp(binding["expires_at"]):
                raise failure("mcp_binding_expired")
        return binding

    def _secret_key(self, entity: str, generation: int) -> str:
        return f"personal:{self.store.installation_id}:mcp:{entity}:{generation}"

    def _put_binding(self, c: Any, body: dict[str, Any], credential: str, ref: str) -> None:
        key = self._secret_key(body["id"], body["binding_generation"])
        if not isinstance(ref, str) or ref.split(":", 1)[-1] != key:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        binding = dict(
            generation=body["binding_generation"],
            credential_hash=hashlib.sha256(credential.encode()).hexdigest(),
            secret_ref=ref,
            expires_at=body["expires_at"],
        )
        c.execute("INSERT INTO mcp14_bindings VALUES(?,?,?)", (body["id"], body["binding_generation"], encode(binding)))

    def _export(self, selected: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        closed(selected, {"solution_ref", "argument_constraints"})
        with self.store.transaction() as c:
            doc, head = self.service.solution_lifecycle.resolve(c, selected["solution_ref"])
        constraints = selected["argument_constraints"]
        self.store._argument_schema(constraints)
        if len(canonical(constraints)) > 8192 or len(canonical(doc["manifest"]["input_schema"])) > 8192:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        policy = self.service.context.policies.active(role="assistant")
        # No model, Task, runtime probe or execution. The deterministic export
        # pins policy/source provenance; concrete arguments remain in its Task.
        criteria = [
            "Exact approved Solution " + doc["digest"],
            "Owner-fixed validation suite " + head["evidence"]["suite_ref"]["digest"],
        ]
        plan = self.service.context.assemble(
            "MCP export: " + doc["manifest"]["title"], criteria, policy, {}, None, deterministic_route=True
        )
        ctx = dict(
            revision=1,
            route="approved_solution",
            object_version_ids=[x["version_id"] for x in doc["manifest"]["core_refs"]],
            solution_ref=selected["solution_ref"],
            model_pin=None,
            tool_digests=[],
            validator_digests=[x["digest"] for x in doc["manifest"]["validator_refs"]],
            resource_profile=self.service.host.execution_profile(),
            policy_ref=dict(id=policy["id"], revision=policy["revision"]),
            context_plan_digest=plan["digest"],
        )
        item = dict(
            solution_ref=selected["solution_ref"],
            title=doc["manifest"]["title"],
            input_schema=doc["manifest"]["input_schema"],
            argument_constraints=constraints,
            context=ctx,
            effect_policy=doc["manifest"]["effect_policy"],
            approval_digest=head["approval"]["digest"],
        )
        authorization = dict(
            context=ctx, argument_schema_digest=digest(item["input_schema"]), effects="read_selected_write_task"
        )
        return item, authorization

    def create(self, value: dict[str, Any]) -> dict[str, Any]:
        closed(value, {"operation_id", "id", "name", "exports", "budget_limits", "expires_at"})
        request = dict(kind="create_mcp14", **value)
        validate("personal_id", value["id"])
        text_bytes(value["name"], 200, nonempty=True)
        validate("budget_limits", value["budget_limits"])
        now = timestamp(utc_now())
        if not now < timestamp(value["expires_at"]) <= now + timedelta(days=30):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if (
            type(value["exports"]) is not list
            or not 1 <= len(value["exports"]) <= MAX_EXPORTS
            or len(canonical(value)) > 65536
        ):
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        with self.service.lock:
            with self.store.transaction() as c:
                prior = self._prior(c, request)
                if prior is not None:
                    return prior
                if c.execute("SELECT count(*) FROM mcp14_connections").fetchone()[0] >= MAX_CONNECTIONS:
                    raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                if c.execute("SELECT 1 FROM mcp14_connections WHERE id=?", (value["id"],)).fetchone():
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            pairs = [self._export(x) for x in value["exports"]]
            if len(canonical([x[0] for x in pairs])) > 65536:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            if len({digest(x[0]["solution_ref"]) for x in pairs}) != len(pairs):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            parent = dict(
                id=new_id(),
                installation_id=self.store.installation_id,
                owner_id=self.store.owner_id,
                issuer_id=self.store.owner_id,
                revision=1,
                binding=dict(kind="connection", connection_id=value["id"]),
                exports=[x[1] for x in pairs],
                input_scope=dict(kind="selected", input_refs=[]),
                output_policy="new_task_owned",
                max_argument_bytes=MAX_ARGUMENT_BYTES,
                budget_limits=value["budget_limits"],
                issued_at=now.isoformat().replace("+00:00", "Z"),
                expires_at=value["expires_at"],
                revoked=False,
            )
            validate("authorization_template", parent)
            body = dict(
                id=value["id"],
                revision=1,
                installation_id=self.store.installation_id,
                owner_id=self.store.owner_id,
                project_id=self.store.project_id,
                name=value["name"],
                exports=[x[0] for x in pairs],
                authorization_ref=dict(id=parent["id"], revision=1),
                binding_generation=1,
                expires_at=parent["expires_at"],
                enabled=True,
                revoked=False,
                last_handshake=None,
            )
            credential = secrets.token_urlsafe(32)
            ref = self.secrets.put(self._secret_key(body["id"], 1), credential)
            committed = False
            try:
                with self.store.transaction() as c:
                    for item, _ in pairs:
                        self.service.solution_lifecycle.resolve(c, item["solution_ref"])
                    self.store._put_authorization(c, parent, 0)
                    c.execute("INSERT INTO mcp14_connections VALUES(?,?,?)", (body["id"], 1, encode(body)))
                    self._put_binding(c, body, credential, ref)
                    self.store._hit("mcp14_after_secret_before_commit")
                    result = self._record(c, request, body)
                committed = True
                self.store._hit("mcp14_command_ack")
                return result
            except BaseException:
                # A lost commit ACK is unknown. Only delete on an authoritative
                # absent connection; a committed binding must remain usable.
                with self.store.transaction() as c:
                    committed = committed or bool(
                        c.execute("SELECT 1 FROM mcp14_connections WHERE id=?", (body["id"],)).fetchone()
                    )
                if not committed:
                    self.secrets.delete(ref)
                raise

    def _view(self, c: Any, body: dict[str, Any], *, summary: bool = False) -> dict[str, Any]:
        try:
            self._binding(c, body)
            self.store._authorization(c, body["authorization_ref"])
            state = "settings_ready" if body["enabled"] else "disabled"
        except LocalFailure as exc:
            state = exc.code
        except PersonalError:
            state = "execution_authorization_revoked"
        tasks = [
            dict(r)
            for r in c.execute(
                "SELECT h.task_id,t.state FROM mcp14_handles h JOIN tasks t ON t.id=h.task_id WHERE h.connection_id=? ORDER BY t.created_at DESC LIMIT 20",
                (body["id"],),
            )
        ]
        return dict(
            id=body["id"],
            revision=body["revision"],
            name=body["name"],
            enabled=body["enabled"],
            state=state,
            binding_generation=body["binding_generation"],
            expires_at=body["expires_at"],
            exports=[
                {
                    k: x[k]
                    for k in (
                        ("solution_ref", "title", "effect_policy")
                        if summary
                        else ("solution_ref", "title", "input_schema", "argument_constraints", "effect_policy")
                    )
                }
                for x in body["exports"]
            ],
            last_handshake=body["last_handshake"],
            accepted_tasks=tasks,
            protocol_version=PROTOCOL,
            secret_cleanup_pending=len(body.get("secret_cleanup_pending", [])),
            config_contains_credentials=False,
            handshake_executes=False,
            disconnect_cancels=False,
        )

    def get(self, entity: str) -> dict[str, Any]:
        with self.store.transaction() as c:
            return self._view(c, self._connection(c, entity))

    def list(self) -> list[dict[str, Any]]:
        with self.store.transaction() as c:
            return [
                self._view(c, self._connection(c, x[0]), summary=True)
                for x in c.execute("SELECT id FROM mcp14_connections ORDER BY rowid DESC LIMIT 64").fetchall()
            ]

    def change(self, entity: str, action: str, value: dict[str, Any]) -> dict[str, Any]:
        closed(value, {"operation_id", "expected_revision"})
        integer(value["expected_revision"], minimum=1)
        if action not in {"disable", "rebind", "revoke", "revoke-execution"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        request = dict(kind="mcp14_" + action, connection_id=entity, **value)
        with self.service.lock:
            with self.store.transaction() as c:
                prior = self._prior(c, request)
                if prior is not None:
                    return prior
                body = copy.deepcopy(self._connection(c, entity))
                if body["revision"] != value["expected_revision"]:
                    raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=body["revision"])
                old_binding = self._binding(c, body, current=False)
                parent = self.store._authorization(c, body["authorization_ref"], current=action == "rebind")
            ref = None
            if action == "rebind":
                for item in body["exports"]:
                    with self.store.transaction() as c:
                        self.service.solution_lifecycle.resolve(c, item["solution_ref"])
                body.update(
                    binding_generation=body["binding_generation"] + 1, enabled=True, revoked=False, last_handshake=None
                )
                credential = secrets.token_urlsafe(32)
                ref = self.secrets.put(self._secret_key(entity, body["binding_generation"]), credential)
            else:
                body["enabled"] = False
                if action in {"revoke", "revoke-execution"}:
                    body["revoked"] = True
            body["revision"] += 1
            if action in {"rebind", "revoke", "revoke-execution"}:
                body["secret_cleanup_pending"] = sorted(
                    set(body.get("secret_cleanup_pending", []) + [old_binding["generation"]])
                )
            try:
                with self.store.transaction() as c:
                    if action == "revoke-execution":
                        parent = dict(parent, revision=parent["revision"] + 1, revoked=True)
                        self.store._put_authorization(c, parent, body["authorization_ref"]["revision"])
                        body["authorization_ref"] = dict(id=parent["id"], revision=parent["revision"])
                    if action == "rebind":
                        self._put_binding(c, body, credential, ref)
                    self.store._hit("mcp14_binding_before_commit")
                    result = self._record(c, request, body)
            except BaseException:
                if ref is not None:
                    with self.store.transaction() as c:
                        exists = c.execute(
                            "SELECT 1 FROM mcp14_bindings WHERE connection_id=? AND generation=?",
                            (entity, body["binding_generation"]),
                        ).fetchone()
                    if exists is None:
                        self.secrets.delete(ref)
                raise
            # DB generation/revocation is the authority even if a SecretStore
            # backend cannot remove a now-useless old item immediately.
            if action in {"rebind", "revoke", "revoke-execution"}:
                try:
                    # Retry only the recorded superseded generations; never
                    # delete the current usable credential on service close.
                    for generation in list(body["secret_cleanup_pending"]):
                        with self.store.transaction() as c:
                            row = c.execute(
                                "SELECT body FROM mcp14_bindings WHERE connection_id=? AND generation=?",
                                (entity, generation),
                            ).fetchone()
                        if row is None:
                            raise failure("mcp_binding_missing")
                        self.secrets.delete(decode(row[0])["secret_ref"])
                        body["secret_cleanup_pending"].remove(generation)
                        with self.store.transaction() as c:
                            c.execute("UPDATE mcp14_connections SET body=? WHERE id=?", (encode(body), entity))
                except Exception:
                    # Persisted pending generations are a truthful cleanup
                    # obligation; DB revocation is already effective.
                    return result
            self.store._hit("mcp14_command_ack")
            return result

    def credential_descriptor(self, entity: str) -> dict[str, Any]:
        """Trusted owner-only wrapper IPC, never mounted on browser HTTP."""
        with self.store.transaction() as c:
            body = self._connection(c, entity)
            self.store._authorization(c, body["authorization_ref"])
            binding = self._binding(c, body)
            if not body["enabled"]:
                raise failure("mcp_disabled")
            if binding["secret_ref"].split(":", 1)[-1] != self._secret_key(entity, body["binding_generation"]):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            return dict(
                connection_id=entity,
                installation_id=self.store.installation_id,
                generation=body["binding_generation"],
                secret_ref=binding["secret_ref"],
            )

    def exchange(self, entity: str, generation: int, credential: str, *, source: str) -> str:
        integer(generation, minimum=1)
        if not isinstance(credential, str) or not 32 <= len(credential) <= 128 or source not in {"harness", "external"}:
            raise failure("mcp_binding_invalid")
        with self.service.lock, self.store.transaction() as c:
            body = self._connection(c, entity)
            binding = self._binding(c, body)
            if generation != body["binding_generation"]:
                raise failure("mcp_binding_revoked")
            if not body["enabled"]:
                raise failure("mcp_disabled")
            self.store._authorization(c, body["authorization_ref"])
            if not secrets.compare_digest(hashlib.sha256(credential.encode()).hexdigest(), binding["credential_hash"]):
                raise failure("mcp_binding_invalid")
            try:
                saved = self.secrets.get(binding["secret_ref"])
            except Exception:
                raise failure("mcp_binding_missing") from None
            if not secrets.compare_digest(saved, credential):
                raise failure("mcp_binding_missing")
            now = time.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if v["until"] > now}
            if len(self.sessions) >= 32:
                raise failure("mcp_session_capacity")
            token = secrets.token_urlsafe(32)
            self.sessions[token] = dict(
                connection_id=entity, generation=generation, source=source, until=now + SESSION_SECONDS
            )
            return token

    def session(self, token: str) -> dict[str, Any]:
        if not isinstance(token, str) or len(token) > 128:
            raise failure("mcp_session_invalid")
        session = self.sessions.get(token)
        if session is None or session["until"] <= time.monotonic():
            raise failure("mcp_session_expired")
        with self.store.transaction() as c:
            body = self._connection(c, session["connection_id"])
            self._binding(c, body)
            self.store._authorization(c, body["authorization_ref"])
            if session["generation"] != body["binding_generation"]:
                raise failure("mcp_binding_revoked")
            if not body["enabled"]:
                raise failure("mcp_disabled")
        return dict(session, connection=body)

    def config(self, entity: str) -> dict[str, Any]:
        view = self.get(entity)
        if view["state"] != "settings_ready":
            return dict(available=False, reason=view["state"], config=None)
        module = Path(__file__).resolve()
        if "site-packages" not in module.parts:
            return dict(available=False, reason="mcp_component_install_required", config=None)
        from .mcp_wrapper14 import verify_component

        component = verify_component()
        if self.bridge is None or self.bridge.closing:
            return dict(available=False, reason="mcp_control_not_started", config=None, component=component)
        return dict(
            available=True,
            reason=None,
            component=component,
            config={
                "mcpServers": {
                    "splime-" + entity: dict(
                        command=sys.executable,
                        args=[
                            "-I",
                            "-B",
                            "-m",
                            "spl.personal.mcp_wrapper14",
                            "--home",
                            str(self.store.home),
                            "--connection",
                            entity,
                        ],
                    )
                }
            },
        )

    def activate_control(self) -> bool:
        """Owned component control only, after explicit create or saved setup."""
        from .restore15 import pending

        if pending(self.store.home):
            return False
        if "site-packages" not in Path(__file__).resolve().parts:
            return False
        with self.service.lock:
            if self.bridge is None:
                from .mcp_wrapper14 import verify_component

                verify_component()
                from .mcp_bridge14 import MCPBridge

                self.bridge = MCPBridge(self)
        return True

    def options(self, query: str = "") -> dict[str, Any]:
        text_bytes(query, 200)
        found = []
        truncated = False
        with self.store.transaction() as c:
            ids = c.execute(
                "SELECT id FROM solution12_manifests WHERE owner_id=? AND project_id=? GROUP BY id ORDER BY max(rowid) DESC LIMIT 100",
                (self.store.owner_id, self.store.project_id),
            ).fetchall()
            for row in ids:
                doc = self.service.solutions._owned(c, row[0])
                if query.casefold() not in doc["manifest"]["title"].casefold():
                    continue
                ref = dict(id=doc["solution"]["id"], revision=doc["solution"]["revision"], digest=doc["digest"])
                try:
                    _, head = self.service.solution_lifecycle.resolve(c, ref)
                except PersonalError:
                    continue
                suite_ref = head["evidence"]["suite_ref"]
                suite_row = c.execute(
                    "SELECT body FROM solution12_suites WHERE id=? AND revision=?",
                    (suite_ref["id"], suite_ref["revision"]),
                ).fetchone()
                if suite_row is None:
                    continue
                suite = decode(suite_row[0])
                case = next((x for x in suite["cases"] if x["expected"]["kind"] == "success"), None)
                item = dict(
                    solution_ref=ref,
                    title=doc["manifest"]["title"],
                    input_schema=doc["manifest"]["input_schema"],
                    example_arguments=case["input"] if case else None,
                    effect_policy=doc["manifest"]["effect_policy"],
                    validation="owner_fixed_suite_or_explicit_owner_criterion; caller_cannot_change_expected_output",
                )
                if len(found) >= 8 or len(canonical(found + [item])) > 65536:
                    truncated = True
                    break
                found.append(item)
        return dict(exports=found, truncated=truncated, limit=8, default_enabled=False, protocol_version=PROTOCOL)

    def check(self, entity: str) -> dict[str, Any]:
        self.activate_control()
        cfg = self.config(entity)
        if not cfg["available"]:
            raise failure(cfg["reason"])
        from .mcp_client14 import MCPClient

        entry = next(iter(cfg["config"]["mcpServers"].values()))
        client = MCPClient(entry)
        try:
            with client:
                initialized = client.initialize()
                tools = client.tools()
        except Exception:
            # Wrapper diagnostics contain closed codes only, never a backend
            # exception string, credential, SQL or host path.
            known = {
                "mcp_binding_missing",
                "mcp_binding_expired",
                "mcp_binding_revoked",
                "mcp_disabled",
                "resource_wait",
                "enforcement_unavailable",
                "process_uncertain",
            }
            lines = client.stderr.decode(errors="replace").splitlines()
            observed = [x.removeprefix("splime_mcp: ") for x in lines if x.startswith("splime_mcp: ")]
            if observed and observed[0] in known:
                raise failure(observed[0]) from None
            raise
        if client.process.returncode != 0:
            raise failure("mcp_transport_failed")
        return dict(
            status="handshake_discovery_pass",
            source="builtin_harness",
            protocol_version=initialized["protocolVersion"],
            tools=[dict(name=x["name"], title=x.get("title", x["name"])) for x in tools],
            solution_exports=sum(x["name"].startswith("solution_") for x in tools),
            tasks_created=0,
            optional_tasks=False,
            server_exit=client.process.returncode,
        )

    def test(self, entity: str, value: dict[str, Any]) -> dict[str, Any]:
        closed(value, {"operation_key", "solution_ref", "arguments"})
        self.activate_control()
        cfg = self.config(entity)
        if not cfg["available"]:
            raise failure(cfg["reason"])
        from .mcp_client14 import MCPClient
        from .mcp_stdio14 import Protocol

        entry = next(iter(cfg["config"]["mcpServers"].values()))
        name = Protocol._tool_name(value)
        with MCPClient(entry) as client:
            client.initialize()
            result = client.call(name, dict(operation_key=value["operation_key"], arguments=value["arguments"]))
        if client.process.returncode != 0:
            raise failure("mcp_transport_failed")
        return dict(
            source="builtin_harness_explicit_test",
            result=result,
            server_exit=client.process.returncode,
            automatic_retry=False,
            operation_key=value["operation_key"],
        )

    def handshake(self, token: str, client: dict[str, Any]) -> dict[str, Any]:
        active = self.session(token)
        if (
            not isinstance(client, dict)
            or not isinstance(client.get("name"), str)
            or not isinstance(client.get("version"), str)
            or len(canonical(client)) > 2048
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        text_bytes(client["name"], 100, nonempty=True)
        text_bytes(client["version"], 100, nonempty=True)
        with self.service.lock, self.store.transaction() as c:
            body = self._connection(c, active["connection_id"])
            # Observation is separate from config-command CAS revision. A
            # harmless handshake cannot make the user's pending Disable stale.
            body["last_handshake"] = dict(
                source=active["source"],
                client_name=client["name"][:100],
                protocol_version=PROTOCOL,
                at=utc_now(),
                tasks_created=0,
            )
            c.execute("UPDATE mcp14_connections SET body=? WHERE id=?", (encode(body), body["id"]))
        return dict(
            installation_id=self.store.installation_id,
            connection_id=body["id"],
            exports=len(body["exports"]),
            source=active["source"],
            tasks_created=0,
        )

    def parent(
        self, c: Any, snapshot: dict[str, Any], caller: str, parent: dict[str, Any], *, existing: bool = False
    ) -> dict[str, Any]:
        """Common store admission callback; no credential or transport bypass."""
        body = self._connection(c, caller)
        if not existing:
            self._binding(c, body)
            if not body["enabled"]:
                raise PersonalError(ErrorCode.REVOKED)
        if (
            parent["binding"] != dict(kind="connection", connection_id=caller)
            or body["authorization_ref"] != snapshot["authorization_template_ref"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        row = c.execute(
            "SELECT body FROM task08_previews WHERE draft_id=? AND draft_revision=?",
            (snapshot["draft_id"], snapshot["draft_revision"]),
        ).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.PIN_MISSING)
        plan = decode(row[0])
        if plan["snapshot"] != snapshot or plan["route"] != "solution":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        binding = plan["solution85"]
        if digest({k: v for k, v in binding.items() if k != "digest"}) != binding["digest"] or not snapshot["payload"][
            "text"
        ].endswith(binding["digest"]):
            raise PersonalError(ErrorCode.PIN_MISSING)
        matches = [
            i
            for i, item in enumerate(body["exports"])
            if item["solution_ref"] == binding["solution_ref"] and item["context"] == snapshot["context"]
        ]
        if len(matches) != 1:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        index = matches[0]
        item, export = body["exports"][index], parent["exports"][index]
        if (
            export["context"] != snapshot["context"]
            or export["effects"] != snapshot["scope"]["effects"]
            or export["argument_schema_digest"] != digest(item["input_schema"])
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        self._arguments(item, binding["arguments"])
        if (
            parent["input_scope"] != dict(kind="selected", input_refs=[])
            or snapshot["scope"]["input_refs"]
            or snapshot["payload"]["input_refs"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if len(canonical(binding["arguments"])) > parent["max_argument_bytes"] or any(
            snapshot["budget_limits"][k] > parent["budget_limits"][k] for k in snapshot["budget_limits"]
        ):
            raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
        return dict(parent, _export_index14=index)

    def start_guard(self, c: Any, grant: dict[str, Any], task: dict[str, Any]) -> None:
        parent = self.store._authorization(c, grant["parent_authorization_ref"])
        if parent["binding"]["kind"] != "connection":
            return
        checked = self.parent(c, task["accepted_snapshot"], grant["caller_id"], parent, existing=True)
        if (
            checked["_export_index14"] != grant["authorization_export_index"]
            or grant["root_task_id"] != task["id"]
            or grant["output_namespace"] != "task:" + task["id"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)

    @staticmethod
    def _arguments(item: dict[str, Any], arguments: Any) -> None:
        from .solution_qualification12 import literal

        literal(arguments)
        if len(canonical(arguments)) > MAX_ARGUMENT_BYTES:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        from .validation import schema as contract_schema

        for schema in (item["input_schema"], item["argument_constraints"]):
            if not Draft202012Validator({**schema, "$defs": contract_schema()["$defs"]}, registry=Registry()).is_valid(
                arguments
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)

    def invoke(self, token: str, value: dict[str, Any]) -> dict[str, Any]:
        closed(value, {"operation_key", "solution_ref", "arguments"})
        validate("personal_id", value["operation_key"])
        with self.service.lock:
            active = self.session(token)
            return self.invoke_connection(active["connection_id"], value)

    def invoke_connection(self, entity: str, value: dict[str, Any]) -> dict[str, Any]:
        """Shared SDK/browser-test/stdio entry; callers are bound server-side."""
        closed(value, {"operation_key", "solution_ref", "arguments"})
        validate("personal_id", value["operation_key"])
        with self.service.lock:
            with self.store.transaction() as c:
                body = self._connection(c, entity)
                self._binding(c, body)
                intent = dict(connection_id=entity, authorization_ref=body["authorization_ref"], **value)
                row = c.execute(
                    "SELECT body FROM mcp14_invocations WHERE connection_id=? AND operation_key=?",
                    (entity, value["operation_key"]),
                ).fetchone()
                original = decode(row[0]) if row else None
                if original is not None and original["digest"] != digest(intent):
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                saved = (
                    c.execute("SELECT result FROM solution12_commands WHERE id=?", (original["compose_id"],)).fetchone()
                    if original
                    else None
                )
            # A saved terminal receipt has precedence over current execution
            # availability. Reconcile its exact lane; never admit it again.
            if saved is not None:
                snapshot = decode(saved[0])["summary"]
                current = self.store.lookup_operation(entity, "admit", value["operation_key"], digest(snapshot))
                if current["status"] in {"accepted", "rejected", "registration_refused"}:
                    return self._invocation_outcome(entity, value, original, snapshot, current)
                if current["status"] == "pending" and current["observation"] == "unknown":
                    return self._invocation_outcome(entity, value, original, snapshot, current)
            with self.store.transaction() as c:
                if not body["enabled"]:
                    raise failure("mcp_disabled")
                parent = self.store._authorization(c, body["authorization_ref"])
                selected = [i for i, x in enumerate(body["exports"]) if x["solution_ref"] == value["solution_ref"]]
                if len(selected) != 1:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                item = body["exports"][selected[0]]
                self._arguments(item, value["arguments"])
                if original is None:
                    original = dict(request=intent, digest=digest(intent), compose_id=new_id())
                    c.execute(
                        "INSERT INTO mcp14_invocations VALUES(?,?,?)",
                        (entity, value["operation_key"], encode(original)),
                    )
            composed = self.service.solution_execution.compose(
                value["solution_ref"]["id"],
                dict(
                    operation_id=original["compose_id"],
                    solution_ref=value["solution_ref"],
                    arguments=value["arguments"],
                    effect_consent=True,
                ),
                authorization=dict(parent=parent, export_index=selected[0]),
            )
            snapshot, key = composed["summary"], value["operation_key"]
            hashed = digest(snapshot)
            current = self.store.lookup_operation(entity, "admit", key, hashed)
            if current["status"] not in {"accepted", "rejected", "registration_refused"}:
                self.store.record_intent(
                    entity,
                    "admit",
                    key,
                    hashed,
                    draft_id=snapshot["draft_id"],
                    draft_revision=snapshot["draft_revision"],
                )
                from .local_service import REFUSALS

                try:
                    self.store.register_operation(entity, "admit", key, snapshot)
                except PersonalError as exc:
                    if exc.code not in REFUSALS:
                        raise
                    self.store.refuse_registration(entity, "admit", key, hashed, reason=exc.code.value)
                else:

                    def guard(c: Any) -> None:
                        observed = c.execute(
                            "SELECT observation FROM operations WHERE caller=? AND operation='admit' AND key=?",
                            (entity, key),
                        ).fetchone()
                        if observed is None or observed[0] != "known":
                            raise PersonalError(ErrorCode.RECEIPT_PENDING)
                        if not life["execution_enabled"]:
                            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
                        fresh = self._connection(c, entity)
                        self._binding(c, fresh)
                        if not fresh["enabled"]:
                            raise PersonalError(ErrorCode.REVOKED)
                        self.parent(c, snapshot, entity, self.store._authorization(c, fresh["authorization_ref"]))
                        if c.execute("SELECT count(*) FROM tasks WHERE state='queued'").fetchone()[0] >= 32:
                            raise PersonalError(ErrorCode.QUEUE_FULL)

                    try:
                        with self.service.host.transaction() as hc:
                            life = self.service.host._lifecycle(hc)
                            if not life["execution_enabled"]:
                                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
                            from spl.daemon.solution_scope85 import reserve_task

                            reserved = reserve_task(self.service.host, self.store, key, snapshot, connection=hc)
                            if reserved is not None:
                                hc.commit()  # Same Host gate spans canonical CommitA.
                            self.store.admit(
                                entity,
                                "admit",
                                key,
                                hashed,
                                criteria=self.service.engine._preview(snapshot["draft_id"], 1)["criteria"],
                                _guard=guard,
                            )
                    except PersonalError as exc:
                        if exc.code not in REFUSALS | {
                            ErrorCode.QUEUE_FULL,
                            ErrorCode.RUNTIME_UNAVAILABLE,
                            ErrorCode.BUDGET_EXHAUSTED,
                        }:
                            raise
                        self.store.reject_admission(entity, "admit", key, hashed, reason=exc.code.value)
            current = self.store.lookup_operation(entity, "admit", key, hashed)
            return self._invocation_outcome(entity, value, original, snapshot, current)

    def _invocation_outcome(
        self,
        entity: str,
        value: dict[str, Any],
        original: dict[str, Any],
        snapshot: dict[str, Any],
        current: dict[str, Any],
    ) -> dict[str, Any]:
        key, hashed = value["operation_key"], digest(snapshot)
        if current["status"] in {"accepted", "rejected", "registration_refused"}:
            self.store.settle_intent(
                entity, "admit", key, hashed, commit_id=current["commit_id"], revision=current["revision"]
            )
        if current["status"] != "accepted":
            return dict(
                operation_key=key,
                operation_digest=original["digest"],
                status=current["status"],
                reason=current["reason"],
                handle=None,
            )
        task = self.store.task(current["task_id"])
        self.service.engine.accepted(task)
        with self.store.transaction() as c:
            row = c.execute(
                "SELECT handle FROM mcp14_handles WHERE connection_id=? AND operation_key=?", (entity, key)
            ).fetchone()
            handle = row[0] if row else secrets.token_urlsafe(32)
            if row is None:
                c.execute("INSERT INTO mcp14_handles VALUES(?,?,?,?)", (handle, entity, key, task["id"]))
        self.store._hit("mcp14_invocation_ack")
        return dict(
            operation_key=key,
            operation_digest=original["digest"],
            status="accepted",
            handle=handle,
            task_id=task["id"],
            solution_ref=value["solution_ref"],
        )

    def operation(self, entity: str, key: str) -> dict[str, Any]:
        """Read/reconcile only. No compose, registration, admission or dispatch."""
        validate("personal_id", key)
        with self.service.lock:
            with self.store.transaction() as c:
                self._connection(c, entity)
                row = c.execute(
                    "SELECT body FROM mcp14_invocations WHERE connection_id=? AND operation_key=?", (entity, key)
                ).fetchone()
                if row is None:
                    return dict(operation_key=key, status="unknown", handle=None)
                original = decode(row[0])
                saved = c.execute(
                    "SELECT result FROM solution12_commands WHERE id=?", (original["compose_id"],)
                ).fetchone()
                if saved is None:
                    return dict(operation_key=key, status="pending", handle=None)
                snapshot = decode(saved[0])["summary"]
            out = self.store.lookup_operation(entity, "admit", key, digest(snapshot))
            if out["status"] in {"accepted", "rejected", "registration_refused"}:
                self.store.settle_intent(
                    entity, "admit", key, digest(snapshot), commit_id=out["commit_id"], revision=out["revision"]
                )
            with self.store.transaction() as c:
                handle = c.execute(
                    "SELECT handle FROM mcp14_handles WHERE connection_id=? AND operation_key=?", (entity, key)
                ).fetchone()
                if out["status"] == "accepted" and handle is None:
                    opaque = secrets.token_urlsafe(32)
                    c.execute("INSERT INTO mcp14_handles VALUES(?,?,?,?)", (opaque, entity, key, out["task_id"]))
                    handle = [opaque]
            return dict(
                operation_key=key,
                operation_digest=original["digest"],
                status=out["status"],
                reason=out["reason"],
                handle=handle[0] if handle else None,
                task_id=out["task_id"],
            )

    def _task(self, token: str, handle: str) -> tuple[str, dict[str, Any]]:
        active = self.session(token)
        if not isinstance(handle, str) or not 32 <= len(handle) <= 64:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        with self.store.transaction() as c:
            row = c.execute(
                "SELECT task_id FROM mcp14_handles WHERE handle=? AND connection_id=?",
                (handle, active["connection_id"]),
            ).fetchone()
            if row is None:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        return row[0], self.store.task(row[0])

    def status(self, token: str, handle: str) -> dict[str, Any]:
        tid, task = self._task(token, handle)
        return dict(
            handle=handle,
            task_id=tid,
            state=task["state"],
            reason=task["reason"],
            revision=task["revision"],
            budget=task["budget"],
            result_available=task["state"] == "succeeded",
            effect_holds=bool(task["effect_hold_refs"]),
        )

    def result(self, token: str, handle: str) -> dict[str, Any]:
        tid, task = self._task(token, handle)
        if task["state"] != "succeeded":
            raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
        return dict(handle=handle, **self.service.task_result(tid))

    def artifact(self, token: str, handle: str, artifact_id: str) -> dict[str, Any]:
        value = self.result(token, handle)
        if value["artifact"]["id"] != artifact_id:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        raw = self.store.read_artifact(artifact_id)
        if len(raw) > 65536:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        return dict(artifact=value["artifact"], content_base64=base64.b64encode(raw).decode())

    def cancel(self, token: str, handle: str, expected_revision: int) -> dict[str, Any]:
        with self.service.lock:
            tid, _ = self._task(token, handle)
            integer(expected_revision, minimum=1)
            self.service.solution_execution.cancel(tid, expected_revision)
            return self.status(token, handle)

    def close(self) -> None:
        self.sessions.clear()
        if self.bridge is not None:
            self.bridge.close()
