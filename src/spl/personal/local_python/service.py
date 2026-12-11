"""Direct trusted-local tasks, sharing Personal's transactions and resource policy."""

from ..workload_limits import current as workload_limits
from copy import deepcopy
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import sqlite3
from threading import RLock, Thread
import time
from uuid import UUID

import psutil
from jsonschema import Draft202012Validator
from packaging.requirements import InvalidRequirement, Requirement

from spl.daemon.host_resources import memory, tool_demand
from ..database import decode, encode
from ..local_auth import LocalFailure
from ..source_signature import inspect_source
from ..validation import digest, new_id, validate
from .environment import Environment, EnvironmentError, write_json

TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "interrupted", "unknown"}
NOTICE = "Runs on this computer with your user permissions. Not a sandbox."
RESOURCE_NOTICE = "Resource checks and usage tracking. Not OS-enforced limits."


def operation_id(value):
    if not isinstance(value, str) or len(value) != 36:
        raise PythonFailure("invalid_operation_id", 400, "Provide a canonical UUID operation ID.")
    try:
        valid = str(UUID(value)) == value
    except ValueError:
        valid = False
    if not valid:
        raise PythonFailure("invalid_operation_id", 400, "Provide a canonical UUID operation ID.")


class PythonFailure(LocalFailure):
    def __init__(self, code, status, message):
        super().__init__(code, status)
        self.public_message = message


class LocalPython:
    def __init__(self, service):
        self.service, self.store = service, service.store
        self.environment = Environment(self.store.home)
        self.root = self.environment.root / "tasks"
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.lock = RLock()
        self.jobs = {}
        from ..sandbox import Sandbox

        self.sandbox = Sandbox(self)
        self.closing = False
        with self.store.transaction() as c:
            c.execute("CREATE TABLE IF NOT EXISTS python_tasks(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        from ..registry_functions import Functions

        self.functions = Functions(self)
        from ..model_calls import ModelCalls

        self.model_calls = ModelCalls(self)
        if not service.restore_pending15:
            self._recover()

    def _mutation(self):
        self.service._require_controller_mutation87()
        if self.closing or self.service.restore_pending15:
            raise PythonFailure(
                "python_unavailable",
                409,
                "Local execution is not available while Personal is closing or awaiting restore review.",
            )

    def _prior(self, connection, request):
        operation_id(request["operation_id"])
        row = connection.execute(
            "SELECT digest,entity FROM function_operations WHERE id=?", (request["operation_id"],)
        ).fetchone()
        if row:
            if row["digest"] != digest(request):
                raise PythonFailure(
                    "idempotency_conflict", 409, "This operation ID was already used with different inputs."
                )
            return row["entity"]
        return None

    def _record(self, connection, request, entity):
        connection.execute(
            "INSERT INTO function_operations VALUES(?,?,?)", (request["operation_id"], digest(request), entity)
        )

    def _get(self, kind, entity, connection=None):
        validate("personal_id", entity)
        if connection is None:
            with self.store.transaction() as c:
                return self._get(kind, entity, c)
        if kind == "solutions":
            return self.functions.get(entity, connection)
        row = connection.execute("SELECT body FROM python_" + kind + " WHERE id=?", (entity,)).fetchone()
        if row is None:
            raise PythonFailure("missing_entity", 404, "The local Python item was not found.")
        return self._view(kind, decode(row[0]))

    def _view(self, kind, value):
        # Older R1 records already contain the authoritative source and schema.
        # Recover presentation order without changing their approval or digest.
        if (
            kind == "solutions"
            and "input_order" not in value
            and isinstance(value.get("source"), str)
            and isinstance(value.get("entrypoint"), str)
        ):
            inspection = inspect_source(
                {"text": value["source"], "entrypoint": value["entrypoint"]}, limits=workload_limits(self.service)
            )
            selected = next((f for f in inspection["functions"] if f["name"] == value["entrypoint"]), None)
            if selected:
                value["input_order"] = selected["input_order"]
        return value

    def _put(self, kind, value, connection=None):
        if connection is None:
            with self.store.transaction() as c:
                return self._put(kind, value, c)
        if kind == "solutions":
            return self.functions.put(value, connection)
        connection.execute(
            "INSERT INTO python_" + kind + "(id,body) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (value["id"], encode(value)),
        )

    def list(self, kind):
        if kind == "solutions":
            return self.functions.list()
        with self.store.transaction() as c:
            return [
                self._view(kind, decode(r[0]))
                for r in c.execute("SELECT body FROM python_" + kind + " ORDER BY rowid DESC LIMIT 200")
            ]

    def setup(self, value):
        self._mutation()
        if set(value) != {"operation_id"}:
            raise PythonFailure("invalid_schema", 400, "Set up Python requires an operation ID.")
        operation_id(value["operation_id"])
        try:
            return self.environment.setup()
        except EnvironmentError as exc:
            raise PythonFailure("python_unavailable", 422, str(exc)) from exc

    def save(
        self,
        value,
        *,
        function_id=None,
        _reviewed_from=None,
        _dependency_review=None,
        _generated_by=None,
        _host_decision=None,
    ):
        self._mutation()
        if set(value) - {
            "operation_id",
            "source",
            "filename",
            "entrypoint",
            "name",
            "dependencies",
            "provenance",
            "side_effects",
            "model_access",
            "sandbox_profile",
        } or not {"operation_id", "source", "filename", "entrypoint", "name", "dependencies", "provenance"} <= set(
            value
        ):
            raise PythonFailure("invalid_schema", 400, "Provide Python source, a filename, and dependencies.")
        if type(value.get("side_effects", True)) is not bool:
            raise PythonFailure("invalid_side_effects", 422, "Side effects must be true or false.")
        if "model_access" in value:
            from ..model_calls import checked_access

            checked_access(self.service.local_ai, value["model_access"])
        filename = value["filename"]
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or not filename.endswith(".py")
            or len(filename) > 128
        ):
            raise PythonFailure("invalid_filename", 422, "Choose a single .py filename without a directory.")
        source = inspect_source(
            {"text": value["source"], "entrypoint": value["entrypoint"]}, limits=workload_limits(self.service)
        )
        selected = next((f for f in source["functions"] if f["name"] == source["selected"]), None)
        if selected is None or not selected["supported"]:
            raise PythonFailure(
                "invalid_python",
                422,
                (selected or {}).get("diagnostic")
                or "Choose a supported Python function with named parameters and JSON literal defaults.",
            )
        name = value["name"] or selected["name"]
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise PythonFailure("invalid_name", 422, "Enter a function name of at most 200 characters.")
        dependencies = value["dependencies"]
        if not isinstance(dependencies, list) or len(dependencies) > 32:
            raise PythonFailure("invalid_dependencies", 422, "Declare at most 32 PyPI requirements.")
        from ..sandbox_dependencies import dependency_preview, stdlib_module_name

        for requirement in dependencies:
            try:
                if not isinstance(requirement, str) or len(requirement) > 200:
                    raise InvalidRequirement("Invalid requirement")
                if stdlib_module_name(requirement):
                    continue
                parsed = Requirement(requirement)
                if parsed.url is not None or not re.fullmatch(r'[A-Za-z0-9_.+<>=!~,*;\[\] ()"\-]+', requirement):
                    raise InvalidRequirement("Only PyPI requirements are supported")
            except InvalidRequirement as exc:
                raise PythonFailure(
                    "invalid_dependencies",
                    422,
                    "Use PyPI package names and version constraints, not URLs or installer options.",
                ) from exc
        if value["provenance"] not in {"owner", "generated", "external"}:
            raise PythonFailure("invalid_provenance", 422, "Choose owner, generated, or external provenance.")
        preview = dependency_preview(dependencies)
        dependencies = preview["install"]
        extra = {"dependency_preview": preview}
        if value["provenance"] != "owner":
            if _host_decision is None:
                if value.get("model_access"):
                    raise PythonFailure(
                        "sandbox_model_access_unavailable",
                        422,
                        "Generated/external Docker code cannot receive trusted owner model credentials.",
                    )
                extra.update(self.sandbox.binding(value.get("sandbox_profile")))
            else:
                extra.update(code_placement=deepcopy(_host_decision), trust_mode="host_consented_code")
        elif "sandbox_profile" in value:
            raise PythonFailure(
                "sandbox_provenance_required",
                422,
                "Sandbox profiles apply to generated/external code. Owner code uses trusted local execution.",
            )
        if _generated_by is not None:
            extra["generated_by"] = deepcopy(_generated_by)
        if _reviewed_from is not None:
            extra["reviewed_from"] = deepcopy(_reviewed_from)
        if _dependency_review is not None:
            if _dependency_review["state"] != "ready" or _dependency_review["dependencies"] != dependencies:
                raise PythonFailure("sandbox_dependency_review_changed", 409, "The reviewed dependencies changed.")
            extra.update(
                dependency_lock=deepcopy(_dependency_review["lock"]), dependency_review_id=_dependency_review["id"]
            )
        with self.lock, self.store.transaction() as c:
            request = {
                **value,
                **({"function_id": function_id} if function_id else {}),
                **{k: v for k, v in extra.items() if k in {"reviewed_from", "dependency_review_id"}},
            }
            prior = self._prior(c, request)
            if prior:
                return self._get("solutions", prior, c)
            saved = {
                **value,
                "dependencies": dependencies,
                "side_effects": value.get("side_effects", True),
                "id": new_id(),
                "state": "draft",
                "name": name,
                "entrypoint": selected["name"],
                "input_schema": selected["input_schema"],
                "input_order": selected["input_order"],
                "source_digest": digest(
                    {
                        "source": value["source"],
                        "dependencies": dependencies,
                        "entrypoint": selected["name"],
                        **({"side_effects": value["side_effects"]} if "side_effects" in value else {}),
                        **({"model_access": value["model_access"]} if "model_access" in value else {}),
                        **{
                            k: v
                            for k, v in extra.items()
                            if k
                            in {
                                "code_placement",
                                "sandbox_profile",
                                "sandbox_digest",
                                "dependency_lock",
                                "reviewed_from",
                            }
                        },
                    }
                ),
                "trust_mode": "docker_sandbox" if extra.get("sandbox_profile") else "trusted_local",
                "created_at": time.time(),
                "notice": "Container limits enforced by Docker" if extra.get("sandbox_profile") else NOTICE,
                **extra,
            }
            saved = self.functions.put(saved, c, function_id=function_id)
            self._record(c, request, saved["id"])
            return saved

    def approve(self, entity, value):
        self._mutation()
        if set(value) != {"operation_id", "source_digest"}:
            raise PythonFailure("invalid_schema", 400, "Approve the exact source and dependencies shown.")
        request = {**value, "solution_id": entity, "kind": "approve"}
        with self.lock, self.store.transaction() as c:
            saved = self._get("solutions", entity, c)
            prior = self._prior(c, request)
            if prior:
                return saved
            if saved["state"] == "migration_pending":
                raise PythonFailure(
                    "migration_review_required", 409, "This historical Function needs migration review before changes."
                )
            if saved["source_digest"] != value["source_digest"]:
                raise PythonFailure("source_changed", 409, "The source changed. Review it again before approval.")
            if saved["provenance"] != "owner":
                raise PythonFailure(
                    "owner_code_required",
                    403,
                    "Only code you added yourself can be approved for trusted local execution.",
                )
            saved["state"] = "approved"
            saved["approved_at"] = time.time()
            self._put("solutions", saved, c)
            self._record(c, request, entity)
            return saved

    def approve_sandbox(self, entity, value):
        self._mutation()
        from ..sandbox_profile import confirmations

        if type(value) is not dict or set(value) != {
            "operation_id",
            "source_digest",
            "sandbox_digest",
            "confirmations",
        }:
            raise PythonFailure(
                "invalid_schema",
                400,
                "Approve the exact code, dependency lock and sandbox profile, confirming each weakening separately.",
            )
        request = {**value, "solution_id": entity, "kind": "approve_sandbox"}
        with self.lock, self.store.transaction() as c:
            saved = self._get("solutions", entity, c)
            if self._prior(c, request):
                return saved
            if saved["state"] == "deleted":
                raise PythonFailure(
                    "draft_deleted",
                    409,
                    "This generated draft was deleted from Library. Its historical source is read-only.",
                )
            if (
                saved.get("trust_mode") != "docker_sandbox"
                or saved["provenance"] not in {"generated", "external"}
                or saved["source_digest"] != value["source_digest"]
                or saved["sandbox_digest"] != value["sandbox_digest"]
            ):
                raise PythonFailure(
                    "sandbox_proposal_changed",
                    409,
                    "The code or sandbox profile changed. Review this exact new version.",
                )
            confirmations(saved["sandbox_weakenings"], value["confirmations"])
            if saved["dependencies"] and not saved.get("dependency_lock"):
                raise PythonFailure(
                    "sandbox_dependencies_review_required",
                    409,
                    "Prepare and review the exact binary dependency lock first.",
                )
            saved.update(state="approved", approved_at=time.time())
            self._put("solutions", saved, c)
            self._record(c, request, entity)
            return saved

    def adopt(self, entity, value):
        self._mutation()
        if (
            type(value) is not dict
            or set(value) != {"operation_id", "source_digest", "confirm_manual_review"}
            or value["confirm_manual_review"] is not True
        ):
            raise PythonFailure(
                "manual_review_required",
                403,
                "Read the complete source and dependencies before adopting this code as trusted owner code.",
            )
        saved = self.functions.get(entity)
        if saved["source_digest"] != value["source_digest"] or saved["provenance"] not in {"generated", "external"}:
            raise PythonFailure("source_changed", 409, "Review the exact generated/external version first.")
        body = {k: saved[k] for k in ("source", "filename", "entrypoint", "name", "dependencies", "side_effects")}
        return self.save(
            {**body, "operation_id": value["operation_id"], "provenance": "owner"},
            function_id=saved["function_id"],
            _reviewed_from=saved["function_ref"],
        )

    def revoke(self, entity, value):
        self._mutation()
        if set(value) != {"operation_id", "source_digest"}:
            raise PythonFailure("invalid_schema", 400, "Revoke the exact Function version shown.")
        request = {**value, "solution_id": entity, "kind": "revoke"}
        with self.lock, self.store.transaction() as c:
            saved = self._get("solutions", entity, c)
            if self._prior(c, request):
                return saved
            if value["source_digest"] != saved["source_digest"]:
                raise PythonFailure("source_changed", 409, "The Function version changed.")
            saved["state"] = "revoked"
            self._put("solutions", saved, c)
            self._record(c, request, entity)
            return saved

    def usage(self):
        from ..personal_admission import amounts

        keys = ("memory_bytes", "cpu_millicores", "processes")
        totals = dict.fromkeys(keys, 0)
        ended = tuple(sorted(TERMINAL - {"unknown"}))
        # Resource accounting is independent of the paginated history view.
        # Project only reservation fields: completed source/results can be large
        # and must not be decoded merely to discover that their hold has ended.
        # Unknown outcomes and any unconfirmed END retain their reservation.
        with self.store.transaction() as c:
            rows = c.execute(
                """SELECT json_extract(body,'$.admission.demand'),
                json_extract(body,'$.memory_bytes'),json_extract(body,'$.cpu_millicores'),json_extract(body,'$.processes'),
                json_type(body,'$.memory_bytes'),json_type(body,'$.cpu_millicores'),json_type(body,'$.processes')
                FROM python_tasks WHERE coalesce(json_extract(body,'$.state'),'unknown') NOT IN ("""
                + ",".join("?" for _ in ended)
                + """ )
                OR json_type(body,'$.exit_confirmed') IS NOT 'true'""",
                ended,
            )
            for row in rows:
                demand = amounts((decode(row[0]) if row[0] is not None else None) or tool_demand())
                for index, key in enumerate(keys):
                    observed = row[index + 1] if row[index + 4] is not None else 0
                    totals[key] += max(demand[key], observed)
        return totals

    def _admission(self, saved=None):
        from ..personal_admission import check

        sandbox = saved is not None and saved.get("trust_mode") == "docker_sandbox"
        if sandbox:
            from ..sandbox_profile import demand

            wanted = demand(saved["sandbox_profile"], saved.get("dependency_lock", {}).get("total_bytes", 0))
        else:
            wanted = tool_demand()
        accepted = check(self.service, wanted)
        return {
            "trust_mode": "docker_sandbox" if sandbox else "trusted_local",
            "resource_mode": "docker_limits" if sandbox else "admission_monitoring",
            **accepted,
            "notice": "Container limits enforced by Docker" if sandbox else RESOURCE_NOTICE,
        }

    def run(self, value, *, source="Personal", scope=None, request_tag=None, agent_context=None, _sandbox_grant=None):
        self._mutation()
        if not {"operation_id", "solution_id", "arguments", "timeout_seconds"} <= set(value) or set(value) - {
            "operation_id",
            "solution_id",
            "arguments",
            "timeout_seconds",
            "model_plan_digest",
        }:
            raise PythonFailure("invalid_schema", 400, "Provide a solution, arguments, timeout, and operation ID.")
        if (
            type(value["timeout_seconds"]) not in {int, float}
            or not 0 < value["timeout_seconds"] <= workload_limits(self.service)["seconds"]
        ):
            raise PythonFailure(
                "invalid_timeout",
                422,
                "Choose a positive timeout within the selected workload profile. Review Resources → Workload profiles to increase it.",
            )
        request = {
            **value,
            **({"agent_context": agent_context} if agent_context else {}),
            "source": source,
            "kind": "run",
            **({"mcp_connection_id": scope} if scope else {}),
            **({"mcp_request_digest": request_tag} if request_tag else {}),
        }
        with self.lock:
            with self.store.transaction() as c:
                prior = self._prior(c, request)
                if prior:
                    return self._get("tasks", prior, c)
                saved = self._get("solutions", value["solution_id"], c)
            sandbox = saved.get("trust_mode") == "docker_sandbox"
            host_consented = saved.get("code_placement", {}).get("placement") == "host"
            if _sandbox_grant is not None:
                from ..sandbox import ProposalGrant
                from ..code_placements import HostProposalGrant

                if not (
                    sandbox
                    and isinstance(_sandbox_grant, ProposalGrant)
                    or host_consented
                    and isinstance(_sandbox_grant, HostProposalGrant)
                ):
                    raise PythonFailure(
                        "approval_required", 403, "This task has no exact proposal approval for its placement."
                    )
                _sandbox_grant.verify(saved)
            if host_consented:
                self.service.code_placements.guard(saved)
            if (saved["state"] != "approved" and _sandbox_grant is None) or (
                saved["provenance"] != "owner" and not sandbox and not host_consented
            ):
                raise PythonFailure("approval_required", 403, "Review and approve this code before running it.")
            from ..function_inputs import arguments_for

            arguments = arguments_for(saved["input_schema"], value["arguments"])
            model_plan = None
            if "model_plan_digest" in value:
                if agent_context or not saved.get("model_access") or not isinstance(value["model_plan_digest"], str):
                    raise PythonFailure("invalid_schema", 422, "Review the Function model plan before running.")
                model_plan = self.model_calls.plan(saved, arguments)
                if value["model_plan_digest"] != model_plan["digest"]:
                    raise PythonFailure(
                        "function_model_plan_changed",
                        409,
                        "The models, placements or configuration changed. Review the current Function model plan before running again. No alternative model was launched.",
                    )
            engine = None
            if sandbox:
                from spl.core.node_runtime import DockerNodeRuntime

                engine = DockerNodeRuntime().prepare_source(saved, self.sandbox)
                python, commands, ready = None, [], None
            else:
                try:
                    python, commands, ready = self.environment.function(saved)
                except EnvironmentError as exc:
                    raise PythonFailure("python_unavailable", 409, str(exc)) from exc
            admission = self._admission(saved)
            entity = new_id()
            directory = self.root / entity
            directory.mkdir(mode=0o700)
            if hasattr(self.service, "media"):
                media_scope = (
                    ("agent", agent_context["root_run_id"])
                    if agent_context
                    else ("mcp", scope)
                    if scope
                    else ("owner", self.store.owner_id)
                )
                arguments = self.service.media.bind(arguments, media_scope, ("function", entity))
            source_path = directory / saved["filename"]
            source_path.write_text(saved["source"])
            model_context = (
                None
                if sandbox
                else self.model_calls.prepare(
                    saved,
                    entity,
                    directory,
                    bound_access=model_plan["access"] if model_plan else (agent_context or {}).get("task_model_access"),
                )
            )
            from spl.runtime_environment import provided_framework_dependencies

            job = {
                "provided_framework": bool(provided_framework_dependencies(saved["dependencies"])),
                "model_context": model_context,
                "model_client": str(Path(__file__).parents[2] / "model_client.py"),
                "python": python,
                "commands": commands,
                "environment_ready": ready,
                "dependencies": saved["dependencies"],
                "runner": str(Path(__file__).with_name("runner.py")),
                "worker_result": str(directory / "result.json"),
                "source_path": str(source_path),
                "filename": saved["filename"],
                "entrypoint": saved["entrypoint"],
                "arguments": arguments,
                "timeout_seconds": value["timeout_seconds"],
                "memory_limit_bytes": sum(
                    admission["demand"].get(k, 0)
                    for k in ("resident_bytes", "scratch_bytes", "loading_bytes", "tool_bytes")
                )
                or admission["demand"].get("memory_bytes", 512 << 20),
            }
            if sandbox:
                job = self.sandbox.job(saved, arguments, directory, value["timeout_seconds"], engine)
            else:
                job["server_environment"] = {
                    **os.environ,
                    "SPL_PERSONAL_TELEMETRY_POLICY": str(self.store.home / "telemetry-receipts-policy.json"),
                }
            if agent_context:
                parent = self.service.agents._read(agent_context["agent_run_id"])
                job["model_queue_seconds"] = parent.get("wait_timeouts", {}).get("queue_seconds", 1800)
            if _sandbox_grant is not None:
                _sandbox_grant.verify(saved)
            write_json(directory / "job.json", job)
            task = {
                "id": entity,
                **(agent_context or {}),
                "solution_id": saved["id"],
                "name": saved["name"],
                "function": saved["entrypoint"],
                "function_ref": saved["function_ref"],
                "engine": "docker_sandbox" if sandbox else "trusted_local_python",
                **({"mcp_connection_id": scope} if scope else {}),
                **({"mcp_request_digest": request_tag} if request_tag else {}),
                "arguments": arguments,
                "source": source,
                "approval_mode": "one_shot" if _sandbox_grant is not None else "version",
                "trust_mode": "docker_sandbox"
                if sandbox
                else "host_consented_code"
                if host_consented
                else "trusted_local",
                **({"code_placement": saved["code_placement"]} if host_consented else {}),
                **(
                    {k: saved[k] for k in ("sandbox_digest", "sandbox_weakenings", "sandbox_warnings")}
                    if sandbox
                    else {}
                ),
                "state": "queued",
                "created_at": time.time(),
                "result": None,
                "error": None,
                "stdout": "",
                "stderr": "",
                "events": [],
                "exit_confirmed": False,
                "memory_bytes": 0,
                "logs_truncated": False,
                "model_token_limit": model_context["token_limit"] if model_context else 0,
                "model_usage": {"calls": 0, "tokens": 0},
                "model_calls": [],
                "admission": admission,
                "duration_seconds": 0,
                "revision": 1,
            }
            with self.store.transaction() as c:
                self._put("tasks", task, c)
                self._record(c, request, entity)
            read_fd, write_fd = os.pipe()
            log = (directory / "supervisor.log").open("wb")
            try:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "spl.personal.local_python.supervisor",
                        str(directory / "job.json"),
                        str(read_fd),
                    ],
                    pass_fds=(read_fd,),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except OSError:
                os.close(write_fd)
                self.model_calls.revoke(entity)
                self.model_calls.drain(entity)
                task.update(
                    state="failed",
                    exit_confirmed=True,
                    error={
                        "type": "SupervisorLaunchError",
                        "message": "The task supervisor could not start. No source code was dispatched.",
                        "frames": [],
                        "traceback": "",
                    },
                )
                self._put("tasks", task)
                return task
            finally:
                os.close(read_fd)
                log.close()
            return self._attach_watcher(task, process, write_fd)

    def _attach_watcher(self, task, process, write_fd):
        entity = task["id"]
        from .process_guard import process_metadata

        try:
            identity = process_metadata(psutil.Process(process.pid))
        except psutil.NoSuchProcess:
            identity = {
                "pid": process.pid,
                "started_at": None,
                "kernel_started_at": None,
                "ended_at_launch": process.poll() is not None,
            }
        except psutil.AccessDenied:
            identity = {"pid": process.pid, "started_at": None, "kernel_started_at": None}
        task["supervisor"] = identity
        self._put("tasks", task)
        thread = Thread(target=self._watch, args=(entity, process, write_fd), daemon=True)
        self.jobs[entity] = {"process": process, "pipe": write_fd, "thread": thread}
        try:
            thread.start()
        except RuntimeError:
            # Closing the existing owner pipe makes its independent watchdog
            # drain Python AND Docker. Do not leave an unwatched live handle.
            os.close(write_fd)
            self.jobs.pop(entity, None)
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                pass
            self.model_calls.revoke(entity)
            self.model_calls.drain(entity)
            task = self._snapshot(entity, terminal=True)
            task["monitoring_notice"] = (
                "The task monitor could not start. Owned work was stopped; only independently confirmed END releases resources."
            )
            self._put("tasks", task)
        return task

    def start_preparation(
        self, command, environment, *, operation_id_value, timeout=60, name="Review binary dependencies"
    ):
        """Trusted SDK preparation only; no HTTP/source arguments supply commands."""
        self._mutation()
        from .supervisor import OwnedProcess

        request = {
            "operation_id": operation_id_value,
            "kind": "binary_dependency_metadata",
            "command": command,
            "environment": environment,
            "timeout": timeout,
        }
        with self.lock:
            with self.store.transaction() as c:
                prior = self._prior(c, request)
                if prior:
                    return self._get("tasks", prior, c)
            admission = self._admission()
            entity = new_id()
            directory = self.root / entity
            directory.mkdir(mode=0o700)
            task = {
                "id": entity,
                "solution_id": None,
                "name": name,
                "function": "SDK preparation",
                "function_ref": None,
                "arguments": {},
                "engine": "dependency_preparation",
                "source": "Owner-approved preparation",
                "trust_mode": "trusted_sdk_preparation",
                "state": "queued",
                "created_at": time.time(),
                "result": None,
                "error": None,
                "stdout": "",
                "stderr": "",
                "events": [],
                "exit_confirmed": False,
                "memory_bytes": 0,
                "logs_truncated": False,
                "model_usage": {"calls": 0, "tokens": 0},
                "model_calls": [],
                "admission": admission,
                "duration_seconds": 0,
                "revision": 1,
            }
            with self.store.transaction() as c:
                self._put("tasks", task, c)
                self._record(c, request, entity)
            try:
                owned = OwnedProcess(directory, command, timeout=timeout, environment=environment)
            except OSError:
                task.update(
                    state="failed",
                    exit_confirmed=True,
                    error={
                        "type": "PreparationLaunchError",
                        "message": "The dependency metadata helper could not start.",
                        "frames": [],
                        "traceback": "",
                    },
                )
                self._put("tasks", task)
                return task
            fd = owned.owner_fd
            owned.owner_fd = None
            return self._attach_watcher(task, owned.process, fd)

    def _snapshot(self, entity, *, terminal=False):
        task = self._get("tasks", entity)
        path = self.root / entity / "status.json"
        if path.is_file():
            status = json.loads(path.read_text())
            if (
                status["state"] not in TERMINAL
                or terminal
                or task.get("engine") == "docker_sandbox"
                and status["state"] == "unknown"
            ):
                if task["state"] == "cancelling" and status["state"] not in TERMINAL:
                    status["state"] = "cancelling"
                task.update(status)
        for name in ["stdout", "stderr"]:
            path = self.root / entity / (name + ".log")
            if path.is_file():
                raw = path.read_bytes()[:65536].decode("utf-8", errors="replace")
                task[name] = raw.encode("utf-8")[:65536].decode("utf-8", errors="ignore")
        task["python_exit_confirmed"] = task.get("exit_confirmed", False)
        if not self.model_calls.end_confirmed(task):
            task["exit_confirmed"] = False
            if terminal:
                task.update(
                    state="unknown",
                    error={
                        "type": "ModelOutcomeUnknown",
                        "message": "The Python worker ended, but an accepted model request has not confirmed END. Resources remain reserved.",
                        "frames": [],
                        "traceback": "",
                    },
                )
        reason = self.model_calls.waiting(entity)
        if reason and task["state"] not in TERMINAL | {"cancelling"}:
            task.update(state="queued", queue_reason=reason)
        else:
            task.pop("queue_reason", None)
        if terminal and task["state"] not in TERMINAL:
            task["state"] = "unknown"
            task["error"] = {
                "type": "ProcessOutcomeUnknown",
                "message": "The supervisor ended without confirming the Python process tree.",
                "frames": [],
                "traceback": "",
            }
        if terminal and task["state"] in {"cancelled", "timed_out", "succeeded"} and not task["exit_confirmed"]:
            task["state"] = "unknown"
        task["revision"] += 1
        self._put("tasks", task)
        return task

    def _watch(self, entity, process, owner_fd):
        try:
            while process.poll() is None:
                with self.lock:
                    task = self._get("tasks", entity)
                    if task.get("code_placement"):
                        try:
                            self.service.code_placements.guard(self.functions.get(task["solution_id"]))
                        except PythonFailure:
                            (self.root / entity / "cancel").touch()
                    self.model_calls.pump(entity)
                    self._snapshot(entity)
                time.sleep(0.05)
            self.model_calls.revoke(entity)
            self.model_calls.drain(entity)
            with self.lock:
                self._snapshot(entity, terminal=True)
        except (OSError, ValueError, sqlite3.Error):
            with self.lock:
                task = self._get("tasks", entity)
                task.update(
                    state="unknown",
                    exit_confirmed=False,
                    error={
                        "type": "ControllerIOError",
                        "message": "Task status could not be verified. Owned work is being cancelled; resources remain reserved until END is proven.",
                        "frames": [],
                        "traceback": "",
                    },
                )
                self._put("tasks", task)
            raise
        finally:
            os.close(owner_fd)
            try:
                self.model_calls.revoke(entity)
                self.model_calls.drain(entity)
            finally:
                with self.lock:
                    self.jobs.pop(entity, None)

    def task(self, entity):
        from ..token_limits import function_accounting

        task = self._get("tasks", entity)
        if task.get("model_calls") or task.get("model_token_limit"):
            task["token_accounting"] = function_accounting(task)
        return task

    def reuse_inputs(self, entity):
        """Explicit owner action: rebind only this completed native task's inputs."""
        self._mutation()
        with self.lock:
            task = self.task(entity)
            if task["state"] not in TERMINAL - {"unknown"} or not self.model_calls.end_confirmed(task):
                raise PythonFailure(
                    "task_still_running",
                    409,
                    "Wait for this task and its model runtimes to finish before reusing its inputs.",
                )
            with self.service.media.lock, self.store.transaction() as connection:
                arguments = self.service.media.bind(
                    task["arguments"], ("function", entity), ("owner", self.store.owner_id), conn=connection
                )
            return {"solution_id": task["solution_id"], "arguments": arguments}

    def cancel(self, entity):
        self._mutation()
        with self.lock:
            task = self.task(entity)
            if task["state"] in TERMINAL:
                return task
            (self.root / entity / "cancel").touch()
            self.model_calls.revoke(entity)
            task["state"] = "cancelling"
            self._put("tasks", task)
            return task

    def _recover(self):
        for task in self.list("tasks"):
            if task["state"] in TERMINAL and not (
                task.get("engine") == "docker_sandbox" and task["state"] == "unknown"
            ):
                continue
            identity = task.get("supervisor")
            deadline = time.monotonic() + 4
            alive = False
            if identity and not identity.get("ended_at_launch", False):
                while True:
                    from ..runtime_recovery import process_state

                    state = process_state(identity)
                    alive = state != "absent"
                    if state != "alive" or time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
            current = self._snapshot(task["id"], terminal=not alive)
            if not alive and task.get("engine") == "docker_sandbox" and not current["exit_confirmed"]:
                from spl.daemon.docker_source import recover_source

                if recover_source(self.root / task["id"]):
                    current["exit_confirmed"] = True
            proven = not alive and current["exit_confirmed"]
            current.update(
                state="interrupted" if proven else "unknown",
                result=None,
                recovery={
                    "reason": "personal_process_ended",
                    "action": "The supervisor terminated the owned process tree."
                    if proven
                    else "Process exit is not confirmed. Review Diagnostics before starting replacement work.",
                },
            )
            self._put("tasks", current)

    def close(self):
        with self.lock:
            self.closing = True
            jobs = list(self.jobs.items())
            for entity, job in jobs:
                (self.root / entity / "cancel").touch()
        for entity, job in jobs:
            job["thread"].join(timeout=12 if entity in self.model_calls.scopes else 5)
            if job["thread"].is_alive():
                raise RuntimeError("Local Python process shutdown is not confirmed")
        self.model_calls.close()
