BEGIN TRANSACTION;
CREATE TABLE action_ledger(task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL,
        tokens INTEGER NOT NULL CHECK(tokens>=0), active_ms INTEGER NOT NULL CHECK(active_ms>=0),
        state TEXT NOT NULL CHECK(state IN('reserved','unknown','charged')), actual_tokens INTEGER, actual_ms INTEGER,
        PRIMARY KEY(task_id,action_key));
INSERT INTO "action_ledger" VALUES('01a2080e-0c9c-79b6-8421-06186f96c01a','01a2080e-0c98-791a-ba84-6fa90e5aebf7',0,0,'reserved',NULL,NULL);
CREATE TABLE action_logs(task_id TEXT NOT NULL, action_key TEXT NOT NULL, body BLOB NOT NULL,
        PRIMARY KEY(task_id,action_key), FOREIGN KEY(task_id,action_key) REFERENCES action_ledger(task_id,action_key),
        CHECK(length(body)<=5242880));
CREATE TABLE archives(task_id TEXT PRIMARY KEY REFERENCES tasks(id), archived INTEGER NOT NULL CHECK(archived IN(0,1)));
CREATE TABLE artifact_roots(
        artifact_id TEXT NOT NULL REFERENCES artifacts(id), kind TEXT NOT NULL, root_id TEXT NOT NULL,
        PRIMARY KEY(artifact_id,kind,root_id));
CREATE TABLE artifacts(
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, expected_hash TEXT NOT NULL, bytes INTEGER NOT NULL CHECK(bytes>=0),
        media_type TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('selected_input','task_output')),
        state TEXT NOT NULL CHECK(state IN ('preparing','ready','error','expired')), created_at TEXT NOT NULL);
CREATE TABLE attempts(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL,
        context_digest TEXT NOT NULL REFERENCES contexts(digest), epoch INTEGER NOT NULL CHECK(epoch>=0),
        dispatch_digest TEXT NOT NULL, run_id TEXT UNIQUE, classification TEXT NOT NULL CHECK(classification IN('pending','known','unknown')),
        UNIQUE(task_id,action_key), FOREIGN KEY(task_id,action_key) REFERENCES action_ledger(task_id,action_key));
CREATE TABLE authorization_current(id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
        FOREIGN KEY(id,revision) REFERENCES authorizations(id,revision));
INSERT INTO "authorization_current" VALUES('01a20584-7efe-7f70-a971-9d2a7bb06b5f',1);
CREATE TABLE authorizations(id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1),
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(id,revision));
INSERT INTO "authorizations" VALUES('01a20584-7efe-7f70-a971-9d2a7bb06b5f',1,'{"binding":{"kind":"schedule","schedule_id":"01a20584-7efe-7a8a-b804-a9950d9599bf"},"budget_limits":{"max_actions":12,"max_active_ms":600000,"max_tokens":8192,"wall_seconds":86400},"expires_at":"2026-11-24T23:08:19.071658Z","exports":[{"argument_schema_digest":null,"context":{"model_pin":null,"object_version_ids":["11111111111111111111111111111111"],"revision":1,"route":"deterministic_core","solution_ref":null,"tool_digests":[],"validator_digests":[]},"effects":"read_selected_write_task"}],"id":"01a20584-7efe-7f70-a971-9d2a7bb06b5f","input_scope":{"input_refs":[],"kind":"selected"},"installation_id":"01a20584-7ef9-7a9d-816e-a1a0b94c5c4c","issued_at":"2026-11-22T23:08:19.071658Z","issuer_id":"01a20584-7ef9-735f-b3bf-5b4d8ea56220","max_argument_bytes":65536,"output_policy":"new_task_owned","owner_id":"01a20584-7ef9-735f-b3bf-5b4d8ea56220","revision":1,"revoked":false}');
CREATE TABLE context09_commands(id TEXT PRIMARY KEY,kind TEXT NOT NULL,digest TEXT NOT NULL,result TEXT NOT NULL CHECK(json_valid(result)));
CREATE TABLE context09_components(digest TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE context09_corpora(id TEXT NOT NULL,revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(id,revision));
CREATE TABLE context09_jobs(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),state TEXT NOT NULL,reason TEXT NOT NULL,lease TEXT,process TEXT,result TEXT);
CREATE TABLE context09_network_history(id INTEGER PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE context09_plans(digest TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE context09_sources(id TEXT NOT NULL,revision INTEGER NOT NULL,project_id TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),revoked INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(id,revision));
CREATE TABLE context09_task_plans(task_id TEXT NOT NULL REFERENCES tasks(id),revision INTEGER NOT NULL,plan_digest TEXT NOT NULL REFERENCES context09_plans(digest),PRIMARY KEY(task_id,revision));
CREATE TABLE context09_views(artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id),task_id TEXT NOT NULL REFERENCES tasks(id),body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE contexts(digest TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)));
INSERT INTO "contexts" VALUES('0ee531fc060b1d6ec7aaff9323e8c593e5cfe98ad5fafe09dc1640ebe32498f1','{"model_pin":null,"object_version_ids":["11111111111111111111111111111111"],"revision":1,"route":"deterministic_core","solution_ref":null,"tool_digests":[],"validator_digests":[]}');
CREATE TABLE correlations(caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL,
        digest TEXT NOT NULL, draft_id TEXT NOT NULL, draft_revision INTEGER NOT NULL,
        PRIMARY KEY(caller,operation,key));
INSERT INTO "correlations" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf','manual_run','01a2080e-0c98-791a-ba84-6fa90e5aebf7','76cfdc36c2942a2469ecf30ccf5ffa49766373828cde78cd6643bcec8bb9e1b2','01a20584-7efe-79f6-9326-578f6d764ea1',1);
CREATE TABLE dispatch_control(id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN(0,1)), paused INTEGER NOT NULL CHECK(paused IN(0,1)));
INSERT INTO "dispatch_control" VALUES(1,0,0,0);
CREATE TABLE dispatches(attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
        task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL, epoch INTEGER NOT NULL,
        profile_digest TEXT NOT NULL REFERENCES trusted_profiles(digest),
        document TEXT NOT NULL CHECK(json_valid(document)), digest TEXT NOT NULL,
        run_id TEXT, state TEXT NOT NULL, reason TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
        result TEXT CHECK(result IS NULL OR json_valid(result)), writer_token TEXT, hold_id TEXT REFERENCES holds(id),
        UNIQUE(task_id,action_key));
CREATE TABLE draft_versions(id TEXT NOT NULL REFERENCES drafts(id), revision INTEGER NOT NULL,
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(id,revision));
INSERT INTO "draft_versions" VALUES('01a20584-7efe-79f6-9326-578f6d764ea1',1,'{"id":"01a20584-7efe-79f6-9326-578f6d764ea1","installation_id":"01a20584-7ef9-7a9d-816e-a1a0b94c5c4c","launch_summary_digest":"6729a83d7076e5c6b46bff5a4ff32d36b8a99f6c4c044aba5cc1a8caf95dd71c","lineage":null,"owner_id":"01a20584-7ef9-735f-b3bf-5b4d8ea56220","payload":{"input_refs":[],"kind":"freeform","text":"Синтетический запрос\nбез нормализации ё"},"project_id":"01a20584-7ef9-738b-aab4-3a79e2399d15","revision":1}');
CREATE TABLE drafts(id TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK(revision>=1));
INSERT INTO "drafts" VALUES('01a20584-7efe-79f6-9326-578f6d764ea1',1);
CREATE TABLE grants(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
        body TEXT NOT NULL CHECK(json_valid(body)));
INSERT INTO "grants" VALUES('01a2080e-0c9c-71bc-8e28-770c7e43d6ec','01a2080e-0c9c-79b6-8421-06186f96c01a','{"authorization_export_index":0,"budget":{"active_ms":0,"charged_tokens":0,"max_actions":12,"max_active_ms":600000,"max_tokens":8192,"reserved_actions":0,"used_actions":0,"wall_deadline":"2026-11-24T10:57:48.188156Z"},"caller_id":"01a20584-7efe-7a8a-b804-a9950d9599bf","context":{"model_pin":null,"object_version_ids":["11111111111111111111111111111111"],"revision":1,"route":"deterministic_core","solution_ref":null,"tool_digests":[],"validator_digests":[]},"effects":"read_selected_write_task","expires_at":"2026-11-24T10:57:48.188156Z","id":"01a2080e-0c9c-71bc-8e28-770c7e43d6ec","input_refs":[],"installation_id":"01a20584-7ef9-7a9d-816e-a1a0b94c5c4c","issued_at":"2026-11-23T10:57:48.188156Z","issuer_id":"01a20584-7ef9-735f-b3bf-5b4d8ea56220","max_argument_bytes":65536,"output_namespace":"task:01a2080e-0c9c-79b6-8421-06186f96c01a","owner_id":"01a20584-7ef9-735f-b3bf-5b4d8ea56220","parent_authorization_ref":{"id":"01a20584-7efe-7f70-a971-9d2a7bb06b5f","revision":1},"revision":1,"revoked":false,"root_task_id":"01a2080e-0c9c-79b6-8421-06186f96c01a"}');
CREATE TABLE holds(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
        evidence_digest TEXT NOT NULL, resolved INTEGER NOT NULL CHECK(resolved IN(0,1)), resolution_digest TEXT);
CREATE TABLE identity(installation TEXT NOT NULL, project TEXT NOT NULL, owner TEXT NOT NULL);
INSERT INTO "identity" VALUES('01a20584-7ef9-7a9d-816e-a1a0b94c5c4c','01a20584-7ef9-738b-aab4-3a79e2399d15','01a20584-7ef9-735f-b3bf-5b4d8ea56220');
CREATE TABLE messages(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), operation_key TEXT NOT NULL,
        request_digest TEXT NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)), UNIQUE(task_id,operation_key));
CREATE TABLE metadata(kind TEXT NOT NULL CHECK(kind IN ('model','policy','solution','tool','validator')),
        id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1), digest TEXT NOT NULL,
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(kind,id,revision));
CREATE TABLE metadata_current(kind TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(kind,id), FOREIGN KEY(kind,id,revision) REFERENCES metadata(kind,id,revision));
CREATE TABLE model_byte_refs(bundle TEXT NOT NULL,kind TEXT NOT NULL,reference TEXT NOT NULL,expires_at TEXT,PRIMARY KEY(bundle,kind,reference));
CREATE TABLE model_cache(sha256 TEXT PRIMARY KEY,bytes INTEGER NOT NULL,state TEXT NOT NULL);
CREATE TABLE model_catalog_current(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL REFERENCES model_catalogs(revision));
CREATE TABLE model_catalogs(revision INTEGER PRIMARY KEY,digest TEXT UNIQUE NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE model_download_commands(operation_id TEXT NOT NULL REFERENCES model_download_operations(id),id TEXT NOT NULL,digest TEXT NOT NULL,result TEXT NOT NULL,PRIMARY KEY(operation_id,id));
CREATE TABLE model_download_consents(plan_id TEXT PRIMARY KEY REFERENCES model_download_plans(id),digest TEXT NOT NULL,policy_revision INTEGER NOT NULL,body TEXT NOT NULL);
CREATE TABLE model_download_envelope(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL);
CREATE TABLE model_download_events(operation_id TEXT NOT NULL REFERENCES model_download_operations(id),revision INTEGER NOT NULL,body TEXT NOT NULL,PRIMARY KEY(operation_id,revision));
CREATE TABLE model_download_operations(id TEXT PRIMARY KEY,digest TEXT NOT NULL,plan_id TEXT NOT NULL REFERENCES model_download_plans(id),state TEXT NOT NULL,revision INTEGER NOT NULL,reason TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE model_download_plans(id TEXT PRIMARY KEY,digest TEXT UNIQUE NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE model_download_policy(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL,configuration TEXT NOT NULL,network_limit INTEGER NOT NULL,network_debited INTEGER NOT NULL DEFAULT 0,network_observed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE model_file_commands(id TEXT PRIMARY KEY,digest TEXT NOT NULL,result TEXT NOT NULL);
CREATE TABLE model_file_tombstones(bundle TEXT PRIMARY KEY,metadata TEXT NOT NULL,deleted_at TEXT NOT NULL);
CREATE TABLE model_http_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,sha256 TEXT NOT NULL,body TEXT NOT NULL);
CREATE TABLE model_installations(id TEXT PRIMARY KEY,bundle TEXT NOT NULL,model_id TEXT NOT NULL,model_revision INTEGER NOT NULL,metadata TEXT NOT NULL,technical TEXT NOT NULL,state TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(model_id,model_revision));
CREATE TABLE model_interests(operation_id TEXT NOT NULL REFERENCES model_download_operations(id),sha256 TEXT NOT NULL REFERENCES model_transfers(sha256),active INTEGER NOT NULL CHECK(active IN(0,1)),PRIMARY KEY(operation_id,sha256));
CREATE TABLE model_network_debits(id TEXT PRIMARY KEY,sha256 TEXT NOT NULL REFERENCES model_transfers(sha256),allowance INTEGER NOT NULL,observed INTEGER);
CREATE TABLE model_publications(operation_id TEXT PRIMARY KEY REFERENCES model_download_operations(id),io_key TEXT NOT NULL);
CREATE TABLE model_quality09(id TEXT PRIMARY KEY,tuple_digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE model_technical(id TEXT NOT NULL,revision INTEGER NOT NULL,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),derivation TEXT UNIQUE,PRIMARY KEY(id,revision));
CREATE TABLE model_transfer_attempt_grants(sha256 TEXT PRIMARY KEY,plan_id TEXT NOT NULL REFERENCES model_download_plans(id),digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE model_transfers(sha256 TEXT PRIMARY KEY,bytes INTEGER NOT NULL,source_digest TEXT NOT NULL,file TEXT NOT NULL,state TEXT NOT NULL,offset INTEGER NOT NULL DEFAULT 0,validator TEXT,network_limit INTEGER NOT NULL,network_debited INTEGER NOT NULL DEFAULT 0,network_observed INTEGER NOT NULL DEFAULT 0,attempts INTEGER NOT NULL DEFAULT 0,reason TEXT NOT NULL,io_key TEXT);
CREATE TABLE occurrences(schedule_id TEXT NOT NULL REFERENCES schedules(id), nominal INTEGER NOT NULL,
        payload_revision INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN('materialized','accepted','suppressed')),
        task_id TEXT REFERENCES tasks(id), reason TEXT NOT NULL,
        PRIMARY KEY(schedule_id,nominal),
        FOREIGN KEY(schedule_id,payload_revision) REFERENCES schedule_versions(id,revision),
        CHECK((state='accepted' AND task_id IS NOT NULL) OR (state!='accepted' AND task_id IS NULL)));
INSERT INTO "occurrences" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf',1793606400,1,'materialized',NULL,'prepared');
CREATE TABLE operation_events(caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL,
        revision INTEGER NOT NULL, status TEXT NOT NULL, commit_id TEXT NOT NULL, reason TEXT,
        PRIMARY KEY(caller,operation,key,revision),
        FOREIGN KEY(caller,operation,key) REFERENCES operations(caller,operation,key));
INSERT INTO "operation_events" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf','manual_run','01a2080e-0c98-791a-ba84-6fa90e5aebf7',1,'pending','01a2080e-0c9a-7ebf-8c1e-c52719e68bd7',NULL);
INSERT INTO "operation_events" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf','manual_run','01a2080e-0c98-791a-ba84-6fa90e5aebf7',2,'accepted','01a2080e-0c9d-7be0-86e0-cf271482a9ef',NULL);
CREATE TABLE operations(
        caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','registration_refused','rejected','accepted')),
        revision INTEGER NOT NULL CHECK(revision>=1), observation TEXT NOT NULL CHECK(observation IN('known','unknown')),
        snapshot TEXT CHECK(snapshot IS NULL OR json_valid(snapshot)), source_schedule TEXT REFERENCES schedules(id),
        source_revision INTEGER, reason TEXT, commit_id TEXT NOT NULL, task_id TEXT REFERENCES tasks(id),
        PRIMARY KEY(caller,operation,key),
        CHECK((status='accepted' AND task_id IS NOT NULL) OR (status!='accepted' AND task_id IS NULL)));
INSERT INTO "operations" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf','manual_run','01a2080e-0c98-791a-ba84-6fa90e5aebf7','76cfdc36c2942a2469ecf30ccf5ffa49766373828cde78cd6643bcec8bb9e1b2','accepted',2,'known','{"authorization_template_ref":{"id":"01a20584-7efe-7f70-a971-9d2a7bb06b5f","revision":1},"budget_limits":{"max_actions":12,"max_active_ms":600000,"max_tokens":8192,"wall_seconds":86400},"context":{"model_pin":null,"object_version_ids":["11111111111111111111111111111111"],"revision":1,"route":"deterministic_core","solution_ref":null,"tool_digests":[],"validator_digests":[]},"draft_id":"01a20584-7efe-79f6-9326-578f6d764ea1","draft_revision":1,"payload":{"input_refs":[],"kind":"freeform","text":"Синтетический запрос\nбез нормализации ё"},"scope":{"effects":"read_selected_write_task","input_refs":[],"output_policy":"new_task_owned","tool_digests":[]},"summary_digest":"6729a83d7076e5c6b46bff5a4ff32d36b8a99f6c4c044aba5cc1a8caf95dd71c"}','01a20584-7efe-7a8a-b804-a9950d9599bf',1,NULL,'01a2080e-0c9d-7be0-86e0-cf271482a9ef','01a2080e-0c9c-79b6-8421-06186f96c01a');
CREATE TABLE outbox(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), action_key TEXT NOT NULL,
        payload TEXT NOT NULL CHECK(json_valid(payload)), state TEXT NOT NULL CHECK(state IN('pending','acked','suppressed')),
        UNIQUE(task_id,action_key));
INSERT INTO "outbox" VALUES('01a2080e-0c9d-7b9b-96cd-7cafd8c1d6a5','01a2080e-0c9c-79b6-8421-06186f96c01a','01a2080e-0c98-791a-ba84-6fa90e5aebf7','{"context_digest":"0ee531fc060b1d6ec7aaff9323e8c593e5cfe98ad5fafe09dc1640ebe32498f1","grant_id":"01a2080e-0c9c-71bc-8e28-770c7e43d6ec","kind":"admission_plan"}','pending');
CREATE TABLE pending_intents(caller TEXT NOT NULL, operation TEXT NOT NULL, key TEXT NOT NULL,
        PRIMARY KEY(caller,operation), FOREIGN KEY(caller,operation,key) REFERENCES correlations(caller,operation,key));
INSERT INTO "pending_intents" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf','manual_run','01a2080e-0c98-791a-ba84-6fa90e5aebf7');
CREATE TABLE policy09_heads(scope TEXT PRIMARY KEY,id TEXT NOT NULL,revision INTEGER NOT NULL);
CREATE TABLE policy09_revocations(id TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(id,revision));
CREATE TABLE questions(id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL,
        text TEXT NOT NULL, answered INTEGER NOT NULL DEFAULT 0 CHECK(answered IN(0,1)), lifecycle TEXT NOT NULL DEFAULT 'open' CHECK(lifecycle IN('open','answered','retired')), retired_event_seq INTEGER);
CREATE TABLE runtime07_events(id TEXT NOT NULL REFERENCES runtime07_operations(id),seq INTEGER NOT NULL,body TEXT NOT NULL,PRIMARY KEY(id,seq));
CREATE TABLE runtime07_evidence(tuple_digest TEXT PRIMARY KEY,body TEXT NOT NULL);
CREATE TABLE runtime07_operations(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL,state TEXT NOT NULL,revision INTEGER NOT NULL,reason TEXT NOT NULL,generation INTEGER NOT NULL,lease TEXT,result TEXT,created_at TEXT NOT NULL);
CREATE TABLE runtime07_plans(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL);
CREATE TABLE runtime07_slot(id INTEGER PRIMARY KEY CHECK(id=1),generation INTEGER NOT NULL,operation_id TEXT);
INSERT INTO "runtime07_slot" VALUES(1,0,NULL);
CREATE TABLE schedule_versions(id TEXT NOT NULL REFERENCES schedules(id), revision INTEGER NOT NULL,
        body TEXT NOT NULL CHECK(json_valid(body)), PRIMARY KEY(id,revision));
INSERT INTO "schedule_versions" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf',1,'{"authorization_template_ref":{"id":"01a20584-7efe-7f70-a971-9d2a7bb06b5f","revision":1},"calendar":{"dst_fold":"first_once","dst_missing":"skip","end":{"kind":"never"},"kind":"daily","lateness_seconds":300,"local_time":"10:00","start_date":"2026-11-01","timezone":"Europe/Athens"},"context":{"model_pin":null,"object_version_ids":["11111111111111111111111111111111"],"revision":1,"route":"deterministic_core","solution_ref":null,"tool_digests":[],"validator_digests":[]},"fence_epoch":0,"id":"01a20584-7efe-7a8a-b804-a9950d9599bf","last_nominal_utc":null,"paused":false,"payload":{"input_refs":[],"kind":"freeform","text":"Синтетический запрос\nбез нормализации ё"},"processed_nominal_count":0,"revision":1}');
CREATE TABLE schedules(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, paused INTEGER NOT NULL CHECK(paused IN(0,1)),
        fence INTEGER NOT NULL CHECK(fence>=0), deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN(0,1)));
INSERT INTO "schedules" VALUES('01a20584-7efe-7a8a-b804-a9950d9599bf',1,0,0,0);
CREATE TABLE task08_actions(task_id TEXT NOT NULL REFERENCES tasks(id),ordinal INTEGER NOT NULL,action_key TEXT NOT NULL UNIQUE,phase TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),result TEXT,retained_bytes INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(task_id,ordinal),FOREIGN KEY(task_id,action_key) REFERENCES action_ledger(task_id,action_key));
CREATE TABLE task08_attachment_names(artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id),name TEXT NOT NULL);
CREATE TABLE task08_builtins(key TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TABLE task08_previews(draft_id TEXT NOT NULL,draft_revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(draft_id,draft_revision));
CREATE TABLE task08_work(task_id TEXT PRIMARY KEY REFERENCES tasks(id),plan TEXT NOT NULL CHECK(json_valid(plan)),arguments TEXT,result TEXT,started INTEGER NOT NULL DEFAULT 0,resolved_input TEXT);
CREATE TABLE task_events(task_id TEXT NOT NULL REFERENCES tasks(id), seq INTEGER NOT NULL,
        kind TEXT NOT NULL, body TEXT NOT NULL CHECK(json_valid(body)), created_at TEXT NOT NULL,
        PRIMARY KEY(task_id,seq));
INSERT INTO "task_events" VALUES('01a2080e-0c9c-79b6-8421-06186f96c01a',1,'accepted','{"operation_key":"01a2080e-0c98-791a-ba84-6fa90e5aebf7","request_digest":"76cfdc36c2942a2469ecf30ccf5ffa49766373828cde78cd6643bcec8bb9e1b2"}','2026-11-23T10:57:48.188336Z');
INSERT INTO "task_events" VALUES('01a2080e-0c9c-79b6-8421-06186f96c01a',2,'action_reserved','{"action_key":"01a2080e-0c98-791a-ba84-6fa90e5aebf7"}','2026-11-23T10:57:48.189180Z');
CREATE TABLE tasks(
        id TEXT PRIMARY KEY, revision INTEGER NOT NULL CHECK(revision>=1), seq INTEGER NOT NULL CHECK(seq>=1),
        original_request TEXT NOT NULL, snapshot TEXT NOT NULL CHECK(json_valid(snapshot)),
        criteria TEXT NOT NULL CHECK(json_valid(criteria)), context_digest TEXT NOT NULL REFERENCES contexts(digest),
        state TEXT NOT NULL CHECK(state IN ('queued','waiting_resources','running','awaiting_input','cancel_requested',
        'needs_review','succeeded','failed','cancelled','expired')), phase TEXT NOT NULL, reason TEXT NOT NULL,
        budget TEXT NOT NULL CHECK(json_valid(budget)), created_at TEXT NOT NULL);
INSERT INTO "tasks" VALUES('01a2080e-0c9c-79b6-8421-06186f96c01a',2,2,'Синтетический запрос
без нормализации ё','{"authorization_template_ref":{"id":"01a20584-7efe-7f70-a971-9d2a7bb06b5f","revision":1},"budget_limits":{"max_actions":12,"max_active_ms":600000,"max_tokens":8192,"wall_seconds":86400},"context":{"model_pin":null,"object_version_ids":["11111111111111111111111111111111"],"revision":1,"route":"deterministic_core","solution_ref":null,"tool_digests":[],"validator_digests":[]},"draft_id":"01a20584-7efe-79f6-9326-578f6d764ea1","draft_revision":1,"payload":{"input_refs":[],"kind":"freeform","text":"Синтетический запрос\nбез нормализации ё"},"scope":{"effects":"read_selected_write_task","input_refs":[],"output_policy":"new_task_owned","tool_digests":[]},"summary_digest":"6729a83d7076e5c6b46bff5a4ff32d36b8a99f6c4c044aba5cc1a8caf95dd71c"}','[]','0ee531fc060b1d6ec7aaff9323e8c593e5cfe98ad5fafe09dc1640ebe32498f1','queued','admission','accepted','{"active_ms":0,"charged_tokens":0,"max_actions":12,"max_active_ms":600000,"max_tokens":8192,"reserved_actions":1,"used_actions":0,"wall_deadline":"2026-11-24T10:57:48.188156Z"}','2026-11-23T10:57:48.188291Z');
CREATE TABLE tool_permissions(profile_digest TEXT PRIMARY KEY REFERENCES trusted_profiles(digest),
        revision INTEGER NOT NULL, revoked INTEGER NOT NULL CHECK(revoked IN(0,1)), expires_at TEXT NOT NULL);
CREATE TABLE trusted_profiles(digest TEXT PRIMARY KEY, body TEXT NOT NULL CHECK(json_valid(body)));
CREATE TRIGGER task_identity_immutable BEFORE UPDATE ON tasks
        WHEN NEW.id!=OLD.id OR NEW.original_request!=OLD.original_request OR NEW.snapshot!=OLD.snapshot
        OR NEW.criteria!=OLD.criteria OR NEW.created_at!=OLD.created_at
        BEGIN SELECT RAISE(ABORT,'immutable task'); END;
CREATE TRIGGER terminal_task_immutable BEFORE UPDATE ON tasks
        WHEN OLD.state IN('succeeded','failed','cancelled','expired')
        BEGIN SELECT RAISE(ABORT,'terminal task'); END;
CREATE TRIGGER operation_identity_immutable BEFORE UPDATE ON operations
        WHEN NEW.caller!=OLD.caller OR NEW.operation!=OLD.operation OR NEW.key!=OLD.key OR NEW.digest!=OLD.digest
        OR (OLD.snapshot IS NOT NULL AND NEW.snapshot IS NOT NULL AND NEW.snapshot!=OLD.snapshot)
        OR (OLD.status!='pending' AND (NEW.status!=OLD.status OR NEW.task_id IS NOT OLD.task_id
        OR NEW.reason IS NOT OLD.reason OR NEW.commit_id!=OLD.commit_id OR NEW.revision!=OLD.revision))
        BEGIN SELECT RAISE(ABORT,'immutable outcome'); END;
CREATE TRIGGER keep_dedupe BEFORE DELETE ON operations BEGIN SELECT RAISE(ABORT,'dedupe tombstone'); END;
CREATE TRIGGER immutable_draft_versions_UPDATE BEFORE UPDATE ON draft_versions BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_draft_versions_DELETE BEFORE DELETE ON draft_versions BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_contexts_UPDATE BEFORE UPDATE ON contexts BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_contexts_DELETE BEFORE DELETE ON contexts BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_task_events_UPDATE BEFORE UPDATE ON task_events BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_task_events_DELETE BEFORE DELETE ON task_events BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_metadata_UPDATE BEFORE UPDATE ON metadata BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_metadata_DELETE BEFORE DELETE ON metadata BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_authorizations_UPDATE BEFORE UPDATE ON authorizations BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_authorizations_DELETE BEFORE DELETE ON authorizations BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_schedule_versions_UPDATE BEFORE UPDATE ON schedule_versions BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_schedule_versions_DELETE BEFORE DELETE ON schedule_versions BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_operation_events_UPDATE BEFORE UPDATE ON operation_events BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_operation_events_DELETE BEFORE DELETE ON operation_events BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_correlations_UPDATE BEFORE UPDATE ON correlations BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE TRIGGER immutable_correlations_DELETE BEFORE DELETE ON correlations BEGIN SELECT RAISE(ABORT,'immutable history'); END;
CREATE UNIQUE INDEX one_open_question ON questions(task_id) WHERE lifecycle='open';
CREATE TRIGGER question_history BEFORE UPDATE ON questions
        WHEN NEW.id!=OLD.id OR NEW.task_id!=OLD.task_id OR NEW.revision!=OLD.revision OR NEW.text!=OLD.text
        OR OLD.lifecycle!='open'
        BEGIN SELECT RAISE(ABORT,'immutable question history'); END;
CREATE TRIGGER keep_question BEFORE DELETE ON questions BEGIN SELECT RAISE(ABORT,'question history'); END;
CREATE TRIGGER question_lifecycle_INSERT BEFORE INSERT ON questions
        WHEN ((NEW.lifecycle='answered') != (NEW.answered=1))
        OR ((NEW.lifecycle='retired') != (NEW.retired_event_seq IS NOT NULL))
        OR (NEW.lifecycle='retired' AND NOT EXISTS(
            SELECT 1 FROM task_events e, json_each(e.body,'$.retired_questions') q
            WHERE e.task_id=NEW.task_id AND e.seq=NEW.retired_event_seq
            AND json_extract(q.value,'$.id')=NEW.id AND json_extract(q.value,'$.revision')=NEW.revision))
        BEGIN SELECT RAISE(ABORT,'invalid question lifecycle'); END;
CREATE TRIGGER question_lifecycle_UPDATE BEFORE UPDATE ON questions
        WHEN ((NEW.lifecycle='answered') != (NEW.answered=1))
        OR ((NEW.lifecycle='retired') != (NEW.retired_event_seq IS NOT NULL))
        OR (NEW.lifecycle='retired' AND NOT EXISTS(
            SELECT 1 FROM task_events e, json_each(e.body,'$.retired_questions') q
            WHERE e.task_id=NEW.task_id AND e.seq=NEW.retired_event_seq
            AND json_extract(q.value,'$.id')=NEW.id AND json_extract(q.value,'$.revision')=NEW.revision))
        BEGIN SELECT RAISE(ABORT,'invalid question lifecycle'); END;
CREATE UNIQUE INDEX trusted_profile_tool ON trusted_profiles(json_extract(body,'$.tool_digest'));
CREATE TRIGGER dispatch_identity_immutable BEFORE UPDATE ON dispatches
        WHEN NEW.attempt_id!=OLD.attempt_id OR NEW.task_id!=OLD.task_id OR NEW.action_key!=OLD.action_key
        OR NEW.epoch!=OLD.epoch OR NEW.profile_digest!=OLD.profile_digest OR NEW.document!=OLD.document
        OR NEW.digest!=OLD.digest OR (OLD.run_id IS NOT NULL AND NEW.run_id IS NOT OLD.run_id)
        OR (OLD.result IS NOT NULL AND NEW.result IS NOT OLD.result)
        BEGIN SELECT RAISE(ABORT,'immutable dispatch'); END;
CREATE TRIGGER keep_dispatch BEFORE DELETE ON dispatches BEGIN SELECT RAISE(ABORT,'dispatch tombstone'); END;
CREATE TRIGGER immutable_trusted_profiles_UPDATE BEFORE UPDATE ON trusted_profiles BEGIN SELECT RAISE(ABORT,'immutable profile'); END;
CREATE TRIGGER immutable_trusted_profiles_DELETE BEFORE DELETE ON trusted_profiles BEGIN SELECT RAISE(ABORT,'immutable profile'); END;
CREATE TRIGGER immutable_model_catalogs_UPDATE BEFORE UPDATE ON model_catalogs BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_catalogs_DELETE BEFORE DELETE ON model_catalogs BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_technical_UPDATE BEFORE UPDATE ON model_technical BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_technical_DELETE BEFORE DELETE ON model_technical BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_download_plans_UPDATE BEFORE UPDATE ON model_download_plans BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_download_plans_DELETE BEFORE DELETE ON model_download_plans BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_download_commands_UPDATE BEFORE UPDATE ON model_download_commands BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_download_commands_DELETE BEFORE DELETE ON model_download_commands BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_download_events_UPDATE BEFORE UPDATE ON model_download_events BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_download_events_DELETE BEFORE DELETE ON model_download_events BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_file_commands_UPDATE BEFORE UPDATE ON model_file_commands BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_model_file_commands_DELETE BEFORE DELETE ON model_file_commands BEGIN SELECT RAISE(ABORT,'immutable model history'); END;
CREATE TRIGGER immutable_runtime07_plans_UPDATE BEFORE UPDATE ON runtime07_plans BEGIN SELECT RAISE(ABORT,'immutable runtime history'); END;
CREATE TRIGGER immutable_runtime07_plans_DELETE BEFORE DELETE ON runtime07_plans BEGIN SELECT RAISE(ABORT,'immutable runtime history'); END;
CREATE TRIGGER immutable_runtime07_evidence_UPDATE BEFORE UPDATE ON runtime07_evidence BEGIN SELECT RAISE(ABORT,'immutable runtime history'); END;
CREATE TRIGGER immutable_runtime07_evidence_DELETE BEFORE DELETE ON runtime07_evidence BEGIN SELECT RAISE(ABORT,'immutable runtime history'); END;
CREATE TRIGGER immutable_runtime07_events_UPDATE BEFORE UPDATE ON runtime07_events BEGIN SELECT RAISE(ABORT,'immutable runtime history'); END;
CREATE TRIGGER immutable_runtime07_events_DELETE BEFORE DELETE ON runtime07_events BEGIN SELECT RAISE(ABORT,'immutable runtime history'); END;
CREATE TRIGGER runtime07_identity BEFORE UPDATE OF id,digest,body,generation,created_at ON runtime07_operations BEGIN SELECT RAISE(ABORT,'immutable runtime command'); END;
CREATE TRIGGER immutable_model_download_envelope_UPDATE BEFORE UPDATE ON model_download_envelope BEGIN SELECT RAISE(ABORT,'immutable download consent'); END;
CREATE TRIGGER immutable_model_download_envelope_DELETE BEFORE DELETE ON model_download_envelope BEGIN SELECT RAISE(ABORT,'immutable download consent'); END;
CREATE TRIGGER immutable_model_download_consents_UPDATE BEFORE UPDATE ON model_download_consents BEGIN SELECT RAISE(ABORT,'immutable download consent'); END;
CREATE TRIGGER immutable_model_download_consents_DELETE BEFORE DELETE ON model_download_consents BEGIN SELECT RAISE(ABORT,'immutable download consent'); END;
CREATE TRIGGER immutable_model_http_events_UPDATE BEFORE UPDATE ON model_http_events BEGIN SELECT RAISE(ABORT,'immutable download consent'); END;
CREATE TRIGGER immutable_model_http_events_DELETE BEFORE DELETE ON model_http_events BEGIN SELECT RAISE(ABORT,'immutable download consent'); END;
CREATE TRIGGER immutable_attempt_grant_update BEFORE UPDATE ON model_transfer_attempt_grants BEGIN SELECT RAISE(ABORT,'immutable attempt grant'); END;
CREATE TRIGGER immutable_attempt_grant_delete BEFORE DELETE ON model_transfer_attempt_grants BEGIN SELECT RAISE(ABORT,'immutable attempt grant'); END;
CREATE TRIGGER task08_plan_immutable BEFORE UPDATE OF task_id,plan ON task08_work BEGIN SELECT RAISE(ABORT,'immutable Task08 plan'); END;
CREATE TRIGGER task08_action_identity BEFORE UPDATE OF task_id,ordinal,action_key,phase,kind,body ON task08_actions BEGIN SELECT RAISE(ABORT,'immutable Task08 action'); END;
CREATE TRIGGER task08_action_delete BEFORE DELETE ON task08_actions BEGIN SELECT RAISE(ABORT,'immutable Task08 action'); END;
CREATE TRIGGER immutable_task08_builtins_UPDATE BEFORE UPDATE ON task08_builtins BEGIN SELECT RAISE(ABORT,'immutable08 history'); END;
CREATE TRIGGER immutable_task08_builtins_DELETE BEFORE DELETE ON task08_builtins BEGIN SELECT RAISE(ABORT,'immutable08 history'); END;
CREATE TRIGGER immutable_task08_previews_UPDATE BEFORE UPDATE ON task08_previews BEGIN SELECT RAISE(ABORT,'immutable08 history'); END;
CREATE TRIGGER immutable_task08_previews_DELETE BEFORE DELETE ON task08_previews BEGIN SELECT RAISE(ABORT,'immutable08 history'); END;
CREATE TRIGGER immutable_policy09_revocations_UPDATE BEFORE UPDATE ON policy09_revocations BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_policy09_revocations_DELETE BEFORE DELETE ON policy09_revocations BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_commands_UPDATE BEFORE UPDATE ON context09_commands BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_commands_DELETE BEFORE DELETE ON context09_commands BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_components_UPDATE BEFORE UPDATE ON context09_components BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_components_DELETE BEFORE DELETE ON context09_components BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_corpora_UPDATE BEFORE UPDATE ON context09_corpora BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_corpora_DELETE BEFORE DELETE ON context09_corpora BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_plans_UPDATE BEFORE UPDATE ON context09_plans BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_plans_DELETE BEFORE DELETE ON context09_plans BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_task_plans_UPDATE BEFORE UPDATE ON context09_task_plans BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_task_plans_DELETE BEFORE DELETE ON context09_task_plans BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_views_UPDATE BEFORE UPDATE ON context09_views BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_context09_views_DELETE BEFORE DELETE ON context09_views BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_model_quality09_UPDATE BEFORE UPDATE ON model_quality09 BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER immutable_model_quality09_DELETE BEFORE DELETE ON model_quality09 BEGIN SELECT RAISE(ABORT,'immutable09 evidence'); END;
CREATE TRIGGER source09_identity BEFORE UPDATE ON context09_sources WHEN NEW.id!=OLD.id OR NEW.revision!=OLD.revision OR NEW.project_id!=OLD.project_id OR NEW.body!=OLD.body OR NEW.revoked<OLD.revoked BEGIN SELECT RAISE(ABORT,'immutable09 source'); END;
CREATE TRIGGER context09_history_update BEFORE UPDATE ON context09_network_history BEGIN SELECT RAISE(ABORT,'immutable network history'); END;
CREATE TRIGGER context09_history_delete BEFORE DELETE ON context09_network_history BEGIN SELECT RAISE(ABORT,'immutable network history'); END;
DELETE FROM "sqlite_sequence";
COMMIT;
PRAGMA user_version=10;
