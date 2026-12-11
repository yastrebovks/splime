"""Additive analytics tables; no authority over dispatch or resource accounting."""

STATEMENTS = [
    "CREATE TABLE IF NOT EXISTS python_tasks(id TEXT PRIMARY KEY, body TEXT NOT NULL)",
    "CREATE TABLE telemetry_state(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE telemetry_outbox(event_id TEXT PRIMARY KEY,sequence INTEGER UNIQUE NOT NULL,created REAL NOT NULL,bytes INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE telemetry_counts(event_type TEXT NOT NULL,status TEXT NOT NULL,count INTEGER NOT NULL,PRIMARY KEY(event_type,status))",
    "CREATE TABLE telemetry_subjects(local_key TEXT PRIMARY KEY,pseudonym TEXT NOT NULL)",
    "CREATE TABLE telemetry_markers(marker TEXT PRIMARY KEY,created REAL NOT NULL)",
    "CREATE TABLE telemetry_capture(id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,local_key TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE telemetry_gaps(reason TEXT PRIMARY KEY,count INTEGER NOT NULL,first_at REAL NOT NULL,last_at REAL NOT NULL)",
]


def trigger(name, table, verb, key, event, properties, when="1"):
    return f"""CREATE TRIGGER telemetry_{name} AFTER {verb} ON {table} WHEN ({when})
    AND EXISTS(SELECT 1 FROM telemetry_state WHERE id=1) BEGIN
    INSERT INTO telemetry_gaps SELECT 'capture_overflow',1,unixepoch(),unixepoch()
      WHERE (SELECT count(*) FROM telemetry_capture)>=1024
      ON CONFLICT(reason) DO UPDATE SET count=count+1,last_at=unixepoch()
      ;
    INSERT INTO telemetry_capture(kind,local_key,body) SELECT '{event}',{key},{properties}
      WHERE (SELECT count(*) FROM telemetry_capture)<1024;
    END"""


STATEMENTS += [
    trigger(
        "task_insert",
        "tasks",
        "INSERT",
        "NEW.id",
        "request_transition",
        "json_object('kind','task','role','root','status',NEW.state)",
    ),
    trigger(
        "task_state",
        "tasks",
        "UPDATE OF state",
        "NEW.id",
        "request_transition",
        "json_object('kind','task','role','root','status',NEW.state)",
        "NEW.state!=OLD.state",
    ),
    trigger(
        "agent_insert",
        "agent_runs",
        "INSERT",
        "NEW.id",
        "request_transition",
        "json_object('_source',CASE WHEN json_extract(NEW.body,'$.caller.traffic_class') IN('demo','internal','qualification') THEN json_extract(NEW.body,'$.caller.traffic_class') WHEN json_extract(NEW.body,'$.caller.kind')='studio_preset' THEN 'studio' WHEN json_extract(NEW.body,'$.caller.kind') IN('sdk','mcp','chat','schedule') THEN json_extract(NEW.body,'$.caller.kind') ELSE 'personal' END,'kind','agent','role',CASE WHEN json_extract(NEW.body,'$.parent_run_id') IS NULL AND json_extract(NEW.body,'$.caller.kind') IS NOT 'studio_preset' THEN 'root' ELSE 'child' END,'root_id',coalesce(json_extract(NEW.body,'$.caller.run_id'),json_extract(NEW.body,'$.root_run_id')),'parent_id',json_extract(NEW.body,'$.parent_run_id'),'status',json_extract(NEW.body,'$.state'),'end_confirmed',json_extract(NEW.body,'$.end_confirmed'))",
    ),
    trigger(
        "agent_state",
        "agent_runs",
        "UPDATE OF body",
        "NEW.id",
        "request_transition",
        "json_object('_source',CASE WHEN json_extract(NEW.body,'$.caller.traffic_class') IN('demo','internal','qualification') THEN json_extract(NEW.body,'$.caller.traffic_class') WHEN json_extract(NEW.body,'$.caller.kind')='studio_preset' THEN 'studio' WHEN json_extract(NEW.body,'$.caller.kind') IN('sdk','mcp','chat','schedule') THEN json_extract(NEW.body,'$.caller.kind') ELSE 'personal' END,'kind','agent','role',CASE WHEN json_extract(NEW.body,'$.parent_run_id') IS NULL AND json_extract(NEW.body,'$.caller.kind') IS NOT 'studio_preset' THEN 'root' ELSE 'child' END,'root_id',coalesce(json_extract(NEW.body,'$.caller.run_id'),json_extract(NEW.body,'$.root_run_id')),'parent_id',json_extract(NEW.body,'$.parent_run_id'),'status',json_extract(NEW.body,'$.state'),'end_confirmed',json_extract(NEW.body,'$.end_confirmed'))",
        "json_extract(NEW.body,'$.state') IS NOT json_extract(OLD.body,'$.state') OR json_extract(NEW.body,'$.end_confirmed') IS NOT json_extract(OLD.body,'$.end_confirmed')",
    ),
    trigger(
        "attempt",
        "attempts",
        "INSERT",
        "NEW.id",
        "attempt_transition",
        "json_object('role','attempt','status','planned')",
    ),
    trigger(
        "agent_version",
        "agent_versions",
        "INSERT",
        "NEW.id",
        "entity_revision_created",
        "json_object('kind','agent','origin','user')",
    ),
    trigger(
        "agent_family",
        "agent_versions",
        "INSERT",
        "NEW.agent_id",
        "entity_created",
        "json_object('kind','agent','origin','user')",
        "(SELECT count(*) FROM agent_versions WHERE agent_id=NEW.agent_id)=1",
    ),
    trigger(
        "function_version",
        "function_versions",
        "INSERT",
        "NEW.id",
        "entity_revision_created",
        "json_object('kind','function','origin','unknown')",
    ),
    trigger(
        "function_family",
        "function_versions",
        "INSERT",
        "NEW.function_id",
        "entity_created",
        "json_object('kind','function','origin','unknown')",
        "(SELECT count(*) FROM function_versions WHERE function_id=NEW.function_id)=1",
    ),
    trigger(
        "python_insert",
        "python_tasks",
        "INSERT",
        "NEW.id",
        "function_call",
        "json_object('role','child','status',json_extract(NEW.body,'$.state'),'root_id',json_extract(NEW.body,'$.root_run_id'),'parent_id',json_extract(NEW.body,'$.agent_run_id'),'end_confirmed',json_extract(NEW.body,'$.exit_confirmed'))",
    ),
    trigger(
        "python_state",
        "python_tasks",
        "UPDATE OF body",
        "NEW.id",
        "function_call",
        "json_object('role','child','status',json_extract(NEW.body,'$.state'),'root_id',json_extract(NEW.body,'$.root_run_id'),'parent_id',json_extract(NEW.body,'$.agent_run_id'),'end_confirmed',json_extract(NEW.body,'$.exit_confirmed'))",
        "json_extract(NEW.body,'$.state') IS NOT json_extract(OLD.body,'$.state') OR json_extract(NEW.body,'$.exit_confirmed') IS NOT json_extract(OLD.body,'$.exit_confirmed')",
    ),
    trigger(
        "occurrence",
        "occurrences",
        "INSERT",
        "NEW.schedule_id||':'||NEW.nominal",
        "schedule_occurrence",
        "json_object('status',CASE WHEN NEW.state IN('suppressed','skipped') THEN 'skipped' ELSE 'planned' END)",
    ),
]

# A conversation is a container; each persisted assistant turn is one request.
# Agent-backed turns already have their pinned Agent root and are excluded here.
for _verb in ("INSERT", "UPDATE OF body"):
    _last = "$.messages[#-1]"
    _when = "json_extract(NEW.body,'$.agent_id') IS NULL AND json_extract(NEW.body,'" + _last + ".role')='assistant'"
    if _verb != "INSERT":
        _when += (
            " AND (json_extract(NEW.body,'"
            + _last
            + ".id') IS NOT json_extract(OLD.body,'"
            + _last
            + ".id') OR json_extract(NEW.body,'"
            + _last
            + ".state') IS NOT json_extract(OLD.body,'"
            + _last
            + ".state') OR json_extract(NEW.body,'"
            + _last
            + ".end_confirmed') IS NOT json_extract(OLD.body,'"
            + _last
            + ".end_confirmed'))"
        )
    STATEMENTS.append(
        trigger(
            "chat_turn_" + _verb.split()[0].lower(),
            "chats",
            _verb,
            "NEW.id||':'||json_extract(NEW.body,'" + _last + ".id')",
            "request_transition",
            "json_object('_source','chat','kind','task','role','root','status',json_extract(NEW.body,'"
            + _last
            + ".state'),'end_confirmed',json_extract(NEW.body,'"
            + _last
            + ".end_confirmed'))",
            _when,
        )
    )

for _verb in ("INSERT", "UPDATE OF body"):
    _changed = (
        "1"
        if _verb == "INSERT"
        else "json_extract(NEW.body,'$.state') IS NOT json_extract(OLD.body,'$.state') OR json_extract(NEW.body,'$.end_confirmed') IS NOT json_extract(OLD.body,'$.end_confirmed')"
    )
    STATEMENTS.append(
        trigger(
            "studio_run_" + _verb.split()[0].lower(),
            "experience",
            _verb,
            "NEW.id",
            "request_transition",
            "json_object('_source',CASE WHEN json_extract(NEW.body,'$.source')='Hub curator fixture' THEN 'demo' ELSE 'studio' END,'kind','workflow','role','root','status',json_extract(NEW.body,'$.state'),'end_confirmed',json_extract(NEW.body,'$.end_confirmed'))",
            "NEW.id LIKE 'studio-run/%' AND (" + _changed + ")",
        )
    )
_kind = "CASE WHEN json_extract(NEW.body,'$.kind')='workflow' THEN 'workflow' ELSE 'preset' END"
_props = (
    "json_object('kind',"
    + _kind
    + ",'origin',CASE WHEN (SELECT json_extract(body,'$.builtin') FROM experience WHERE id='studio-preset/'||substr(NEW.id,16,36)) IS NOT NULL THEN 'builtin' ELSE 'user' END)"
)
STATEMENTS.append(
    trigger(
        "preset_revision",
        "experience",
        "INSERT",
        "NEW.id",
        "entity_revision_created",
        _props,
        "NEW.id LIKE 'studio-version/%'",
    )
)
STATEMENTS.append(
    trigger(
        "preset_family",
        "experience",
        "INSERT",
        "substr(NEW.id,16,36)",
        "entity_created",
        _props,
        "NEW.id LIKE 'studio-version/%/1'",
    )
)

# Task wrappers are requests; only directly dispatched engines are generations.
# OCR/vision/rerank delegate to LocalAI and must not add a second inference count.
_task_role = (
    "CASE WHEN json_extract(NEW.body,'$.input_scope[0]') IN('agent','preset','chat') THEN 'child' ELSE 'root' END"
)
_task_root = "CASE WHEN json_extract(NEW.body,'$.input_scope[0]') IN('agent','preset','chat') THEN json_extract(NEW.body,'$.input_scope[1]') ELSE NEW.id END"
_task_props = (
    "json_object('kind','model','role',"
    + _task_role
    + ",'root_id',"
    + _task_root
    + ",'status',json_extract(NEW.body,'$.state'),'end_confirmed',json_extract(NEW.body,'$.end_confirmed'))"
)
_state_changed = "json_extract(NEW.body,'$.state') IS NOT json_extract(OLD.body,'$.state') OR json_extract(NEW.body,'$.end_confirmed') IS NOT json_extract(OLD.body,'$.end_confirmed')"
STATEMENTS.append(
    trigger("task_model_insert", "task_model_runs", "INSERT", "NEW.id", "request_transition", _task_props)
)
STATEMENTS.append(
    trigger(
        "task_model_state",
        "task_model_runs",
        "UPDATE OF body",
        "NEW.id",
        "request_transition",
        _task_props,
        _state_changed,
    )
)
_task_usage = "json_object('authority',CASE WHEN json_extract(NEW.body,'$.end_confirmed')=1 THEN 'runtime' ELSE 'unknown' END,'reason',CASE WHEN json_extract(NEW.body,'$.end_confirmed')=1 THEN NULL ELSE 'not_reported' END,'audio_seconds',CASE WHEN json_extract(NEW.body,'$.end_confirmed')=1 THEN json_extract(NEW.body,'$.usage.audio_seconds') ELSE NULL END,'images',CASE WHEN json_extract(NEW.body,'$.end_confirmed')=1 AND json_type(NEW.body,'$.result.images')='array' THEN json_array_length(NEW.body,'$.result.images') ELSE NULL END,'pages',CASE WHEN json_extract(NEW.body,'$.end_confirmed')=1 THEN json_extract(NEW.body,'$.usage.pages') ELSE NULL END)"
_modality = "CASE WHEN json_extract(NEW.body,'$.task') LIKE 'tts.%' OR json_extract(NEW.body,'$.task') LIKE 'asr.%' OR json_extract(NEW.body,'$.task') LIKE 'audio.%' OR json_extract(NEW.body,'$.task') LIKE 'speakers.%' THEN 'audio' ELSE 'image' END"
_generation_props = (
    "json_object('role','generation','root_id',"
    + _task_root
    + ",'parent_id',NEW.id,'modality',"
    + _modality
    + ",'status',json_extract(NEW.body,'$.state'),'end_confirmed',json_extract(NEW.body,'$.end_confirmed'),'usage',"
    + _task_usage
    + ",'requested_model',coalesce(json_extract(NEW.body,'$.telemetry_requested_model'),json_object('scope','unknown','reason','not_reported')),'actual_model',coalesce(json_extract(NEW.body,'$.telemetry_actual_model'),json_object('scope','unknown','reason','not_reported')),'_private_model_key',json_extract(NEW.body,'$.profile_id'),'timings',json_object('queue_ms',json_extract(NEW.body,'$.timings.queued_ms'),'load_ms',json_extract(NEW.body,'$.timings.prepare_ms'),'total_ms',json_extract(NEW.body,'$.timings.total_ms'),'authority','monotonic','reason',NULL))"
)
STATEMENTS.append(
    trigger(
        "task_direct_generation",
        "task_model_runs",
        "UPDATE OF body",
        "NEW.id",
        "generation_transition",
        _generation_props,
        "json_extract(NEW.body,'$.dispatched')=1 AND json_extract(NEW.body,'$.generation_id') IS NULL AND json_extract(NEW.body,'$.task') NOT IN('ocr.document','vision.describe','text.rerank') AND ("
        + _state_changed
        + " OR json_extract(NEW.body,'$.dispatched') IS NOT json_extract(OLD.body,'$.dispatched'))",
    )
)
# Standalone Functions have one root in addition to their Function-call fact.
for _verb in ("INSERT", "UPDATE OF body"):
    STATEMENTS.append(
        trigger(
            "function_root_" + _verb.split()[0].lower(),
            "python_tasks",
            _verb,
            "NEW.id",
            "request_transition",
            "json_object('kind','function','role','root','status',json_extract(NEW.body,'$.state'),'end_confirmed',json_extract(NEW.body,'$.exit_confirmed'))",
            "json_extract(NEW.body,'$.agent_run_id') IS NULL AND coalesce(json_extract(NEW.body,'$.source'),'') NOT LIKE 'Studio preset %'"
            + (
                " AND (json_extract(NEW.body,'$.state') IS NOT json_extract(OLD.body,'$.state') OR json_extract(NEW.body,'$.exit_confirmed') IS NOT json_extract(OLD.body,'$.exit_confirmed'))"
                if _verb != "INSERT"
                else ""
            ),
        )
    )
