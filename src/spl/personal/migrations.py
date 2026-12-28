"""Immutable empty0→v1 migration and explicit v1→v2; independent of daemon."""

SCHEMA_VERSION = 35

# Additive per-generation slots. Legacy serial projection and old operation
# payloads remain intact; one global generation counter prevents cross-model ABA.
UPGRADE_14_TO_15 = [
 "CREATE TABLE runtime11_slots(identity_digest TEXT PRIMARY KEY,operation_id TEXT UNIQUE NOT NULL REFERENCES runtime07_operations(id),generation INTEGER UNIQUE NOT NULL,trial_digest TEXT)",
 "INSERT INTO runtime11_slots SELECT 'legacy:'||operation_id,operation_id,generation,NULL FROM runtime07_slot WHERE operation_id IS NOT NULL",
]

# Individual statements: executescript would implicitly commit before migration.
STATEMENTS = [
    "CREATE TABLE identity(installation TEXT NOT NULL, project TEXT NOT NULL, owner TEXT NOT NULL)",
    """CREATE TABLE artifacts(
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, expected_hash TEXT NOT NULL, bytes INTEGER NOT NULL CHECK(bytes>=0),
        media_type TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('selected_input','task_output')),
        state TEXT NOT NULL CHECK(state IN ('preparing','ready','error','expired')), created_at TEXT NOT NULL)
    """,
    """CREATE TABLE artifact_roots(
        artifact_id TEXT NOT NULL REFERENCES artifacts(id), kind TEXT NOT NULL, root_id TEXT NOT NULL,
        PRIMARY KEY(artifact_id,kind,root_id))""",
    """CREATE TABLE drafts(id TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK(revision>=1))""",
    """CREATE TABLE draft_versions(id TEXT NOT NULL REFERENCES drafts(id), revision INTEGER NOT NULL,
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(id,revision))""",
    """CREATE TABLE contexts(digest TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))""",
    """CREATE TABLE tasks(
        id TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK(revision>=1), seq INTEGER NOT NULL CHECK(seq>=1),
        original_request TEXT NOT NULL, snapshot TEXT NOT NULL CHECK(json_valid(snapshot)),
        criteria TEXT NOT NULL CHECK(json_valid(criteria)), context_digest TEXT NOT NULL REFERENCES contexts(digest),
        state TEXT NOT NULL CHECK(state IN ('queued','waiting_resources','running','awaiting_input','cancel_requested',
        'needs_review','succeeded','failed','cancelled','expired')), phase TEXT NOT NULL, reason TEXT NOT NULL,
        budget TEXT NOT NULL CHECK(json_valid(budget)), created_at TEXT NOT NULL)""",
    """CREATE TABLE task_events(task_id TEXT NOT NULL REFERENCES tasks(id), seq INTEGER NOT NULL,
        kind TEXT NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)), created_at TEXT NOT NULL,
        PRIMARY KEY(task_id,seq))""",
    """CREATE TABLE archives(task_id TEXT PRIMARY KEY REFERENCES tasks(id), archived INTEGER NOT NULL CHECK(archived IN(0,1)))""",
    """CREATE TABLE holds(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
        evidence_digest TEXT NOT NULL, resolved INTEGER NOT NULL CHECK(resolved IN(0,1)), resolution_digest TEXT)""",
    """CREATE TABLE questions(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL,
        text TEXT NOT NULL, answered INTEGER NOT NULL DEFAULT 0 CHECK(answered IN(0,1)))""",
    "CREATE UNIQUE INDEX one_open_question ON questions(task_id) WHERE answered=0",
    """CREATE TABLE messages(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), operation_key TEXT NOT NULL,
        request_digest TEXT NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)), UNIQUE(task_id,operation_key))""",
    """CREATE TABLE metadata(kind TEXT NOT NULL CHECK(kind IN ('model','policy','solution','tool','validator')),
        id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1), digest TEXT NOT NULL,
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(kind,id,revision))""",
    """CREATE TABLE metadata_current(kind TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(kind,id), FOREIGN KEY(kind,id,revision) REFERENCES metadata(kind,id,revision))""",
    """CREATE TABLE authorizations(id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1),
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(id,revision))""",
    """CREATE TABLE authorization_current(id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
        FOREIGN KEY(id,revision) REFERENCES authorizations(id,revision))""",
    """CREATE TABLE grants(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
        body TEXT NOT NULL CHECK(json_valid(body)))""",
    """CREATE TABLE schedules(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, paused INTEGER NOT NULL CHECK(paused IN(0,1)),
        fence INTEGER NOT NULL CHECK(fence>=0), deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN(0,1)))""",
    """CREATE TABLE schedule_versions(id TEXT NOT NULL REFERENCES schedules(id), revision INTEGER NOT NULL,
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(id,revision))""",
    """CREATE TABLE occurrences(schedule_id TEXT NOT NULL REFERENCES schedules(id), nominal INTEGER NOT NULL,
        payload_revision INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN('materialized','accepted','suppressed')),
        task_id TEXT REFERENCES tasks(id), reason TEXT NOT NULL,
        PRIMARY KEY(schedule_id,nominal),
        FOREIGN KEY(schedule_id,payload_revision) REFERENCES schedule_versions(id,revision),
        CHECK((state='accepted' AND task_id IS NOT NULL) OR (state!='accepted' AND task_id IS NULL)))""",
    """CREATE TABLE operations(
        caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','registration_refused','rejected','accepted')),
        revision INTEGER NOT NULL CHECK(revision>=1), observation TEXT NOT NULL CHECK(observation IN('known','unknown')),
        snapshot TEXT CHECK(snapshot IS NULL OR json_valid(snapshot)), source_schedule TEXT REFERENCES schedules(id),
        source_revision INTEGER, reason TEXT, commit_id TEXT NOT NULL, task_id TEXT REFERENCES tasks(id),
        PRIMARY KEY(caller,operation,key),
        CHECK((status='accepted' AND task_id IS NOT NULL) OR (status!='accepted' AND task_id IS NULL)))""",
    """CREATE TABLE operation_events(caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL,
        revision INTEGER NOT NULL, status TEXT NOT NULL, commit_id TEXT NOT NULL, reason TEXT,
        PRIMARY KEY(caller,operation,key,revision),
        FOREIGN KEY(caller,operation,key) REFERENCES operations(caller,operation,key))""",
    """CREATE TABLE correlations(caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL,
        digest TEXT NOT NULL, draft_id TEXT NOT NULL, draft_revision INTEGER NOT NULL,
        PRIMARY KEY(caller,operation,key))""",
    """CREATE TABLE pending_intents(caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL,
        PRIMARY KEY(caller,operation), FOREIGN KEY(caller,operation,key) REFERENCES correlations(caller,operation,key))""",
    """CREATE TABLE action_ledger(task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL,
        tokens INTEGER NOT NULL CHECK(tokens>=0), active_ms INTEGER NOT NULL CHECK(active_ms>=0),
        state TEXT NOT NULL CHECK(state IN('reserved','unknown','charged')), actual_tokens INTEGER, actual_ms INTEGER,
        PRIMARY KEY(task_id,action_key))""",
    """CREATE TABLE attempts(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL,
        context_digest TEXT NOT NULL REFERENCES contexts(digest), epoch INTEGER NOT NULL CHECK(epoch>=0),
        dispatch_digest TEXT NOT NULL, run_id TEXT UNIQUE, classification TEXT NOT NULL CHECK(classification IN('pending','known','unknown')),
        UNIQUE(task_id,action_key), FOREIGN KEY(task_id,action_key) REFERENCES action_ledger(task_id,action_key))""",
    """CREATE TABLE outbox(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL,
        payload TEXT NOT NULL CHECK(json_valid(payload)), state TEXT NOT NULL CHECK(state IN('pending','acked','suppressed')),
        UNIQUE(task_id,action_key))""",
    """CREATE TABLE action_logs(task_id TEXT NOT NULL, action_key TEXT NOT NULL, body BLOB NOT NULL,
        PRIMARY KEY(task_id,action_key), FOREIGN KEY(task_id,action_key) REFERENCES action_ledger(task_id,action_key),
        CHECK(length(body)<=5242880))""",
    """CREATE TRIGGER task_identity_immutable BEFORE UPDATE ON tasks
        WHEN NEW.id!=OLD.id OR NEW.original_request!=OLD.original_request OR NEW.snapshot!=OLD.snapshot
        OR NEW.criteria!=OLD.criteria OR NEW.created_at!=OLD.created_at
        BEGIN SELECT RAISE(ABORT,'immutable task'); END""",
    """CREATE TRIGGER terminal_task_immutable BEFORE UPDATE ON tasks
        WHEN OLD.state IN('succeeded','failed','cancelled','expired')
        BEGIN SELECT RAISE(ABORT,'terminal task'); END""",
    """CREATE TRIGGER operation_identity_immutable BEFORE UPDATE ON operations
        WHEN NEW.caller!=OLD.caller OR NEW.operation!=OLD.operation OR NEW.key!=OLD.key OR NEW.digest!=OLD.digest
        OR (OLD.snapshot IS NOT NULL AND NEW.snapshot IS NOT NULL AND NEW.snapshot!=OLD.snapshot)
        OR (OLD.status!='pending' AND (NEW.status!=OLD.status OR NEW.task_id IS NOT OLD.task_id
        OR NEW.reason IS NOT OLD.reason OR NEW.commit_id!=OLD.commit_id OR NEW.revision!=OLD.revision))
        BEGIN SELECT RAISE(ABORT,'immutable outcome'); END""",
    "CREATE TRIGGER keep_dedupe BEFORE DELETE ON operations BEGIN SELECT RAISE(ABORT,'dedupe tombstone'); END",
]

for _table in (
    "draft_versions",
    "contexts",
    "task_events",
    "metadata",
    "authorizations",
    "schedule_versions",
    "operation_events",
    "correlations",
):
    for _verb in ("UPDATE", "DELETE"):
        STATEMENTS.append(
            f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} "
            "BEGIN SELECT RAISE(ABORT,'immutable history'); END"
        )

# Do not rewrite STATEMENTS: existing v1 homes must upgrade without losing history.
UPGRADE_1_TO_2 = [
    "ALTER TABLE questions ADD COLUMN lifecycle TEXT NOT NULL DEFAULT 'open' CHECK(lifecycle IN('open','answered','retired'))",
    "ALTER TABLE questions ADD COLUMN retired_event_seq INTEGER",
    "UPDATE questions SET lifecycle='answered' WHERE answered=1",
    "DROP INDEX one_open_question",
    "CREATE UNIQUE INDEX one_open_question ON questions(task_id) WHERE lifecycle='open'",
    """CREATE TRIGGER question_history BEFORE UPDATE ON questions
        WHEN NEW.id!=OLD.id OR NEW.task_id!=OLD.task_id OR NEW.revision!=OLD.revision OR NEW.text!=OLD.text
        OR OLD.lifecycle!='open'
        BEGIN SELECT RAISE(ABORT,'immutable question history'); END""",
    "CREATE TRIGGER keep_question BEFORE DELETE ON questions BEGIN SELECT RAISE(ABORT,'question history'); END",
]
for _verb in ("INSERT", "UPDATE"):
    UPGRADE_1_TO_2.append(
        f"""CREATE TRIGGER question_lifecycle_{_verb} BEFORE {_verb} ON questions
        WHEN ((NEW.lifecycle='answered') != (NEW.answered=1))
        OR ((NEW.lifecycle='retired') != (NEW.retired_event_seq IS NOT NULL))
        OR (NEW.lifecycle='retired' AND NOT EXISTS(
            SELECT 1 FROM task_events e, json_each(e.body,'$.retired_questions') q
            WHERE e.task_id=NEW.task_id AND e.seq=NEW.retired_event_seq
            AND json_extract(q.value,'$.id')=NEW.id AND json_extract(q.value,'$.revision')=NEW.revision))
        BEGIN SELECT RAISE(ABORT,'invalid question lifecycle'); END"""
    )

# Additive: do not rewrite accepted tasks, original zero-cost markers or v1/v2 DDL.
UPGRADE_2_TO_3 = [
    "CREATE TABLE trusted_profiles(digest TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE UNIQUE INDEX trusted_profile_tool ON trusted_profiles(json_extract(body,'$.tool_digest'))",
    """CREATE TABLE tool_permissions(profile_digest TEXT PRIMARY KEY REFERENCES trusted_profiles(digest),
        revision INTEGER NOT NULL, revoked INTEGER NOT NULL CHECK(revoked IN(0,1)), expires_at TEXT NOT NULL)""",
    """CREATE TABLE dispatch_control(id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN(0,1)), paused INTEGER NOT NULL CHECK(paused IN(0,1)))""",
    "INSERT INTO dispatch_control VALUES(1,0,0,0)",
    """CREATE TABLE dispatches(attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
        task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL, epoch INTEGER NOT NULL,
        profile_digest TEXT NOT NULL REFERENCES trusted_profiles(digest),
        document TEXT NOT NULL CHECK(json_valid(document)), digest TEXT NOT NULL,
        run_id TEXT, state TEXT NOT NULL, reason TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
        result TEXT CHECK(result IS NULL OR json_valid(result)), writer_token TEXT, hold_id TEXT REFERENCES holds(id),
        UNIQUE(task_id,action_key))""",
    """CREATE TRIGGER dispatch_identity_immutable BEFORE UPDATE ON dispatches
        WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.task_id!=OLD.task_id OR NEW.action_key!=OLD.action_key
        OR NEW.epoch!=OLD.epoch OR NEW.profile_digest!=OLD.profile_digest OR NEW.document!=OLD.document
        OR NEW.digest!=OLD.digest OR (OLD.run_id IS NOT NULL AND NEW.run_id IS NOT OLD.run_id)
        OR (OLD.result IS NOT NULL AND NEW.result IS NOT OLD.result)
        BEGIN SELECT RAISE(ABORT,'immutable dispatch'); END""",
    "CREATE TRIGGER keep_dispatch BEFORE DELETE ON dispatches BEGIN SELECT RAISE(ABORT,'dispatch tombstone'); END",
]
for _verb in ("UPDATE", "DELETE"):
    UPGRADE_2_TO_3.append(
        f"CREATE TRIGGER immutable_trusted_profiles_{_verb} BEFORE {_verb} ON trusted_profiles "
        "BEGIN SELECT RAISE(ABORT,'immutable profile'); END"
    )

# Stage06 only adds data. Original DDL and accepted contexts are never rewritten.
UPGRADE_3_TO_4 = [
    "CREATE TABLE model_catalogs(revision INTEGER PRIMARY KEY,digest TEXT UNIQUE NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE model_catalog_current(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL REFERENCES model_catalogs(revision))",
    "CREATE TABLE model_technical(id TEXT NOT NULL,revision INTEGER NOT NULL,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),derivation TEXT UNIQUE,PRIMARY KEY(id,revision))",
    "CREATE TABLE model_download_policy(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL,configuration TEXT NOT NULL,network_limit INTEGER NOT NULL,network_debited INTEGER NOT NULL DEFAULT 0,network_observed INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE model_download_plans(id TEXT PRIMARY KEY,digest TEXT UNIQUE NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE model_download_operations(id TEXT PRIMARY KEY,digest TEXT NOT NULL,plan_id TEXT NOT NULL REFERENCES model_download_plans(id),state TEXT NOT NULL,revision INTEGER NOT NULL,reason TEXT NOT NULL,created_at TEXT NOT NULL)",
    "CREATE TABLE model_download_commands(operation_id TEXT NOT NULL REFERENCES model_download_operations(id),id TEXT NOT NULL,digest TEXT NOT NULL,result TEXT NOT NULL,PRIMARY KEY(operation_id,id))",
    "CREATE TABLE model_download_events(operation_id TEXT NOT NULL REFERENCES model_download_operations(id),revision INTEGER NOT NULL,body TEXT NOT NULL,PRIMARY KEY(operation_id,revision))",
    "CREATE TABLE model_transfers(sha256 TEXT PRIMARY KEY,bytes INTEGER NOT NULL,source_digest TEXT NOT NULL,file TEXT NOT NULL,state TEXT NOT NULL,offset INTEGER NOT NULL DEFAULT 0,validator TEXT,network_limit INTEGER NOT NULL,network_debited INTEGER NOT NULL DEFAULT 0,network_observed INTEGER NOT NULL DEFAULT 0,attempts INTEGER NOT NULL DEFAULT 0,reason TEXT NOT NULL,io_key TEXT)",
    "CREATE TABLE model_interests(operation_id TEXT NOT NULL REFERENCES model_download_operations(id),sha256 TEXT NOT NULL REFERENCES model_transfers(sha256),active INTEGER NOT NULL CHECK(active IN(0,1)),PRIMARY KEY(operation_id,sha256))",
    "CREATE TABLE model_cache(sha256 TEXT PRIMARY KEY,bytes INTEGER NOT NULL,state TEXT NOT NULL)",
    "CREATE TABLE model_network_debits(id TEXT PRIMARY KEY,sha256 TEXT NOT NULL REFERENCES model_transfers(sha256),allowance INTEGER NOT NULL,observed INTEGER)",
    "CREATE TABLE model_installations(id TEXT PRIMARY KEY,bundle TEXT NOT NULL,model_id TEXT NOT NULL,model_revision INTEGER NOT NULL,metadata TEXT NOT NULL,technical TEXT NOT NULL,state TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(model_id,model_revision))",
    "CREATE TABLE model_byte_refs(bundle TEXT NOT NULL,kind TEXT NOT NULL,reference TEXT NOT NULL,expires_at TEXT,PRIMARY KEY(bundle,kind,reference))",
    "CREATE TABLE model_file_tombstones(bundle TEXT PRIMARY KEY,metadata TEXT NOT NULL,deleted_at TEXT NOT NULL)",
    "CREATE TABLE model_file_commands(id TEXT PRIMARY KEY,digest TEXT NOT NULL,result TEXT NOT NULL)",
    "CREATE TABLE model_publications(operation_id TEXT PRIMARY KEY REFERENCES model_download_operations(id),io_key TEXT NOT NULL)",
]
for _table in ('model_catalogs','model_technical','model_download_plans','model_download_commands','model_download_events','model_file_commands'):
    for _verb in ('UPDATE','DELETE'):
        UPGRADE_3_TO_4.append(
            f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} "
            "BEGIN SELECT RAISE(ABORT,'immutable model history'); END"
        )

# Additive07: same writer/identity ledger, no new allocator or registry.
UPGRADE_4_TO_5 = [
    "CREATE TABLE runtime07_operations(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL,state TEXT NOT NULL,revision INTEGER NOT NULL,reason TEXT NOT NULL,generation INTEGER NOT NULL,lease TEXT,result TEXT,created_at TEXT NOT NULL)",
    "CREATE TABLE runtime07_events(id TEXT NOT NULL REFERENCES runtime07_operations(id),seq INTEGER NOT NULL,body TEXT NOT NULL,PRIMARY KEY(id,seq))",
    "CREATE TABLE runtime07_slot(id INTEGER PRIMARY KEY CHECK(id=1),generation INTEGER NOT NULL,operation_id TEXT)",
    "INSERT INTO runtime07_slot VALUES(1,0,NULL)",
    "CREATE TABLE runtime07_plans(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL)",
    "CREATE TABLE runtime07_evidence(tuple_digest TEXT PRIMARY KEY,body TEXT NOT NULL)",
]

for _table in ('runtime07_plans','runtime07_evidence','runtime07_events'):
    for _verb in ('UPDATE','DELETE'):
        UPGRADE_4_TO_5.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable runtime history'); END")
UPGRADE_4_TO_5.append("CREATE TRIGGER runtime07_identity BEFORE UPDATE OF id,digest,body,generation,created_at ON runtime07_operations BEGIN SELECT RAISE(ABORT,'immutable runtime command'); END")

# Explicit production envelope and exact immutable grants; history survives restart.
UPGRADE_5_TO_6 = [
    "CREATE TABLE model_http_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,sha256 TEXT NOT NULL,body TEXT NOT NULL)",
    "CREATE TABLE model_download_envelope(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL)",
    "CREATE TABLE model_download_consents(plan_id TEXT PRIMARY KEY REFERENCES model_download_plans(id),digest TEXT NOT NULL,policy_revision INTEGER NOT NULL,body TEXT NOT NULL)",
]
for _table in ('model_download_envelope', 'model_download_consents', 'model_http_events'):
    for _verb in ('UPDATE', 'DELETE'):
        UPGRADE_5_TO_6.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable download consent'); END")

# An explicit, exact-plan one-attempt extension. Does not reset any debit/counter.
UPGRADE_6_TO_7 = [
    "CREATE TABLE model_transfer_attempt_grants(sha256 TEXT PRIMARY KEY,plan_id TEXT NOT NULL REFERENCES model_download_plans(id),digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TRIGGER immutable_attempt_grant_update BEFORE UPDATE ON model_transfer_attempt_grants BEGIN SELECT RAISE(ABORT,'immutable attempt grant'); END",
    "CREATE TRIGGER immutable_attempt_grant_delete BEFORE DELETE ON model_transfer_attempt_grants BEGIN SELECT RAISE(ABORT,'immutable attempt grant'); END",
]

# Same Task writer and ledger;08 phase identities never replace historical Runs.
UPGRADE_7_TO_8 = [
    "CREATE TABLE task08_builtins(key TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE task08_previews(draft_id TEXT NOT NULL,draft_revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(draft_id,draft_revision))",
    "CREATE TABLE task08_work(task_id TEXT PRIMARY KEY REFERENCES tasks(id),plan TEXT NOT NULL CHECK(json_valid(plan)),arguments TEXT,result TEXT,started INTEGER NOT NULL DEFAULT 0,resolved_input TEXT)",
    "CREATE TABLE task08_attachment_names(artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id),name TEXT NOT NULL)",
    "CREATE TABLE task08_actions(task_id TEXT NOT NULL REFERENCES tasks(id),ordinal INTEGER NOT NULL,action_key TEXT NOT NULL UNIQUE,phase TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),result TEXT,retained_bytes INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(task_id,ordinal),FOREIGN KEY(task_id,action_key) REFERENCES action_ledger(task_id,action_key))",
    "CREATE TRIGGER task08_plan_immutable BEFORE UPDATE OF task_id,plan ON task08_work BEGIN SELECT RAISE(ABORT,'immutable Task08 plan'); END",
    "CREATE TRIGGER task08_action_identity BEFORE UPDATE OF task_id,ordinal,action_key,phase,kind,body ON task08_actions BEGIN SELECT RAISE(ABORT,'immutable Task08 action'); END",
    "CREATE TRIGGER task08_action_delete BEFORE DELETE ON task08_actions BEGIN SELECT RAISE(ABORT,'immutable Task08 action'); END",
]
for _table in ('task08_builtins','task08_previews'):
    for _verb in ('UPDATE','DELETE'):
        UPGRADE_7_TO_8.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable08 history'); END")


# Additive09 metadata and immutable evidence in the existing Personal store.
UPGRADE_8_TO_9 = [
 "CREATE TABLE policy09_heads(scope TEXT PRIMARY KEY,id TEXT NOT NULL,revision INTEGER NOT NULL)",
 "CREATE TABLE policy09_revocations(id TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(id,revision))",
 "CREATE TABLE context09_commands(id TEXT PRIMARY KEY,kind TEXT NOT NULL,digest TEXT NOT NULL,result TEXT NOT NULL CHECK(json_valid(result)))",
 "CREATE TABLE context09_components(digest TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)))",
 "CREATE TABLE context09_sources(id TEXT NOT NULL,revision INTEGER NOT NULL,project_id TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),revoked INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(id,revision))",
 "CREATE TABLE context09_corpora(id TEXT NOT NULL,revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(id,revision))",
 "CREATE TABLE context09_plans(digest TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)))",
 "CREATE TABLE context09_task_plans(task_id TEXT NOT NULL REFERENCES tasks(id),revision INTEGER NOT NULL,plan_digest TEXT NOT NULL REFERENCES context09_plans(digest),PRIMARY KEY(task_id,revision))",
 "CREATE TABLE context09_views(artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id),task_id TEXT NOT NULL REFERENCES tasks(id),body TEXT NOT NULL CHECK(json_valid(body)))",
 "CREATE TABLE model_quality09(id TEXT PRIMARY KEY,tuple_digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
 "CREATE TABLE context09_jobs(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),state TEXT NOT NULL,reason TEXT NOT NULL,lease TEXT,process TEXT,result TEXT)",
]
for _table in ('policy09_revocations','context09_commands','context09_components','context09_corpora','context09_plans','context09_task_plans','context09_views','model_quality09'):
 for _verb in ('UPDATE','DELETE'):
  UPGRADE_8_TO_9.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END")
UPGRADE_8_TO_9.append("CREATE TRIGGER source09_identity BEFORE UPDATE ON context09_sources WHEN NEW.id!=OLD.id OR NEW.revision!=OLD.revision OR NEW.project_id!=OLD.project_id OR NEW.body!=OLD.body OR NEW.revoked<OLD.revoked BEGIN SELECT RAISE(ABORT,'immutable09 source'); END")

UPGRADE_9_TO_10 = [
 "CREATE TABLE context09_network_history(id INTEGER PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)))",
 "CREATE TRIGGER context09_history_update BEFORE UPDATE ON context09_network_history BEGIN SELECT RAISE(ABORT,'immutable network history'); END",
 "CREATE TRIGGER context09_history_delete BEFORE DELETE ON context09_network_history BEGIN SELECT RAISE(ABORT,'immutable network history'); END",
]

# Stage10 uses the same SQLite authority/Tasks, not a parallel task queue.
UPGRADE_10_TO_11 = [
 "ALTER TABLE occurrences RENAME TO occurrences10_legacy",
 "CREATE TABLE occurrences(schedule_id TEXT NOT NULL REFERENCES schedules(id),nominal INTEGER NOT NULL,payload_revision INTEGER NOT NULL,state TEXT NOT NULL CHECK(state IN('materialized','accepted','suppressed','skipped')),task_id TEXT REFERENCES tasks(id),reason TEXT NOT NULL,PRIMARY KEY(schedule_id,nominal),FOREIGN KEY(schedule_id,payload_revision) REFERENCES schedule_versions(id,revision),CHECK((state='accepted' AND task_id IS NOT NULL) OR (state!='accepted' AND task_id IS NULL)))",
 "INSERT INTO occurrences SELECT * FROM occurrences10_legacy",
 "DROP TABLE occurrences10_legacy",
 "CREATE TABLE scheduler10_owner(id INTEGER PRIMARY KEY CHECK(id=1),epoch INTEGER NOT NULL,token TEXT NOT NULL,scan_after INTEGER NOT NULL DEFAULT 0)",
 "INSERT INTO scheduler10_owner VALUES(1,0,'',0)",
 "CREATE TABLE settings10(id INTEGER PRIMARY KEY CHECK(id=1),timezone TEXT NOT NULL)",
 "CREATE TABLE schedule10_templates(id TEXT NOT NULL,revision INTEGER NOT NULL,draft_id TEXT NOT NULL,draft_revision INTEGER NOT NULL,PRIMARY KEY(id,revision),FOREIGN KEY(id,revision) REFERENCES schedule_versions(id,revision))",
 "CREATE TABLE schedule10_outbox(id TEXT PRIMARY KEY,schedule_id TEXT NOT NULL,nominal INTEGER,revision INTEGER NOT NULL,kind TEXT NOT NULL,queue_consent INTEGER NOT NULL,state TEXT NOT NULL,reason TEXT NOT NULL,digest TEXT,task_id TEXT REFERENCES tasks(id),UNIQUE(schedule_id,nominal),FOREIGN KEY(schedule_id,revision) REFERENCES schedule_versions(id,revision))",
 "CREATE TABLE commands10(id TEXT PRIMARY KEY,kind TEXT NOT NULL,digest TEXT NOT NULL,result TEXT NOT NULL CHECK(json_valid(result)))",
 "CREATE TABLE inbox10(source_id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),task_id TEXT REFERENCES tasks(id),state TEXT NOT NULL)",
 "CREATE TABLE input10(scope TEXT PRIMARY KEY,revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
]

# Data-only annotations for existing Solution metadata; no executable registry.
UPGRADE_11_TO_12 = [
 "CREATE TABLE solution12_manifests(kind TEXT NOT NULL CHECK(kind='solution'),id TEXT NOT NULL,revision INTEGER NOT NULL,owner_id TEXT NOT NULL,project_id TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(id,revision),FOREIGN KEY(kind,id,revision) REFERENCES metadata(kind,id,revision))",
 "CREATE TABLE solution12_commands(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,project_id TEXT NOT NULL,digest TEXT NOT NULL,result TEXT NOT NULL CHECK(json_valid(result)))",
 "CREATE TABLE solution12_archives(id TEXT PRIMARY KEY,operation_id TEXT NOT NULL REFERENCES solution12_commands(id))",
]
for _table in ('solution12_manifests','solution12_commands','solution12_archives'):
 for _verb in ('UPDATE','DELETE'):
  UPGRADE_11_TO_12.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable12 draft history'); END")
for _verb in ('UPDATE','DELETE'):
 for _table in ('commands10','schedule10_templates'):
  UPGRADE_10_TO_11.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable10 history'); END")

# Owner-fixed criteria and preparation requests, never execution grants.
UPGRADE_12_TO_13 = [
 "CREATE TABLE solution12_suites(id TEXT NOT NULL,revision INTEGER NOT NULL,owner_id TEXT NOT NULL,project_id TEXT NOT NULL,solution_id TEXT NOT NULL,solution_revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(id,revision),FOREIGN KEY(solution_id,solution_revision) REFERENCES solution12_manifests(id,revision))",
 "CREATE TABLE solution12_requests(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,project_id TEXT NOT NULL,solution_id TEXT NOT NULL,solution_revision INTEGER NOT NULL,suite_id TEXT NOT NULL,suite_revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),FOREIGN KEY(solution_id,solution_revision) REFERENCES solution12_manifests(id,revision),FOREIGN KEY(suite_id,suite_revision) REFERENCES solution12_suites(id,revision))",
 "CREATE TABLE solution12_observations(request_id TEXT PRIMARY KEY REFERENCES solution12_requests(id),body TEXT NOT NULL CHECK(json_valid(body)))",
]
for _table in ('solution12_suites','solution12_requests','solution12_observations'):
 for _verb in ('UPDATE','DELETE'):
  UPGRADE_12_TO_13.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable12 criteria history'); END")

# 12-C execution attempts annotate immutable requests; no second Task/ledger.
UPGRADE_13_TO_14 = [
 "CREATE TABLE solution12_attempts(id TEXT PRIMARY KEY,request_id TEXT NOT NULL REFERENCES solution12_requests(id),owner_id TEXT NOT NULL,project_id TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
 "CREATE TABLE solution12_attempt_events(attempt_id TEXT NOT NULL REFERENCES solution12_attempts(id),revision INTEGER NOT NULL CHECK(revision>=1),body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(attempt_id,revision))",
]
for _table in ('solution12_attempts','solution12_attempt_events'):
 for _verb in ('UPDATE','DELETE'):
  UPGRADE_13_TO_14.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable12 attempt history'); END")

# Exact lifecycle projection, never mutation of historical manifests/approval.
UPGRADE_15_TO_16 = [
 "CREATE TABLE solution12_lifecycle(solution_id TEXT NOT NULL,manifest_revision INTEGER NOT NULL,ordinal INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(solution_id,manifest_revision,ordinal),FOREIGN KEY(solution_id,manifest_revision) REFERENCES solution12_manifests(id,revision))",
 "CREATE TABLE solution12_sources(operation_id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,project_id TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
]
UPGRADE_15_TO_16.append("CREATE TABLE solution12_executions(task_id TEXT PRIMARY KEY REFERENCES tasks(id),request_id TEXT UNIQUE NOT NULL REFERENCES solution12_requests(id),attempt_id TEXT UNIQUE NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))")
for _table in ('solution12_lifecycle','solution12_sources','solution12_executions'):
 for _verb in ('UPDATE','DELETE'):
  UPGRADE_15_TO_16.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable85 solution history'); END")

# Console13 archive history is independent of immutable terminal Task rows.
UPGRADE_16_TO_17 = [
 "CREATE TABLE task_archive_events(task_id TEXT NOT NULL REFERENCES tasks(id),revision INTEGER NOT NULL CHECK(revision>=1),archived INTEGER NOT NULL CHECK(archived IN(0,1)),recorded_at TEXT NOT NULL,PRIMARY KEY(task_id,revision))",
 "CREATE TRIGGER immutable_task_archive_events_update BEFORE UPDATE ON task_archive_events BEGIN SELECT RAISE(ABORT,'immutable archive history'); END",
 "CREATE TRIGGER immutable_task_archive_events_delete BEFORE DELETE ON task_archive_events BEGIN SELECT RAISE(ABORT,'immutable archive history'); END",
]

# Local MCP only annotates existing authorization/operation/Task authorities.
# No queue, executable registry or second execution/budget ledger is added.
UPGRADE_17_TO_18 = [
 "CREATE TABLE mcp14_connections(id TEXT PRIMARY KEY,revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))",
 "CREATE TABLE mcp14_events(connection_id TEXT NOT NULL REFERENCES mcp14_connections(id),revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(connection_id,revision))",
 "CREATE TABLE mcp14_bindings(connection_id TEXT NOT NULL REFERENCES mcp14_connections(id),generation INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(connection_id,generation))",
 "CREATE TABLE mcp14_commands(id TEXT PRIMARY KEY,digest TEXT NOT NULL,result TEXT NOT NULL CHECK(json_valid(result)))",
 "CREATE TABLE mcp14_invocations(connection_id TEXT NOT NULL REFERENCES mcp14_connections(id),operation_key TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(connection_id,operation_key))",
 "CREATE TABLE mcp14_handles(handle TEXT PRIMARY KEY,connection_id TEXT NOT NULL REFERENCES mcp14_connections(id),operation_key TEXT NOT NULL,task_id TEXT NOT NULL REFERENCES tasks(id),UNIQUE(connection_id,operation_key),UNIQUE(connection_id,task_id))",
]
for _table in ('mcp14_events','mcp14_bindings','mcp14_commands','mcp14_invocations','mcp14_handles'):
 for _verb in ('UPDATE','DELETE'):
  UPGRADE_17_TO_18.append(f"CREATE TRIGGER immutable_{_table}_{_verb} BEFORE {_verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable14 history'); END")

# Origin projection history only: no Task, execution, quota or credential state.
UPGRADE_18_TO_19 = (
    "CREATE TABLE fleet109_projections(operation_key TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1), body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=32768), PRIMARY KEY(operation_key,revision))",
)

UPGRADE_18_TO_19 += tuple(
    f"CREATE TRIGGER immutable_fleet109_{verb.lower()} BEFORE {verb} ON fleet109_projections BEGIN SELECT RAISE(ABORT,'immutable fleet projection history'); END"
    for verb in ('UPDATE','DELETE')
)

# Online headless companions of existing Task/operation lifecycle. No queue.
UPGRADE_19_TO_20 = (
    "CREATE TABLE fleet110_target_intents(identity TEXT PRIMARY KEY,operation_key TEXT NOT NULL,authority TEXT NOT NULL,digest TEXT NOT NULL,personal_key TEXT NOT NULL UNIQUE,snapshot TEXT NOT NULL CHECK(json_valid(snapshot) AND length(CAST(snapshot AS BLOB))<=32768))",
    "CREATE TABLE fleet110_origins(operation_key TEXT PRIMARY KEY,authority TEXT NOT NULL,digest TEXT NOT NULL,submission TEXT NOT NULL CHECK(json_valid(submission) AND length(CAST(submission AS BLOB))<=32768),body TEXT CHECK(body IS NULL OR (json_valid(body) AND length(CAST(body AS BLOB))<=32768)))",
    "CREATE TABLE fleet110_targets(identity TEXT PRIMARY KEY,operation_key TEXT NOT NULL,authority TEXT NOT NULL,digest TEXT NOT NULL,task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=32768),start_intent INTEGER NOT NULL DEFAULT 0 CHECK(start_intent IN(0,1)),drained INTEGER NOT NULL DEFAULT 0 CHECK(drained IN(0,1)))",
    "CREATE TABLE fleet110_target_events(identity TEXT NOT NULL REFERENCES fleet110_targets(identity),seq INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=32768),PRIMARY KEY(identity,seq))",
    "CREATE TABLE fleet110_control(id INTEGER PRIMARY KEY CHECK(id=1),remote_enabled INTEGER NOT NULL DEFAULT 0 CHECK(remote_enabled IN(0,1)),drained INTEGER NOT NULL DEFAULT 0 CHECK(drained IN(0,1)))",
    "INSERT INTO fleet110_control VALUES(1,0,0)",
)
UPGRADE_19_TO_20 += tuple(f"CREATE TRIGGER immutable_fleet110_target_events_{verb.lower()} BEFORE {verb} ON fleet110_target_events BEGIN SELECT RAISE(ABORT,'immutable target history'); END" for verb in ('UPDATE','DELETE'))

# Recovery receipts of the existing delivery/Personal operation, never a queue.
UPGRADE_20_TO_21 = (
    "CREATE TABLE fleet111_cancellations(identity TEXT PRIMARY KEY,operation_key TEXT NOT NULL,authority TEXT NOT NULL,digest TEXT NOT NULL,personal_key TEXT NOT NULL UNIQUE,snapshot TEXT NOT NULL CHECK(json_valid(snapshot) AND length(CAST(snapshot AS BLOB))<=32768))",
    "CREATE TABLE fleet111_progress(scope TEXT PRIMARY KEY,cursor INTEGER NOT NULL CHECK(cursor>=0))",
    "CREATE TABLE fleet111_observations(identity TEXT PRIMARY KEY,operation_key TEXT NOT NULL,authority TEXT NOT NULL,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=32768),code TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN('refused','waiting','observed')),task_id TEXT REFERENCES tasks(id),seq INTEGER NOT NULL CHECK(seq>=1))",
    "CREATE TABLE fleet111_observation_events(identity TEXT NOT NULL REFERENCES fleet111_observations(identity),seq INTEGER NOT NULL,code TEXT NOT NULL,state TEXT NOT NULL,server_revision INTEGER NOT NULL,PRIMARY KEY(identity,seq))",
    "CREATE TABLE fleet111_origin_events(operation_key TEXT NOT NULL REFERENCES fleet110_origins(operation_key),seq INTEGER NOT NULL,phase TEXT NOT NULL,code TEXT,PRIMARY KEY(operation_key,seq))",
)
for _table in ('fleet111_observation_events','fleet111_origin_events'):
    UPGRADE_20_TO_21 += tuple(f"CREATE TRIGGER immutable_{_table}_{verb.lower()} BEFORE {verb} ON {_table} BEGIN SELECT RAISE(ABORT,'immutable fleet recovery history'); END" for verb in ('UPDATE','DELETE'))

# Finite Server-issued permits are companions of existing Tasks/Run receipts.
# They never replace the canonical action ledger or executable outbox.
UPGRADE_21_TO_22 = (
    "CREATE TABLE fleet114_control(scope TEXT PRIMARY KEY,enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN(0,1)))",
    "CREATE TABLE fleet114_grants(scope TEXT NOT NULL,id TEXT NOT NULL,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=524288),anchor TEXT NOT NULL CHECK(json_valid(anchor)),PRIMARY KEY(scope,id))",
    "CREATE TABLE fleet114_occurrences(identity TEXT PRIMARY KEY,scope TEXT NOT NULL,grant_id TEXT NOT NULL,operation_key TEXT NOT NULL,digest TEXT NOT NULL,schedule_id TEXT NOT NULL,nominal_utc TEXT NOT NULL,occurrence_id TEXT NOT NULL UNIQUE,task_id TEXT UNIQUE REFERENCES tasks(id),state TEXT NOT NULL CHECK(state IN('reserved','accepted','started','fenced')),start_body TEXT CHECK(start_body IS NULL OR json_valid(start_body)),start_acked INTEGER NOT NULL DEFAULT 0 CHECK(start_acked IN(0,1)),UNIQUE(scope,operation_key),UNIQUE(scope,schedule_id,nominal_utc),FOREIGN KEY(scope,grant_id) REFERENCES fleet114_grants(scope,id))",
    "CREATE TABLE fleet114_events(identity TEXT NOT NULL,seq INTEGER NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=32768),PRIMARY KEY(identity,seq))",
)
UPGRADE_21_TO_22 += tuple(f"CREATE TRIGGER immutable_fleet114_events_{verb.lower()} BEFORE {verb} ON fleet114_events BEGIN SELECT RAISE(ABORT,'immutable offline permit history'); END" for verb in ('UPDATE','DELETE'))


# Core Function authority supersedes the mutable R1 projection. Schema23 also
# fences old binaries before they can execute a stale approval from that table.
UPGRADE_22_TO_23 = (
    "CREATE TABLE IF NOT EXISTS function_versions(id TEXT PRIMARY KEY, function_id TEXT NOT NULL, version_id TEXT UNIQUE NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE IF NOT EXISTS function_operations(id TEXT PRIMARY KEY, digest TEXT NOT NULL, entity TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS function_tool_names(function_id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL)",
    "CREATE TABLE IF NOT EXISTS function_migrations(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE IF NOT EXISTS function_mcp_connections(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE IF NOT EXISTS function_mcp_commands(id TEXT PRIMARY KEY, digest TEXT NOT NULL, entity TEXT NOT NULL)",
)

UPGRADE_24_TO_25 = [
    "CREATE TABLE agent_versions(id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, version_id TEXT UNIQUE NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE agent_runs(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=5242880))",
    "CREATE TABLE agent_operations(id TEXT PRIMARY KEY, digest TEXT NOT NULL, entity TEXT NOT NULL)",
]

# Kept explicit for historical-fixture construction and rollback verification.
UPGRADE_23_TO_24 = [
    'CREATE TABLE function_worker_tasks(id TEXT PRIMARY KEY, origin TEXT NOT NULL, sdk_run_id TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(origin,sdk_run_id))',
]


UPGRADE_25_TO_26 = [
    "CREATE TABLE model_api_connections(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE model_api_commands(id TEXT PRIMARY KEY, digest TEXT NOT NULL, entity TEXT NOT NULL)",
]

# Personal conversations and non-secret UX state. Provider credentials are refs only.
UPGRADE_26_TO_27 = [
    "CREATE TABLE experience(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE chat_providers(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE chats(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=5242880))",
]

# Personal's schema is independent of the server's schema 54. The owner
# approved this forward-only 27→28 migration for Task Models on 2026-12-03.
UPGRADE_27_TO_28 = [
    "CREATE TABLE runtime_placements(id TEXT PRIMARY KEY, engine TEXT NOT NULL, scope TEXT NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE INDEX runtime_placements_scope ON runtime_placements(engine,scope)",
    "CREATE TABLE media_objects(sha256 TEXT PRIMARY KEY, bytes INTEGER NOT NULL CHECK(bytes>=0), media_type TEXT NOT NULL, duration_s REAL, pages INTEGER, width INTEGER, height INTEGER, created_at REAL NOT NULL, last_used_at REAL NOT NULL, retention TEXT NOT NULL)",
    "CREATE TABLE media_refs(ref TEXT PRIMARY KEY, sha256 TEXT NOT NULL REFERENCES media_objects(sha256), scope_kind TEXT NOT NULL, scope_id TEXT NOT NULL, created_at REAL NOT NULL, pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN(0,1)))",
    "CREATE INDEX media_refs_scope ON media_refs(scope_kind,scope_id)",
    "CREATE TABLE media_uploads(id TEXT PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE task_model_runs(id TEXT PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE task_model_settings(key TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "CREATE TABLE model_blob_refs(sha256 TEXT NOT NULL, profile_id TEXT NOT NULL, role TEXT NOT NULL, PRIMARY KEY(sha256,profile_id,role))",
]

# Parsing and execution budgets belong to saved workload/approved profiles.
# Keep settled history readable rather than imposing a second fixed SQL cap.
# JSON validity and primary keys remain enforced; no authority or state changes.
UPGRADE_28_TO_29 = [
    "CREATE TABLE agent_runs29(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "INSERT INTO agent_runs29 SELECT id,body FROM agent_runs",
    "DROP TABLE agent_runs",
    "ALTER TABLE agent_runs29 RENAME TO agent_runs",
    "CREATE TABLE chats29(id TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)))",
    "INSERT INTO chats29 SELECT id,body FROM chats",
    "DROP TABLE chats",
    "ALTER TABLE chats29 RENAME TO chats",
]

# Optional content-free analytics is independent of dispatch outboxes.
from .telemetry_schema import STATEMENTS as UPGRADE_29_TO_30

# Local descriptions never participate in a Core version or an approval of code.
UPGRADE_30_TO_31 = [
    """CREATE TABLE IF NOT EXISTS function_info_versions(
        generation INTEGER PRIMARY KEY AUTOINCREMENT,
        entity TEXT NOT NULL REFERENCES function_versions(id),
        revision INTEGER NOT NULL CHECK(revision>0),
        operation_id TEXT NOT NULL UNIQUE REFERENCES function_operations(id),
        body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=16384),
        UNIQUE(entity,revision))""",
    """CREATE TABLE IF NOT EXISTS function_info_heads(
        entity TEXT PRIMARY KEY REFERENCES function_versions(id),
        edit INTEGER NOT NULL, active INTEGER,
        FOREIGN KEY(entity,edit) REFERENCES function_info_versions(entity,revision),
        FOREIGN KEY(entity,active) REFERENCES function_info_versions(entity,revision))""",
]

# A local receipt cannot authorize execution. No saved credentials, payloads
# or durable opt-in, including when this database is restored from backup.
UPGRADE_31_TO_32 = [
    """CREATE TABLE IF NOT EXISTS inference_steps(
        authority TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('origin','target')),
        step TEXT NOT NULL, binding TEXT NOT NULL, attempt TEXT, local_id TEXT,
        phase TEXT NOT NULL CHECK(phase IN ('intent','accepted','committed','running','unknown','ended')),
        seq INTEGER NOT NULL DEFAULT 0 CHECK(seq BETWEEN 0 AND 256),
        terminal TEXT CHECK(terminal IS NULL OR length(terminal)<=2048),
        PRIMARY KEY(authority,side,step), UNIQUE(authority,side,attempt)
    )"""
]

UPGRADE_32_TO_33 = [
    """CREATE TABLE IF NOT EXISTS skill_versions(
        id TEXT PRIMARY KEY, family TEXT NOT NULL, version INTEGER NOT NULL,
        fingerprint TEXT NOT NULL, snapshot TEXT, revision INTEGER NOT NULL DEFAULT 1,
        state TEXT NOT NULL CHECK(state IN ('proposed','reviewed','revoked','deleted')),
        UNIQUE(family,version), CHECK((snapshot IS NULL)=(state='deleted'))
    )""",
    """CREATE TABLE IF NOT EXISTS skill_bindings(
        skill TEXT NOT NULL REFERENCES skill_versions(id), agent TEXT NOT NULL REFERENCES agent_versions(id),
        installation TEXT NOT NULL, revision INTEGER NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('manual','paused')),
        PRIMARY KEY(skill,agent)
    )""",
    """CREATE TABLE IF NOT EXISTS skill_commands(
        id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, receipt TEXT NOT NULL
    )"""
]


# A v33 connection already open during upgrade must not orphan a delivery.
FLEET_DELETE_GUARD = """CREATE TRIGGER protect_fleet_delivery BEFORE DELETE ON chats
    WHEN json_extract(OLD.body,'$.backend')='fleet'
     AND coalesce(json_extract(OLD.body,'$.fleet.state'),'') NOT IN ('draft','refused')
     AND json_extract(OLD.body,'$.fleet.delivery_closed') IS NOT 1
    BEGIN SELECT RAISE(ABORT,'Fleet delivery pending'); END"""


UPGRADE_34_TO_35 = ["""CREATE TABLE IF NOT EXISTS skill_intents(
    id TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL, agent TEXT NOT NULL, skill TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK(generation > 0), selection TEXT NOT NULL, signature TEXT NOT NULL,
    state TEXT NOT NULL, run TEXT, UNIQUE(owner,agent,skill,generation),
    CHECK((state IN ('prepared','closed') AND run IS NULL) OR
          (state IN ('accepted','seen') AND run IS NOT NULL)))"""]

# Enforce the reservation even for a previous writer still connected during upgrade.
SKILL_KEY_GUARD = """CREATE TRIGGER reserve_skill_key BEFORE INSERT ON agent_operations
WHEN EXISTS (SELECT 1 FROM skill_intents WHERE id=NEW.id AND
             (state!='accepted' OR run IS NOT NEW.entity))
BEGIN SELECT RAISE(ABORT, 'reserved operation'); END"""
