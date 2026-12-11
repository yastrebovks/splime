"""Additive model-token schema upgrade is atomic and retains old private rows."""

import sqlite3
import pytest
from spl.personal import PersonalStore, PersonalError
from spl.personal.migrations import SCHEMA_VERSION
from .fixtures.database import legacy_database
from .test_mcp14_migration import (
    saved,
    TASK_TABLES,
    TELEMETRY_TABLES,
    TELEMETRY_INPUT_TABLES,
    TELEMETRY_AUXILIARY_TABLES,
)


@pytest.mark.parametrize("point", ["model_api_migration_statement", "model_api_migration_before_version"])
def test_upgrade25_rolls_back_each_model_api_boundary(tmp_path, ids, point):
    home = tmp_path / "model-api-migration"
    legacy_database(home, ids, 25)
    db = home / "personal.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO function_mcp_commands VALUES(?,?,?)",
            ("retained-operation", "retained-digest", "retained-entity"),
        )
    before = saved(db)
    hits = []

    def fault(name):
        if name == point:
            hits.append(name)
            raise OSError("controlled model API migration fault")

    with pytest.raises(PersonalError):
        PersonalStore(home, *ids, reserve_bytes=0, fault=fault)
    assert hits and saved(db) == before
    for _ in range(2):
        with PersonalStore(home, *ids, reserve_bytes=0):
            pass
        version, after = saved(db)
        assert version == SCHEMA_VERSION
        assert {k: after[k] for k in before[1]} == before[1]
        expected_tables = (
            {"model_api_connections", "model_api_commands", "chats", "chat_providers", "experience"}
            | TASK_TABLES
            | TELEMETRY_TABLES
            | TELEMETRY_INPUT_TABLES
            | TELEMETRY_AUXILIARY_TABLES
        )
        assert expected_tables <= set(after)
        new_tables = expected_tables - set(before[1])
        assert set(after) - set(before[1]) == new_tables
        assert all(not after[name] for name in new_tables)
