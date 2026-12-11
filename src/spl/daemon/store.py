"""Persistent SQLite registry facade used by the local SPL daemon."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from spl.core.manifest import KeepPolicy
from spl.personal.deployment15 import core_operation15, core_guarded15
from spl.daemon.repositories import (
    EnvRepository,
    LibraryAdapterRepository,
    LibraryRepository,
    ObjectRepository,
    RunRepository,
    ServerConnectionRepository,
    SyncEventRepository,
)
from spl.daemon.storage_base import (
    DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    DEFAULT_OBJECT_LIBRARY,
    DEFAULT_OBJECT_OWNER_ID,
    FUNCTION_REF_SEPARATOR,
    NAME_PATTERN,
    REDACTED_SECRET_VALUE,
    StorageBase,
    iso_after_now,
    json_dumps,
    json_loads,
    normalize_heartbeat_interval,
    read_json,
    split_object_function_ref,
    utc_now,
    validate_name,
    write_json,
)

# Public compatibility surface.  Daemon modules and tests import these helpers
# from ``spl.daemon.store``.  Keeping every re-export in ``__all__`` marks them
# as used, so "unused import" autofixes (ruff F401) can never strip them again.
__all__ = [
    "DEFAULT_HEARTBEAT_INTERVAL_SECONDS",
    "DEFAULT_OBJECT_LIBRARY",
    "DEFAULT_OBJECT_OWNER_ID",
    "FUNCTION_REF_SEPARATOR",
    "NAME_PATTERN",
    "REDACTED_SECRET_VALUE",
    "RegistryStore",
    "StorageBase",
    "iso_after_now",
    "json_dumps",
    "json_loads",
    "normalize_heartbeat_interval",
    "read_json",
    "split_object_function_ref",
    "utc_now",
    "validate_name",
    "write_json",
]


class RegistryStore:
    """Compatibility facade over focused daemon registry repositories."""

    def __init__(self, home: Path | None = None):
        from spl.daemon.storage_base import default_home

        with core_operation15(home or default_home()):
            try:
                self._initialize(home)
            except BaseException:
                if "_storage" in self.__dict__:
                    self._storage.close()
                raise

    def _initialize(self, home: Path | None = None):
        self._storage = StorageBase(home)
        self.envs = EnvRepository(self._storage)
        self.server_connections = ServerConnectionRepository(self._storage)
        self.sync_events = SyncEventRepository(self._storage)
        self.libraries = LibraryRepository(self._storage)
        self.library_adapters = LibraryAdapterRepository(self._storage)
        self.objects = ObjectRepository(self._storage)
        self.runs = RunRepository(self._storage)
        self._storage.register_repositories(
            self.envs,
            self.server_connections,
            self.sync_events,
            self.libraries,
            self.library_adapters,
            self.objects,
            self.runs,
        )
        self.bootstrap()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._storage, name)

    @core_guarded15(lambda store: store.home)
    def bootstrap(self) -> None:
        """Create the database schema and local run directories."""

        self._storage.bootstrap(
            migrate_legacy_registry=self.objects._migrate_legacy_registry,
            migrate_server_connection_secrets_locked=(
                self.server_connections._migrate_server_connection_secrets_locked
            ),
            backfill_object_kinds_locked=self.objects._backfill_object_kinds_locked,
            backfill_object_decomposition_locked=(self.objects._backfill_object_decomposition_locked),
        )
        self.server_connections.backfill_local_machine_identity()
        self.server_connections.recover_lease_rejected_identity_rows()
        # Data-only additive inbox migration; importing/opening the registry
        # never enables Personal execution or starts a worker.
        from spl.daemon.personal_dispatch_schema import migrate

        migrate(self._storage)

    def close(self) -> None:
        """Close the SQLite connection held by this store."""

        self._storage.close()

    def __enter__(self) -> "RegistryStore":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def register_env(self, name: str, python: str | None = None) -> dict[str, Any]:
        return self.envs.register_env(name, python)

    def list_envs(self) -> dict[str, Any]:
        return self.envs.list_envs()

    def get_env(self, name: str) -> dict[str, Any]:
        return self.envs.get_env(name)

    def get_environment_build(self, spec_hash: str) -> dict[str, Any] | None:
        return self.envs.get_environment_build(spec_hash)

    def list_environment_builds(self) -> list[dict[str, Any]]:
        return self.envs.list_environment_builds()

    def upsert_environment_build(
        self,
        *,
        spec_hash: str,
        base_python: str,
        python_version: str,
        distributions: list[dict[str, Any]],
        runtime_packages: list[dict[str, Any]],
        spec: dict[str, Any],
        venv_path: Path,
        python_path: Path,
        install_log_path: Path,
        status: str,
        builder: str | None = None,
        runtime_type: str = "venv",
        image_tag: str | None = None,
        base_image: str | None = None,
    ) -> dict[str, Any]:
        return self.envs.upsert_environment_build(
            spec_hash=spec_hash,
            base_python=base_python,
            python_version=python_version,
            distributions=distributions,
            runtime_packages=runtime_packages,
            spec=spec,
            venv_path=venv_path,
            python_path=python_path,
            install_log_path=install_log_path,
            status=status,
            builder=builder,
            runtime_type=runtime_type,
            image_tag=image_tag,
            base_image=base_image,
        )

    def update_environment_build(
        self,
        spec_hash: str,
        *,
        status: str,
        started_at: str | None = None,
        finished_at: str | None = None,
        error: str | None = None,
        expected_creating_updated_at: str | None = None,
    ) -> dict[str, Any]:
        return self.envs.update_environment_build(
            spec_hash,
            status=status,
            started_at=started_at,
            finished_at=finished_at,
            error=error,
            expected_creating_updated_at=expected_creating_updated_at,
        )

    def environment_spec_hash_for(
        self,
        base_python: str,
        distributions: list[dict[str, Any]],
        *,
        python_version: str | None = None,
        runtime_packages: list[dict[str, Any]] | None = None,
        builder: str | None = None,
    ) -> str:
        return self.envs.environment_spec_hash_for(
            base_python,
            distributions,
            python_version=python_version,
            runtime_packages=runtime_packages,
            builder=builder,
        )

    def environment_runtime_packages_for(
        self,
        distributions: list[dict[str, Any]],
    ) -> list[dict[str, str | None]]:
        return self.envs.environment_runtime_packages_for(distributions)

    def save_server_connection(
        self,
        *,
        server_url: str,
        token: str,
        user_token: str,
        connection: dict[str, Any],
        heartbeat_interval_seconds: float | None = None,
    ) -> dict[str, Any]:
        return self.server_connections.save_server_connection(
            server_url=server_url,
            token=token,
            user_token=user_token,
            connection=connection,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        )

    def save_pending_server_connection(
        self,
        *,
        server_url: str,
        token: str,
        user_token: str,
        machine_id: str,
        display_name: str | None = None,
        capabilities: dict[str, Any] | None = None,
        heartbeat_interval_seconds: float | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        return self.server_connections.save_pending_server_connection(
            server_url=server_url,
            token=token,
            user_token=user_token,
            machine_id=machine_id,
            display_name=display_name,
            capabilities=capabilities,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            error=error,
        )

    def complete_server_connection(
        self,
        connection_id: str,
        *,
        remote_connection: dict[str, Any],
        heartbeat_interval_seconds: float | None = None,
    ) -> dict[str, Any]:
        return self.server_connections.complete_server_connection(
            connection_id,
            remote_connection=remote_connection,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        )

    def get_server_connection(self, connection_id: str) -> dict[str, Any]:
        return self.server_connections.get_server_connection(connection_id)

    def get_server_connection_credentials(self, connection_id: str) -> dict[str, Any]:
        return self.server_connections.get_server_connection_credentials(connection_id)

    def find_pending_server_connection(
        self,
        *,
        server_url: str,
        machine_id: str,
    ) -> dict[str, Any] | None:
        return self.server_connections.find_pending_server_connection(
            server_url=server_url,
            machine_id=machine_id,
        )

    def current_server_connection(self) -> dict[str, Any] | None:
        return self.server_connections.current_server_connection()

    def current_server_connection_credentials(self) -> dict[str, Any] | None:
        return self.server_connections.current_server_connection_credentials()

    def list_server_connections(self) -> list[dict[str, Any]]:
        connections = self.server_connections.list_server_connections()
        current = self.server_connections.current_server_connection()
        current_id = current.get("id") if current else None
        current_owner_id = current.get("owner_id") if current else None
        sync_summary = self.sync_events.pending_sync_event_identity_summary(
            str(current_owner_id) if current_owner_id else None
        )
        by_owner = sync_summary["by_owner"]
        for connection in connections:
            owner_id = connection.get("owner_id")
            connection["pending_sync_events"] = by_owner.get(str(owner_id), 0) if owner_id else 0
            connection["pre_enrollment_sync_events"] = sync_summary["pre_enrollment"]
            connection["held_sync_events"] = (
                sync_summary["held_for_other_identities"] if connection.get("id") == current_id else 0
            )
        return connections

    def server_connection_summary(self, *, older_than_days: int | None = 30) -> dict[str, Any]:
        summary = self.server_connections.server_connection_summary(older_than_days=older_than_days)
        current = self.server_connections.current_server_connection()
        current_owner_id = current.get("owner_id") if current else None
        sync_summary = self.sync_events.pending_sync_event_identity_summary(
            str(current_owner_id) if current_owner_id else None
        )
        summary["held_sync_events"] = sync_summary["held_for_other_identities"]
        summary["held_sync_event_owner_ids"] = sync_summary["held_owner_ids"]
        summary["pre_enrollment_sync_events"] = sync_summary["pre_enrollment"]
        return summary

    def prune_server_connections(
        self,
        *,
        older_than_days: int | None = 30,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        return self.server_connections.prune_server_connections(
            older_than_days=older_than_days,
            dry_run=dry_run,
        )

    def record_server_connection_heartbeat(
        self,
        connection_id: str,
        *,
        remote_connection: dict[str, Any],
    ) -> dict[str, Any]:
        return self.server_connections.record_server_connection_heartbeat(
            connection_id,
            remote_connection=remote_connection,
        )

    def record_server_connection_library_snapshot(
        self,
        connection_id: str,
        *,
        snapshot_hash: str,
    ) -> dict[str, Any]:
        return self.server_connections.record_server_connection_library_snapshot(
            connection_id,
            snapshot_hash=snapshot_hash,
        )

    def record_server_connection_error(
        self,
        connection_id: str,
        *,
        status: str,
        error: str,
    ) -> dict[str, Any]:
        return self.server_connections.record_server_connection_error(
            connection_id,
            status=status,
            error=error,
        )

    def mark_server_connection_disconnected(
        self,
        connection_id: str,
        *,
        remote_connection: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.server_connections.mark_server_connection_disconnected(
            connection_id,
            remote_connection=remote_connection,
        )

    def enqueue_sync_event(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.sync_events.enqueue_sync_event(kind, payload)

    def get_sync_event(self, event_id: str) -> dict[str, Any]:
        return self.sync_events.get_sync_event(event_id)

    def list_pending_sync_events(
        self,
        limit: int | None = 100,
        *,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return self.sync_events.list_pending_sync_events(limit, offset=offset)

    def pending_sync_event_identity_summary(
        self,
        current_owner_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sync_events.pending_sync_event_identity_summary(current_owner_id)

    def mark_sync_event_sent(self, event_id: str) -> dict[str, Any]:
        return self.sync_events.mark_sync_event_sent(event_id)

    def mark_sync_event_failed(
        self,
        event_id: str,
        error: str,
        *,
        retryable: bool = True,
    ) -> dict[str, Any]:
        return self.sync_events.mark_sync_event_failed(event_id, error, retryable=retryable)

    def sync_event_status_summary(self) -> dict[str, Any]:
        return self.sync_events.sync_event_status_summary()

    def prune_sync_events(
        self,
        *,
        status: str,
        older_than_days: int,
        include_protected: bool = False,
        limit: int = 1_000,
    ) -> dict[str, Any]:
        return self.sync_events.prune_sync_events(
            status=status,
            older_than_days=older_than_days,
            include_protected=include_protected,
            limit=limit,
        )

    def remote_signature_key_for(self, ref: dict[str, Any]) -> str:
        return self.libraries.remote_signature_key_for(ref)

    def get_remote_signature(self, ref: dict[str, Any]) -> dict[str, Any] | None:
        return self.libraries.get_remote_signature(ref)

    def list_remote_signatures(self) -> list[dict[str, Any]]:
        return self.libraries.list_remote_signatures()

    def save_remote_signature(
        self,
        ref: dict[str, Any],
        signature: dict[str, Any],
        *,
        status: str = "resolved",
        error: str | None = None,
    ) -> dict[str, Any]:
        return self.libraries.save_remote_signature(
            ref,
            signature,
            status=status,
            error=error,
        )

    def save_remote_signature_in_current_transaction(
        self,
        ref: dict[str, Any],
        signature: dict[str, Any],
        *,
        status: str = "resolved",
        error: str | None = None,
    ) -> None:
        self.libraries.save_remote_signature_in_current_transaction(
            ref,
            signature,
            status=status,
            error=error,
        )

    def mark_remote_signature_unavailable(
        self,
        ref: dict[str, Any],
        error: str,
    ) -> dict[str, Any]:
        return self.libraries.mark_remote_signature_unavailable(ref, error)

    def publish_library_adapter(
        self,
        prepared: Mapping[str, Any],
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.library_adapters.publish_library_adapter(prepared, **kwargs)

    def list_library_adapters(self, **kwargs: Any) -> dict[str, Any]:
        return self.library_adapters.list_library_adapters(**kwargs)

    def get_library_adapter(self, name_or_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.library_adapters.get_library_adapter(name_or_id, **kwargs)

    def list_library_adapter_versions(
        self,
        name_or_id: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.library_adapters.list_library_adapter_versions(name_or_id, **kwargs)

    def get_library_adapter_version(
        self,
        version_ref: str | int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.library_adapters.get_library_adapter_version(version_ref, **kwargs)

    def resolve_library_adapter_ref(
        self,
        ref: Mapping[str, Any],
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.library_adapters.resolve_library_adapter_ref(ref, **kwargs)

    def library_adapter_remote_link(
        self,
        ref: Mapping[str, Any],
    ) -> dict[str, str]:
        return self.library_adapters.library_adapter_remote_link(ref)

    def register_object(
        self,
        name: str,
        entrypoint: str,
        env: str,
        *,
        yaml_text: str | None = None,
        yaml_path: str | None = None,
        workdir: str | None = None,
        runtime_config: dict[str, Any] | None = None,
        description: str | None = None,
        preserve_description: bool = False,
        version_label: str | None = None,
        object_id: str | None = None,
        owner_id: str | None = None,
        library: str | None = None,
        origin: str = "local",
        remote_owner_id: str | None = None,
        remote_object_id: str | None = None,
        remote_version_id: str | None = None,
        source_object_name: str | None = None,
        remote_name: str | None = None,
        remote_signature_resolver: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        remote_signature_cache_writer: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        return self.objects.register_object(
            name,
            entrypoint,
            env,
            yaml_text=yaml_text,
            yaml_path=yaml_path,
            workdir=workdir,
            runtime_config=runtime_config,
            description=description,
            preserve_description=preserve_description,
            version_label=version_label,
            object_id=object_id,
            owner_id=owner_id,
            library=library,
            origin=origin,
            remote_owner_id=remote_owner_id,
            remote_object_id=remote_object_id,
            remote_version_id=remote_version_id,
            source_object_name=source_object_name,
            remote_name=remote_name,
            remote_signature_resolver=remote_signature_resolver,
            remote_signature_cache_writer=remote_signature_cache_writer,
        )

    def list_objects(self) -> dict[str, Any]:
        return self.objects.list_objects()

    def list_object_identities(
        self,
        *,
        owner_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.objects.list_object_identities(owner_id=owner_id)

    def rekey_local_placeholder_objects(self, owner_id: str) -> dict[str, Any]:
        return self.objects.rekey_local_placeholder_objects(owner_id)

    def link_object_remote_identity(
        self,
        *,
        owner_id: str,
        library: str,
        name: str,
        remote_owner_id: str | None = None,
        remote_object_id: str | None = None,
        source_object_name: str | None = None,
    ) -> dict[str, Any] | None:
        return self.objects.link_object_remote_identity(
            owner_id=owner_id,
            library=library,
            name=name,
            remote_owner_id=remote_owner_id,
            remote_object_id=remote_object_id,
            source_object_name=source_object_name,
        )

    def enqueue_object_version_sync_once(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.objects.enqueue_object_version_sync_once(payload)

    def record_object_conflict_once(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return self.objects.record_object_conflict_once(payload)

    def search_objects(self, query: str) -> list[dict[str, Any]]:
        return self.objects.search_objects(query)

    def get_object_decomposition(self, object_version_id: str) -> dict[str, Any]:
        return self.objects.get_object_decomposition(object_version_id)

    def object_version_exists(self, version_id: str) -> bool:
        return self.objects.object_version_exists(version_id)

    def opaque_source(self, version_id: str, *, max_bytes: int = 32768) -> dict[str, Any]:
        return self.objects.opaque_source(version_id, max_bytes=max_bytes)

    def data_references(self, version_id: str | None = None) -> list[dict[str, Any]]:
        return self.objects.data_references(version_id)

    def prepared_validation_facts(
        self,
        *,
        base: Mapping[str, Any] | None,
        environment_ref: str | None,
    ) -> dict[str, Any]:
        return self.objects.prepared_validation_facts(
            base=base,
            environment_ref=environment_ref,
        )

    def get_object(
        self,
        name_or_id: str,
        *,
        version: int | None = None,
        include_yaml: bool = False,
        owner_id: str | None = None,
        library: str | None = None,
    ) -> dict[str, Any]:
        return self.objects.get_object(
            name_or_id,
            version=version,
            include_yaml=include_yaml,
            owner_id=owner_id,
            library=library,
        )

    def get_object_version(
        self,
        version_id: str,
        *,
        include_yaml: bool = True,
    ) -> dict[str, Any]:
        return self.objects.get_object_version(version_id, include_yaml=include_yaml)

    def get_object_by_remote_version(
        self,
        remote_version_id: str,
        *,
        include_yaml: bool = False,
    ) -> dict[str, Any] | None:
        return self.objects.get_object_by_remote_version(remote_version_id, include_yaml=include_yaml)

    def list_object_versions_by_remote_object(
        self,
        remote_object_id: str,
    ) -> list[dict[str, Any]]:
        return self.objects.list_object_versions_by_remote_object(remote_object_id)

    def list_object_versions(
        self,
        name_or_id: str,
        *,
        owner_id: str | None = None,
        library: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.objects.list_object_versions(
            name_or_id,
            owner_id=owner_id,
            library=library,
        )

    def forget_object(
        self,
        name_or_id: str,
        *,
        owner_id: str | None = None,
        library: str | None = None,
    ) -> dict[str, Any]:
        return self.objects.forget_object(
            name_or_id,
            owner_id=owner_id,
            library=library,
        )

    def forget_object_version(
        self,
        name_or_id: str,
        version_ref: str | int,
        *,
        owner_id: str | None = None,
        library: str | None = None,
    ) -> dict[str, Any]:
        return self.objects.forget_object_version(
            name_or_id,
            version_ref,
            owner_id=owner_id,
            library=library,
        )

    def prune_stale_mirrors(
        self,
        *,
        owner_id: str | None = None,
        library: str | None = None,
    ) -> dict[str, Any]:
        return self.objects.prune_stale_mirrors(
            owner_id=owner_id,
            library=library,
        )

    def create_run(
        self,
        object_name: str,
        *,
        args: list[Any] | None = None,
        kwargs: dict[str, Any] | None = None,
        output: str | None = None,
        timeout_seconds: float | None = None,
        version: int | None = None,
        object_version_id: str | None = None,
        function: str | None = None,
        owner_id: str | None = None,
        library: str | None = None,
        runtimes: str | dict[str, str] | None = None,
        keep: KeepPolicy = True,
        parent_run_id: str | None = None,
        resume: dict[str, Any] | None = None,
        runtime_port_adapters: dict[str, Any] | None = None,
        runtime_library_adapter_refs: dict[str, Any] | None = None,
        runtime_adapter_semantic_advisories: dict[str, Any] | None = None,
        runtime_library_adapter_sources: list[dict[str, Any]] | None = None,
        _runtime_library_adapter_execution_target: Literal["local", "remote"] = "local",
        adapter_policy: dict[str, Any] | None = None,
        custom_remote_allowed: bool = False,
        report_local_run: bool = True,
        _precommit_check: Callable[[dict[str, Any]], None] | None = None,
        _postcommit_confirm: Callable[[], None] | None = None,
        _browser_adapter_admission: dict[str, Any] | None = None,
        _runtime_adapter_semantic_claim: bool = False,
    ) -> dict[str, Any]:
        return self.runs.create_run(
            object_name,
            args=args,
            kwargs=kwargs,
            output=output,
            timeout_seconds=timeout_seconds,
            version=version,
            object_version_id=object_version_id,
            function=function,
            owner_id=owner_id,
            library=library,
            runtimes=runtimes,
            keep=keep,
            parent_run_id=parent_run_id,
            resume=resume,
            runtime_port_adapters=runtime_port_adapters,
            runtime_library_adapter_refs=runtime_library_adapter_refs,
            runtime_adapter_semantic_advisories=runtime_adapter_semantic_advisories,
            runtime_library_adapter_sources=runtime_library_adapter_sources,
            _runtime_library_adapter_execution_target=(_runtime_library_adapter_execution_target),
            adapter_policy=adapter_policy,
            custom_remote_allowed=custom_remote_allowed,
            report_local_run=report_local_run,
            _precommit_check=_precommit_check,
            _postcommit_confirm=_postcommit_confirm,
            _browser_adapter_admission=_browser_adapter_admission,
            _runtime_adapter_semantic_claim=_runtime_adapter_semantic_claim,
        )

    def update_run(self, run_id: str, **changes: Any) -> dict[str, Any]:
        return self.runs.update_run(run_id, **changes)

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self.runs.get_run(run_id)

    def list_runs(self) -> list[dict[str, Any]]:
        return self.runs.list_runs()

    def show_run(self, run_id: str, *, include_inline_values: bool = False) -> dict[str, Any]:
        return self.runs.show_run(run_id, include_inline_values=include_inline_values)

    def enforce_run_retention(self, run_id: str) -> dict[str, Any]:
        """Enforce one terminal run policy after all outbound events are sent."""

        with self._storage._lock:
            sync_state = self.sync_events.run_sync_state(run_id)
            if not sync_state["unsent"]:
                self.sync_events.scrub_sent_run_events(run_id)
            return self.runs.enforce_run_retention(
                run_id,
                blocked_by_sync=bool(sync_state["unsent"]),
            )

    def renew_run_delivery(self, run_id: str, *, lease_seconds: float) -> dict[str, Any]:
        """Renew the compatibility delivery lease for one terminal local run."""

        return self.runs.renew_run_delivery(run_id, lease_seconds=lease_seconds)

    def acknowledge_run_delivery(self, run_id: str) -> dict[str, Any]:
        """Acknowledge client delivery, then enforce retention atomically."""

        with self._storage._lock:
            state = self.runs.acknowledge_run_delivery(run_id)
            outcome = self.enforce_run_retention(run_id)
        return {
            "id": state["id"],
            "acknowledged": bool(state["retention_delivery_acked"]),
            "retention": outcome,
        }

    def run_tag_stats(self) -> dict[str, Any]:
        return self.runs.tag_stats()

    def delete_run(self, run_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        result = self.prune_runs(run_id=run_id, dry_run=dry_run)
        if result["count"] == 0:
            if result["skipped_active"]:
                raise RuntimeError("run is active and cannot be pruned: {}".format(run_id))
            if result["skipped_pending_sync"]:
                if dry_run:
                    return result
                raise RuntimeError("run has pending sync and cannot be pruned: {}".format(run_id))
            raise KeyError("run is not found: {}".format(run_id))
        return result

    def prune_runs(
        self,
        *,
        run_id: str | None = None,
        statuses: list[str] | tuple[str, ...] | set[str] | None = None,
        older_than_seconds: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        with self._storage._lock:
            protected_run_ids = {
                str(state["id"])
                for state in self.runs.list_runs()
                if self.sync_events.run_sync_state(str(state["id"]))["unsent"]
            }
            return self.runs.prune_runs(
                run_id=run_id,
                statuses=statuses,
                older_than_seconds=older_than_seconds,
                dry_run=dry_run,
                protected_run_ids=protected_run_ids,
            )
