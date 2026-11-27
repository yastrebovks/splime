"""Immutable empty0→v1 migration and explicit v1→v2; independent of daemon."""

SCHEMA_VERSION = 2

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
