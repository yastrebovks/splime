"""17→18 additive migration rollback and immutable metadata history."""
import sqlite3
import pytest
from spl.personal import PersonalStore, PersonalError
from spl.personal.migrations import SCHEMA_VERSION
from .fixtures.database import legacy_database

LOCAL_076_TABLES={'function_info_versions','function_info_heads','inference_steps',
                  'skill_versions','skill_bindings','skill_commands','skill_intents'}
TASK_TABLES={'runtime_placements','media_objects','media_refs','media_uploads','task_model_runs','task_model_settings','model_blob_refs'}
TELEMETRY_TABLES={'telemetry_state','telemetry_outbox','telemetry_counts','telemetry_subjects','telemetry_markers','telemetry_capture','telemetry_gaps'}
# Capture triggers need their source table before LocalPython is constructed.
TELEMETRY_INPUT_TABLES={'python_tasks'}
# telemetry_capture uses AUTOINCREMENT; its SQLite-owned sequence starts empty.
TELEMETRY_AUXILIARY_TABLES={'sqlite_sequence'}

def saved(db):
    with sqlite3.connect(db) as c:
        tables=[x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return c.execute('PRAGMA user_version').fetchone()[0],{t:list(c.execute('SELECT * FROM '+t+' ORDER BY rowid')) for t in tables}


@pytest.mark.parametrize('point',['mcp14_migration_statement','mcp14_migration_before_version','none'])
def test_upgrade17_exact_retention_fault_repeat(tmp_path,ids,point):
    home=tmp_path/'migration14'
    legacy_database(home,ids,17)
    db=home/'personal.sqlite3'
    before=saved(db);seen=[]
    def fail(name):
        if name==point:seen.append(name);raise OSError('migration14 fixture')
    if point!='none':
        with pytest.raises(PersonalError):PersonalStore(home,*ids,reserve_bytes=0,fault=fail)
        assert seen and saved(db)==before
    for _ in range(2):
        with PersonalStore(home,*ids,reserve_bytes=0) as s:assert s.health()['schema_version']==SCHEMA_VERSION
        version,after=saved(db);assert version==SCHEMA_VERSION
        assert {k:after[k] for k in before[1]}==before[1]
        registry_tables={'agent_versions','agent_runs','agent_operations','function_versions','function_operations','function_tool_names','function_migrations','function_mcp_connections','function_mcp_commands','function_worker_tasks','model_api_connections','model_api_commands','chats','chat_providers','experience'}
        assert LOCAL_076_TABLES <= set(after)-set(before[1])
        with sqlite3.connect(db) as conn:
            assert [row[1] for row in conn.execute('PRAGMA table_info(skill_intents)')] == [
                'id','owner','agent','skill','generation','selection','signature','state','run']
            assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='reserve_skill_key'").fetchone()
        registry_tables|=LOCAL_076_TABLES|TASK_TABLES|TELEMETRY_TABLES|TELEMETRY_INPUT_TABLES|TELEMETRY_AUXILIARY_TABLES
        assert TELEMETRY_TABLES|TELEMETRY_INPUT_TABLES|TELEMETRY_AUXILIARY_TABLES <= set(after)
        assert all(k.startswith(('mcp14_','fleet')) or k in registry_tables for k in set(after)-set(before[1]))
        assert all(not v for k,v in after.items() if k.startswith('mcp14_') or k in registry_tables)
