"""Pinned lexical XERJ helper, subordinate to the existing Host/process owner.

No shell, autoindex, Hub, model download, feedback, rerank, or arbitrary endpoint.
"""

from __future__ import annotations
from .shutdown86 import remaining as remaining_shutdown
from contextlib import contextmanager
from contextvars import copy_context
from pathlib import Path
from threading import Event, Thread, RLock
import hashlib
import http.client
import json
import os
import socket
import stat
import subprocess
import time
from typing import Any
from spl._process import run_process_tree
from .dispatch_process import identity, terminate_owned, child_environment
from .database import decode, encode
from .validation import canonical, digest, new_id, validate
from .model_catalog import ModelError
from .errors import ErrorCode, PersonalError
from .context_policy import closed
from .context_paths import directory as owned_directory, read_file, hash_file
from .context_diagnostics import diagnostic, failure_result

VERSION = "1.0.0-rc.100"
ARCHIVE = "c88fdcb99c4155d2f7260138c3a5898d0f3cf6b07cd208895137ff03c52b9d1a"


class Retrieval:
    def __init__(self, context: Any, descriptor: dict):
        self.context = context
        self.store = context.store
        self.host = context.host
        self.lock = RLock()
        self.thread = None
        self.witness = None
        self.child = None
        self.lease = None
        self.port = None
        self.key = None
        self.server_error = None
        closed(descriptor, {"component", "version", "archive_sha256", "executable_sha256", "executable"})
        path = Path(descriptor["executable"])
        root = self.store.home / "context09/components"
        if (
            descriptor["component"] != "xerj"
            or descriptor["version"] != VERSION
            or descriptor["archive_sha256"] != ARCHIVE
            or not path.is_relative_to(root)
            or path != path.resolve()
        ):
            raise ModelError("component_descriptor_invalid")
        st = path.lstat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or st.st_uid != os.getuid()
            or st.st_mode & 0o022
            or st.st_size > 192 << 20
        ):
            raise ModelError("component_integrity_failed")
        self.descriptor = descriptor
        self.executable = path
        self.root = self.store.home / "context09/corpora"
        self.job_op = None
        self.deadline = None
        self.actions = 0
        # No automatic restart or adoption. Previous unresolved jobs retain their lease.
        with self.store.transaction() as c:
            from .restore15 import archived

            for r in c.execute("SELECT id FROM context09_jobs WHERE state IN('accepted','running')").fetchall():
                if not archived(self.store.home, "context", r[0]):
                    c.execute(
                        "UPDATE context09_jobs SET state='unknown',reason='controller_restart_requires_explicit_reconciliation' WHERE id=?",
                        (r[0],),
                    )
            self.unresolved = any(
                not archived(self.store.home, "context", r[0])
                for r in c.execute("SELECT id FROM context09_jobs WHERE state='unknown'")
            )
        self.cleanup_errors = []
        self.no_start_proven = False
        self.server_exception = None

    def _require_owner_available(self) -> None:
        if (
            self.unresolved
            or self.thread is not None
            or self.lease is not None
            or self.witness is not None
            or self.child is not None
            or self.cleanup_errors
        ):
            raise ModelError("previous_context_owner_end_unknown")

    def job(self, key: str) -> dict:
        validate("personal_id", key)
        with self.store.transaction() as c:
            r = c.execute("SELECT * FROM context09_jobs WHERE id=?", (key,)).fetchone()
        if not r:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return {
            **dict(r),
            "body": decode(r["body"]),
            "process": decode(r["process"]) if r["process"] else None,
            "result": decode(r["result"]) if r["result"] else None,
        }

    def _update(self, key: str, state: str, reason: str, result: Any = None) -> None:
        with self.store.transaction() as c:
            c.execute(
                "UPDATE context09_jobs SET state=?,reason=?,result=? WHERE id=?",
                (state, reason, encode(result) if result is not None else None, key),
            )
            self.context.accounting.settle(c, key, state, reason, result)

    def _before_start(self, op: str) -> None:
        self._current_sources(op)
        if self.context.accounting.check(op):
            raise ModelError("context_job_cancelled")

    def _current_sources(self, op: str) -> None:
        with self.store.transaction() as c:
            row = c.execute("SELECT body FROM context09_jobs WHERE id=?", (op,)).fetchone()
            if not row:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            from .context_components18 import require

            require(c, self.descriptor)
            body = decode(row[0])
            manifest = body["manifest"]
            from .context_retention15 import deleted, rebuild_allowed

            rebuilding = body.get("rebuild_deleted_index", False) and rebuild_allowed(c, manifest["generation"])
            if (deleted(c, "index", manifest["generation"]) and not rebuilding) or deleted(
                c, "component", digest(self.descriptor)
            ):
                raise ModelError("context_target_deleted")
            self.context.sources.check_current(c, manifest)

    def _request(self, method: str, path: str, body: Any = None, *, auth: bool = True) -> tuple[int, dict]:
        if self.job_op:
            if self.context.accounting.check(self.job_op):
                raise ModelError("context_job_cancelled")
            self._current_sources(self.job_op)
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise ModelError("context_job_deadline")
        self.actions += 1
        if self.actions > 20:
            raise ModelError("context_job_action_limit")
        if self.thread is None or self.port is None or self.key is None:
            raise ModelError("xerj_not_running")
        if not (path == "/v1/health" or path == "/v1/indices" or path.startswith("/v1/indices/c09_")):
            raise ModelError("xerj_scope_denied")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        res = None
        primary = None
        try:
            headers = {"Content-Type": "application/json", "Connection": "close"}
            if auth:
                headers["Authorization"] = "ApiKey " + self.key
            conn.request(method, path, None if body is None else canonical(body), headers)
            res = conn.getresponse()
            raw = res.read(1048577)
            if len(raw) > 1048576:
                raise ModelError("xerj_response_limit")
            return res.status, json.loads(raw)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            primary = ModelError("xerj_protocol_error")
            raise primary from exc
        except BaseException as exc:
            primary = exc
            raise
        finally:
            errors = []
            for phase, owner in [("response_close", res), ("connection_close", conn)]:
                if owner is None:
                    continue
                try:
                    owner.close()
                except BaseException as exc:
                    exc.add_note(phase)
                    errors.append(exc)
            if errors:
                error = BaseExceptionGroup(
                    "XERJ HTTP operation and cleanup errors", ([primary] if primary else []) + errors
                )
                error.physical_io_end_unknown = True
                raise error

    def _call(self, method: str, path: str, body: Any = None) -> dict:
        status, result = self._request(method, path, body)
        if not 200 <= status < 300 or not isinstance(result, dict) or "data" not in result:
            raise ModelError("xerj_protocol_error")
        return result["data"]

    def _start(self, op: str, directory: Path) -> None:
        self._require_owner_available()
        self.host.require_boundary("context09.xerj_start")
        self.job_op = op
        self.deadline = time.monotonic() + 60
        self.actions = 0
        self.key = None
        self.witness = None
        self.child = None
        self.server_error = None
        self.no_start_proven = False
        self.server_exception = None
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            es = sock.getsockname()[1]
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            grpc = sock.getsockname()[1]
        demand = dict(
            schema_version=1,
            resource_class="tool",
            resident_bytes=512 << 20,
            scratch_bytes=0,
            loading_bytes=0,
            tool_bytes=0,
            vram_bytes=0,
            disk_bytes=128 << 20,
            cpu_millicores=1000,
            processes=1,
            required_enforcement="admission_monitoring",
        )
        lease = "context09:" + self.store.installation_id + ":" + op
        self.lease = lease
        with self.store.transaction() as c:
            c.execute("UPDATE context09_jobs SET lease=? WHERE id=?", (lease, op))
        receipt = self.host.request(
            "context09:" + self.store.installation_id,
            lease,
            demand,
            consumer=dict(kind="xerj_lexical09", operation_id=op),
        )
        if receipt["state"] != "reserved":
            self.context.service.inference._refuse_admission(lease, receipt)
        # Admission precedes CPU/file work; index writes belong to this process lease.
        with self.context.service.models.verification_io():
            with owned_directory(self.store, self.executable.parent) as fd:
                if hash_file(fd, self.executable.name, maximum=192 << 20) != self.descriptor["executable_sha256"]:
                    raise ModelError("component_integrity_failed")
            with owned_directory(self.store, directory, create=True):
                pass
            # The fixed config basename is the operation nonce, an exact argv token.
            # identity() deliberately refuses witnesses without that token.
            data = directory / "data"
            cfg = directory / op
            with owned_directory(self.store, data, create=True):
                pass
            # Pinned source config. Auth on; all listeners loopback. No embedding/provider
            # env inherited. Lexical mappings never invoke a neural embedding path.
            config = f'[server]\nbind_address="127.0.0.1"\nrest_port={port}\nes_compat_port={es}\ngrpc_port={grpc}\ndata_dir={json.dumps(str(data))}\n[auth]\nenabled=true\n[rerank]\nenabled=false\n[storage]\nwal_sync="sync"\nwal_max_size_mb=8\nflush_size_mb=4\n[logging]\naccess_log=false\n'
            with owned_directory(self.store, directory) as fd:
                target = os.open(op, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
                with os.fdopen(target, "w") as f:
                    f.write(config)
                    f.flush()
                    os.fsync(f.fileno())
        ready = Event()
        command = [
            str(self.executable),
            "--config",
            op,
            "--embed-mode",
            "lexical",
            "--decide-mode",
            "history",
            "--disable-feedback",
            "--no-auto-port",
        ]

        @contextmanager
        def start():
            entered = False
            try:
                with self.host.start_fence(lease, before_start=lambda: self._before_start(op)) as bind:

                    def spawned(child):
                        self.child = child
                        end = time.monotonic() + 1
                        while True:
                            try:
                                self.witness = identity(child.pid, op)
                                break
                            except Exception:
                                if time.monotonic() > end or child.poll() is not None:
                                    raise
                                time.sleep(0.01)
                        with self.store.transaction() as c:
                            c.execute(
                                "UPDATE context09_jobs SET process=?,state='running',reason='owned_process_bound' WHERE id=?",
                                (encode(self.witness), op),
                            )
                        bind(self.witness)
                        ready.set()

                    entered = True
                    yield spawned
            except BaseException:
                # start_context has not yielded: run_process_tree cannot have called Popen.
                if not entered:
                    self.no_start_proven = True
                raise

        def serve():
            try:
                env = child_environment(directory / "tmp")
                env.update(
                    TOKIO_WORKER_THREADS="1", RAYON_NUM_THREADS="1", RUST_LOG="warn", XERJ_DISABLE_FEEDBACK="true"
                )
                result = run_process_tree(
                    command,
                    cwd=directory,
                    env=env,
                    timeout=60,
                    stdout_target=subprocess.DEVNULL,
                    stderr_target=subprocess.PIPE,
                    start_context=start,
                )
                self.server_error = dict(
                    returncode=result.returncode,
                    stderr_digest=hashlib.sha256((result.stderr or "").encode()).hexdigest(),
                    stderr_bytes=len((result.stderr or "").encode()),
                )
            except BaseException as exc:
                self.server_exception = exc
                self.server_error = dict(
                    type=type(exc).__name__,
                    code=str(getattr(exc, "code", "xerj_worker_error")),
                    detail_digest=hashlib.sha256(str(exc).encode()).hexdigest(),
                    detail_bytes=len(str(exc).encode()),
                    diagnostic=diagnostic(exc),
                )
            finally:
                ready.set()

        # Carry the trusted current Task turn to the actual start-fence writer.
        # A bare worker Thread loses the ContextVar used by dependency_valid.
        worker_context = copy_context()
        self.port = port
        self.thread = Thread(target=worker_context.run, args=(serve,), name="context09-owned-xerj", daemon=True)
        self.thread.start()
        if not ready.wait(5) or self.witness is None:
            if self.no_start_proven and self.server_exception is not None:
                raise self.server_exception
            raise ModelError("xerj_start_unknown")
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if not self.thread.is_alive():
                raise ModelError("xerj_start_failed")
            if self.context.accounting.check(op):
                raise ModelError("context_job_cancelled")
            keyfile = data / "admin.key"
            if keyfile.exists():
                with self.context.service.models.verification_io(), owned_directory(self.store, data) as fd:
                    st = os.stat("admin.key", dir_fd=fd, follow_symlinks=False)
                    if st.st_mode & 0o077:
                        raise ModelError("xerj_auth_file_invalid")
                    self.key = read_file(fd, "admin.key", maximum=256).decode().strip()
                if 8 <= len(self.key) <= 256:
                    try:
                        if self._request("GET", "/v1/health")[0] == 200:
                            return
                    except ModelError:
                        pass
            time.sleep(0.05)
        raise ModelError("xerj_start_deadline")

    def _stop(self) -> bool:
        ended = self.thread is None or getattr(self, "no_start_proven", False)
        errors = []
        if self.witness is not None:
            try:
                ended = terminate_owned(self.witness)
            except BaseException as exc:
                ended = False
                errors.append(
                    dict(
                        phase="terminate_owned",
                        type=type(exc).__name__,
                        code=str(getattr(exc, "code", type(exc).__name__)),
                    )
                )
        if self.thread is not None:
            try:
                self.thread.join(remaining_shutdown(3))
                ended = ended and not self.thread.is_alive()
            except BaseException as exc:
                ended = False
                errors.append(
                    dict(
                        phase="worker_join", type=type(exc).__name__, code=str(getattr(exc, "code", type(exc).__name__))
                    )
                )
        if self.lease:
            try:
                if not self.host.release(self.lease):
                    ended = False
            except BaseException as exc:
                ended = False
                errors.append(
                    dict(
                        phase="lease_release",
                        type=type(exc).__name__,
                        code=str(getattr(exc, "code", type(exc).__name__)),
                    )
                )
        self.cleanup_errors = errors
        if ended:
            self.thread = None
            self.child = None
            self.witness = None
            self.key = None
            self.port = None
            self.lease = None
        return ended

    def prepare(self, b: dict) -> dict:
        closed(b, {"operation_id", "sources", "manifest_digest"})
        validate("personal_id", b["operation_id"])
        op = b["operation_id"]
        hashed = digest(b)
        with self.lock:
            with self.store.transaction() as c:
                r = c.execute("SELECT digest FROM context09_jobs WHERE id=?", (op,)).fetchone()
            if r:
                if r[0] != hashed:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return self.job(op)
            self._require_owner_available()
            from .context_components18 import require

            with self.store.transaction() as c:
                require(c, self.descriptor)
            m = self.context.sources.manifest(b["sources"])
            with self.store.transaction() as c:
                from .context_retention15 import deleted, rebuild_allowed

                rebuilding = deleted(c, "index", m["generation"])
                if rebuilding and not rebuild_allowed(c, m["generation"]):
                    raise ModelError("index_delete_cleanup_pending_resume_same_key")
            if m["generation"] != b["manifest_digest"]:
                raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            try:
                budget_task = self.context.accounting.begin(
                    op, dict(kind="xerj_prepare", request=b), tokens=0, active_ms=60000
                )
            except PersonalError as exc:
                if not getattr(exc, "context_budget_not_accepted", False):
                    raise
                # Definitive rejection before accounting acceptance or any process/file work.
                # Preserve the exact refusal as a durable receipt; the same key cannot retry.
                refusal = getattr(exc, "resource_refusal", None)
                result = dict(
                    outcome="not_accepted",
                    error_code=str(exc.code),
                    resource_refusal=refusal,
                    physical_end="payload_never_dispatched",
                    used_actions=0,
                    tokens=0,
                )
                body = dict(
                    task_id=None,
                    request=b,
                    manifest=m,
                    component=self.descriptor,
                    resource_profile=self.host.execution_profile(),
                    acceptance="rejected_before_budget",
                )
                with self.store.transaction() as c:
                    from .context_registration96 import require_registration

                    require_registration(c, op)
                    c.execute(
                        "INSERT INTO context09_jobs VALUES(?,?,?,'failed',?,NULL,NULL,?)",
                        (op, hashed, encode(body), refusal["reason"] if refusal else str(exc.code), encode(result)),
                    )
                return self.job(op)
            body = dict(
                task_id=budget_task,
                request=b,
                manifest=m,
                component=self.descriptor,
                resource_profile=self.host.execution_profile(),
                limits=dict(actions=20, active_ms=60000, retained_bytes=128 << 20, tokens=0),
                budget=dict(used_actions=0, active_ms=0),
            )
            body["rebuild_deleted_index"] = rebuilding
            with self.store.transaction() as c:
                from .context_registration96 import require_registration

                require_registration(c, op)
                c.execute(
                    "INSERT INTO context09_jobs VALUES(?,?,?,'accepted','explicit_preparation',NULL,NULL,NULL)",
                    (op, hashed, encode(body)),
                )
                from .context_registration96 import record_bound

                record_bound(c, op, family="context09", request_digest=hashed)
            directory = self.root / m["generation"]
            index = "c09_" + m["generation"][:32]
            started = time.monotonic()
            result = None
            primary = None
            try:
                self._start(op, directory)
                # A full generation is indexed once; index is expendable, manifest authoritative.
                try:
                    self._call("GET", "/v1/indices/" + index)
                    exists = True
                except ModelError:
                    exists = False
                if not exists:
                    self._call(
                        "POST",
                        "/v1/indices",
                        dict(
                            name=index,
                            fields=[
                                dict(name=k, field_type="keyword")
                                for k in ("project_id", "generation", "source_id", "sha256")
                            ]
                            + [
                                dict(name="source_revision", field_type="long"),
                                dict(name="content", field_type="text"),
                            ],
                        ),
                    )
                    docs = []
                    for s in m["sources"]:
                        docs.append(
                            dict(
                                id=s["id"] + ":" + str(s["revision"]),
                                project_id=m["project_id"],
                                generation=m["generation"],
                                source_id=s["id"],
                                source_revision=s["revision"],
                                sha256=s["sha256"],
                                content=self.store.read_artifact(s["artifact"]["id"]).decode("utf8"),
                            )
                        )
                    self._call("POST", "/v1/indices/" + index + "/docs", docs)
                    self._call("POST", "/v1/indices/" + index + "/_flush", {})
                self.context.sources.check_manifest(m)
                unauth = self._request("GET", "/v1/indices/" + index, auth=False)[0]
                if unauth not in (401, 403):
                    raise ModelError("xerj_auth_not_enforced")
                result = dict(
                    schema_version=1,
                    id=m["generation"],
                    revision=1,
                    manifest=m,
                    index=index,
                    component=self.descriptor,
                    state="prepared",
                    auth="enforced",
                    physical_end="pending",
                    budget=dict(used_actions=len(m["sources"]) + 5, active_ms=int((time.monotonic() - started) * 1000)),
                    retained_bytes=sum(p.stat().st_size for p in directory.rglob("*") if p.is_file()),
                )
            except BaseException as exc:
                primary = exc
            ended = self._stop()
            io_unknown = (
                diagnostic(primary)["physical_io_end_unknown"]
                or diagnostic(self.server_exception)["physical_io_end_unknown"]
            )
            if not ended or io_unknown:
                self.unresolved = True
                self._update(
                    op,
                    "unknown",
                    "io_end_unknown" if io_unknown else "process_end_unknown",
                    dict(
                        **failure_result(
                            primary,
                            process_end="owned_tree_ended" if ended else "unknown",
                            io_end="unknown" if io_unknown else "parent_handles_closed",
                            cleanup_errors=self.cleanup_errors,
                        ),
                        server=self.server_error,
                        server_diagnostic=diagnostic(self.server_exception),
                    ),
                )
                return self.job(op)
            if primary is not None:
                self._update(
                    op,
                    "failed",
                    str(getattr(primary, "code", type(primary).__name__)),
                    dict(
                        **failure_result(
                            primary,
                            process_end="owned_tree_ended",
                            io_end="parent_handles_closed",
                            cleanup_errors=self.cleanup_errors,
                        ),
                        server=self.server_error,
                        server_diagnostic=diagnostic(self.server_exception),
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    ),
                )
                return self.job(op)
            result["physical_end"] = "owned_tree_ended"
            with self.store.transaction() as c:
                rev = c.execute(
                    "SELECT COALESCE(max(revision),0)+1 FROM context09_corpora WHERE id=?", (m["generation"],)
                ).fetchone()[0]
                result["revision"] = rev
                c.execute("INSERT INTO context09_corpora VALUES(?,?,?)", (m["generation"], rev, encode(result)))
                if rebuilding:
                    c.execute(
                        "INSERT INTO context09_commands VALUES(?,?,?,?)",
                        (
                            new_id(),
                            "context15_index_rebuilt",
                            digest(result),
                            encode(
                                dict(
                                    target=m["generation"],
                                    operation_id=op,
                                    revision=rev,
                                    physical_end="owned_tree_ended",
                                )
                            ),
                        ),
                    )
            self._update(op, "completed", "prepared_and_owned_tree_ended", result)
            return self.job(op)

    def retrieve(
        self,
        refs: list,
        query: str,
        *,
        exhaustive: bool = False,
        operation_id: str | None = None,
        task_id: str | None = None,
        accepted_plan_digest: str | None = None,
    ) -> dict:
        self._require_owner_available()
        from .context_components18 import require

        with self.store.transaction() as c:
            require(c, self.descriptor)
        m = self.context.sources.manifest(refs)
        generation = m["generation"]
        with self.store.transaction() as c:
            r = c.execute(
                "SELECT body FROM context09_corpora WHERE id=? ORDER BY revision DESC LIMIT 1", (generation,)
            ).fetchone()
        with self.store.transaction() as c:
            from .context_retention15 import deleted

            if deleted(c, "index", generation):
                raise ModelError("source_corpus_deleted_explicit_prepare_required")
        if not r:
            raise ModelError("source_corpus_stale_or_unprepared")
        corpus = decode(r[0])
        op = operation_id or new_id()
        body = dict(
            kind="query",
            manifest=m,
            query_digest=digest(query),
            limits=dict(active_ms=30000, actions=3, tokens=0),
            resource_profile=self.host.execution_profile(),
        )
        with self.lock:
            self._require_owner_available()
            if task_id is None:
                body["task_id"] = self.context.accounting.begin(
                    op,
                    dict(kind="xerj_query", manifest_digest=generation, query_digest=digest(query)),
                    tokens=0,
                    active_ms=60000,
                )
            else:
                if not isinstance(accepted_plan_digest, str):
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                plan = self.context.check(self.store.task(task_id)["context"])
                if (
                    plan["digest"] != accepted_plan_digest
                    or plan["source_manifest"] != m
                    or plan["methods"]["retrieval"] != "on"
                ):
                    raise PersonalError(ErrorCode.PIN_MISSING)
                self.context.accounting.attach_task(
                    op,
                    task_id,
                    dict(kind="task_context", accepted_plan_digest=accepted_plan_digest, manifest_digest=generation),
                    tokens=0,
                    active_ms=60000,
                )
                body["task_id"] = task_id

            with self.store.transaction() as c:
                from .context_registration96 import require_registration

                require_registration(c, op)
                c.execute(
                    "INSERT INTO context09_jobs VALUES(?,?,?,'accepted','explicit_query',NULL,NULL,NULL)",
                    (op, digest(body), encode(body)),
                )
                from .context_registration96 import record_bound

                record_bound(c, op, family="context09", request_digest=digest(body))
            primary = None
            result = None
            try:
                self._start(op, self.root / generation)
                filters = [dict(term=dict(project_id=self.store.project_id)), dict(term=dict(generation=generation))]
                query_body = {"bool": {"filter": filters}}
                if not exhaustive:
                    query_body["bool"]["must"] = [{"match": {"content": query[:1024]}}]
                payload = dict(query=query_body, size=16)
                data = self._call("POST", "/v1/indices/" + corpus["index"] + "/search", payload)
                if (
                    not isinstance(data, dict)
                    or not isinstance(data.get("hits"), list)
                    or type(data.get("total")) is not int
                ):
                    raise ModelError("xerj_protocol_error")
                allowed = {s["id"] + ":" + str(s["revision"]): s for s in m["sources"]}
                blocks = []
                for hit in data["hits"]:
                    source = hit.get("_source", {})
                    key = source.get("source_id", "") + ":" + str(source.get("source_revision"))
                    s = allowed.get(key)
                    if (
                        s is None
                        or source.get("project_id") != self.store.project_id
                        or source.get("generation") != generation
                        or source.get("sha256") != s["sha256"]
                    ):
                        raise ModelError("xerj_scope_or_stale_hit")
                    raw = self.store.read_artifact(s["artifact"]["id"]).decode("utf8")
                    if source.get("content") != raw:
                        raise ModelError("xerj_source_mismatch")
                    blocks.append(
                        dict(
                            source=dict(id=s["id"], revision=s["revision"]),
                            sha256=s["sha256"],
                            text=raw,
                            range=[0, len(raw.encode())],
                        )
                    )
                complete = (
                    exhaustive
                    and len(blocks) == len(m["sources"])
                    and len({digest(x["source"]) for x in blocks}) == len(m["sources"])
                )
                coverage = dict(
                    state="complete_selected_sources" if complete else "no_hits" if not blocks else "partial_retrieval",
                    source_count=len(m["sources"]),
                    covered_count=len(blocks),
                    exhaustive=complete,
                    generation=generation,
                )
                if exhaustive and not complete:
                    raise ModelError("exhaustive_coverage_incomplete")
                self.context.sources.check_manifest(m)
                result = dict(
                    blocks=blocks,
                    coverage=coverage,
                    receipt=dict(
                        method="retrieval",
                        requested="on",
                        applied=True,
                        component="xerj:" + VERSION,
                        job_id=op,
                        generation=generation,
                        quality="manual_experiment_auto_off",
                    ),
                )
            except BaseException as exc:
                primary = exc
            ended = self._stop()
            io_unknown = (
                diagnostic(primary)["physical_io_end_unknown"]
                or diagnostic(self.server_exception)["physical_io_end_unknown"]
            )
            if not ended or io_unknown:
                self.unresolved = True
                self._update(
                    op,
                    "unknown",
                    "io_end_unknown" if io_unknown else "process_end_unknown",
                    dict(
                        **failure_result(
                            primary,
                            process_end="owned_tree_ended" if ended else "unknown",
                            io_end="unknown" if io_unknown else "parent_handles_closed",
                            cleanup_errors=self.cleanup_errors,
                        ),
                        server=self.server_error,
                        server_diagnostic=diagnostic(self.server_exception),
                    ),
                )
                raise ModelError("io_end_unknown" if io_unknown else "process_end_unknown") from primary
            if primary:
                self._update(
                    op,
                    "failed",
                    str(getattr(primary, "code", type(primary).__name__)),
                    dict(
                        **failure_result(
                            primary,
                            process_end="owned_tree_ended",
                            io_end="parent_handles_closed",
                            cleanup_errors=self.cleanup_errors,
                        ),
                        server=self.server_error,
                        server_diagnostic=diagnostic(self.server_exception),
                    ),
                )
                raise primary
            self._update(op, "completed", "query_and_owned_tree_ended", dict(**result, physical_end="owned_tree_ended"))
            return result

    def close(self) -> None:
        from .shutdown86 import lock

        with lock(self.lock):
            if self.thread and not self._stop():
                raise ModelError("xerj_stop_unknown")
