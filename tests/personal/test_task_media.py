import hashlib
import io
import sqlite3
import time
import wave
import pytest
from spl.personal.media import MediaStore,inspect_header
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from spl.personal import PersonalStore


def wav():
    out=io.BytesIO()
    with wave.open(out,'wb') as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes(b'\0\0'*16000)
    return out.getvalue()


def uploaded(media,raw=None,scope=('owner','owner')):
    raw=wav() if raw is None else raw
    job=media.start({'operation_id':new_id(),'filename':'audio.wav','bytes':len(raw)},scope)
    return media.finish(media.chunk(job['id'],raw,0,hashlib.sha256(raw).hexdigest(),scope)['id'],hashlib.sha256(raw).hexdigest(),scope)


def test_explicit_media_grants_keep_the_exact_filename_across_scopes_and_restart(store):
    media=MediaStore(store)
    raw=wav()
    def named(filename,scope):
        job=media.start({'operation_id':new_id(),'filename':filename,'bytes':len(raw)},scope)
        media.chunk(job['id'],raw,0,hashlib.sha256(raw).hexdigest(),scope)
        return media.finish(job['id'],hashlib.sha256(raw).hexdigest(),scope)['media_ref']
    try:
        original=named('Meeting notes.wav',('owner','one'))
        unrelated=named('Private other name.wav',('owner','two'))
        preset=media.bind({'audio':original},('owner','one'),('preset','saved'),preserve_filename=True)['audio']
        with store.transaction() as conn:
            task=media.bind({'nested':[preset,preset]},('preset','saved'),('task','running'),conn=conn,preserve_filename=True)['nested']
        assert task[0]==task[1]
        assert media.metadata(preset,('preset','saved'))['filename']=='Meeting notes.wav'
        assert media.metadata(task[0],('task','running'))['filename']=='Meeting notes.wav'
        other=media.grant(unrelated,('owner','two'),('task','other'),preserve_filename=True)['media_ref']
        assert media.metadata(other,('task','other'))['filename']=='Private other name.wav'
        private=media.grant(preset,('preset','saved'),('chat','other'))['media_ref']
        assert media.metadata(private,('chat','other'))['filename']=='Source media'
        with pytest.raises(PythonFailure) as error:media.metadata(task[0],('task','other'))
        assert error.value.code=='media_scope_denied'
        media.close();media=MediaStore(store)
        assert media.metadata(task[0],('task','running'))['filename']=='Meeting notes.wav'
    finally:media.close()


def test_media_filename_provenance_is_removed_with_collected_references(store):
    media=MediaStore(store)
    try:
        original=uploaded(media,scope=('owner','one'))['media_ref']
        granted=media.grant(original,('owner','one'),('task','done'),preserve_filename=True)['media_ref']
        assert media.metadata(granted,('task','done'))['filename']=='audio.wav'
        with store.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM experience WHERE id LIKE 'media-filename/%'").fetchone()[0]==1
        media.cleanup([('task','done')],execute=True,now=time.time()+31*86400)
        with store.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM experience WHERE id LIKE 'media-filename/%'").fetchone()[0]==0
    finally:media.close()


def test_legacy_media_reference_never_guesses_a_name_from_another_upload(store):
    media=MediaStore(store)
    try:
        original=uploaded(media,scope=('owner','other'))
        with store.transaction() as conn:
            legacy=media._new_ref(conn,original['sha256'],('preset','old'))
        assert media.metadata(legacy,('preset','old'))['filename']=='Source media'
        child=media.grant(legacy,('preset','old'),('task','new'),preserve_filename=True)['media_ref']
        assert media.metadata(child,('task','new'))['filename']=='Source media'
        with store.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM experience WHERE id LIKE 'media-filename/%'").fetchone()[0]==0
    finally:media.close()


def test_scope_dedupe_chunk_resume_and_safe_metadata(store):
    m=MediaStore(store);raw=wav();scope=('chat','one')
    try:
        j=m.start({'operation_id':new_id(),'filename':'audio.wav','bytes':len(raw)},scope)
        half=len(raw)//2;first=raw[:half]
        m.chunk(j['id'],first,0,hashlib.sha256(first).hexdigest(),scope)
        assert m.chunk(j['id'],first,0,hashlib.sha256(first).hexdigest(),scope)['offset']==half
        m.close();m=MediaStore(store)
        assert m.status(j['id'],scope)['offset']==half
        rest=raw[half:];m.chunk(j['id'],rest,half,hashlib.sha256(rest).hexdigest(),scope)
        obj=m.finish(j['id'],hashlib.sha256(raw).hexdigest(),scope)
        assert obj['media_type']=='audio/wav' and obj['duration_s']==1
        with m.opened(obj['media_ref'],scope) as (stream,meta):assert stream.read()==raw
        second=uploaded(m,scope=('chat','two'))
        assert second['sha256']==obj['sha256'] and second['media_ref']!=obj['media_ref'] and m.usage()['objects']==1
        with pytest.raises(PythonFailure) as error:m.resolve(obj['media_ref'],('chat','two'))
        assert error.value.code=='media_scope_denied'
        shared=m.grant(obj['media_ref'],scope,('task','one'))
        assert m.resolve(shared['media_ref'],('task','one'))['sha256']==obj['sha256']
    finally:m.close()


@pytest.mark.parametrize('raw',[b'<svg xmlns="x"/>',b'<html>secret</html>',b'unknown data'])
def test_rejects_active_or_unknown_formats_without_content_in_error(store,raw):
    m=MediaStore(store)
    try:
        with pytest.raises(PythonFailure) as error:uploaded(m,raw)
        assert error.value.code=='task_unsupported_input' and 'secret' not in error.value.public_message
        assert m.usage()['objects']==0
    finally:m.close()


def test_retention_never_collects_live_output_or_pinned_shared_input(store):
    m=MediaStore(store)
    try:
        obj=uploaded(m,scope=('task','done'))
        future=time.time()+31*86400
        assert m.cleanup([],now=future)['objects']==0
        assert m.cleanup([('task','done')],now=future)['objects']==1
        m.pin(obj['media_ref'],('task','done'))
        assert m.cleanup([('task','done')],now=future,execute=True)['objects']==0
        m.pin(obj['media_ref'],('task','done'),False)
        assert m.cleanup([('task','done')],now=future,execute=True)['objects']==1
        assert m.usage()['bytes']==0
    finally:m.close()


def test_generated_audio_can_exceed_preview_limit_and_survives_input_retention(store,tmp_path):
    m=MediaStore(store);path=tmp_path/'long-speech.wav'
    try:
        with wave.open(str(path),'wb') as out:
            out.setparams((1,2,16000,0,'NONE','not compressed'))
            for _ in range(18):out.writeframesraw(b'\0'*(1<<20))
        with pytest.raises(PythonFailure):m.ingest_prepared(path,('task','speech'))
        ref=m.ingest_output(path,('task','speech'))
        assert m.resolve(ref,('task','speech'))['bytes']==path.stat().st_size
        assert m.cleanup([('task','speech')],now=time.time()+366*86400)['objects']==0
        with pytest.raises(PythonFailure) as error:m.ingest_output(path,('owner','owner'))
        assert error.value.code=='media_scope_denied' and m.usage()['objects']==1
    finally:m.close()


def test_forward_27_migration_atomicity_and_history(tmp_path,ids):
    import json
    from spl.personal import migrations
    home=tmp_path/'old';home.mkdir(mode=0o700)
    database=home/'personal.sqlite3'
    history={
        'agent_runs':[(new_id(),json.dumps({'state':'succeeded','result':'Saved agent result\nСохранённый ответ'},ensure_ascii=False))],
        'chats':[(new_id(),json.dumps({'messages':[{'role':'assistant','text':'Saved chat\nИстория'}]},ensure_ascii=False))],
        'experience':[(new_id(),json.dumps({'input':'CSV\na,b\n1,2','revision':3},ensure_ascii=False))],
    }
    # Construct the actual historical schema, including its original SQL
    # constraints. Lowering the current version leaves later tables/triggers
    # behind and is not a version27 database.
    with sqlite3.connect(database) as c:
        c.execute('PRAGMA foreign_keys=ON')
        for statement in migrations.STATEMENTS:c.execute(statement)
        c.execute('INSERT INTO identity VALUES(?,?,?)',ids)
        for version in range(1,27):
            for statement in getattr(migrations,'UPGRADE_'+str(version)+'_TO_'+str(version+1)):c.execute(statement)
        for table,rows in history.items():c.executemany('INSERT INTO '+table+' VALUES(?,?)',rows)
        c.execute('PRAGMA user_version=27')
        original_schema=c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
    database.chmod(0o600)
    def fault(point):
        if point=='task_models_migration_before_version':raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError,match='interrupted'):PersonalStore(home,*ids,reserve_bytes=0,fault=fault)
    with sqlite3.connect(database) as c:
        assert c.execute('PRAGMA user_version').fetchone()[0]==27
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='media_objects'").fetchone()
        assert c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()==original_schema
        for table,rows in history.items():assert c.execute('SELECT id,body FROM '+table).fetchall()==rows
    with PersonalStore(home,*ids,reserve_bytes=0) as s:
        assert s.opened_schema_version==27
        assert s.health()['schema_version']==migrations.SCHEMA_VERSION
        assert s.health()['integrity_check']=='ok'
        for table,rows in history.items():assert [tuple(r) for r in s._conn.execute('SELECT id,body FROM '+table)]==rows
        assert s._conn.execute('SELECT count(*) FROM media_objects').fetchone()[0]==0


def test_startup_and_daily_retention_are_timers_and_preserve_active_and_pinned(store,monkeypatch):
    from types import SimpleNamespace
    import spl.personal.media as module
    timers=[];clock=[time.time()]
    class Timer:
        def __init__(self,interval,callback):self.interval=interval;self.callback=callback;self.cancelled=False;timers.append(self)
        def start(self):pass
        def cancel(self):self.cancelled=True
    monkeypatch.setattr(module,'Timer',Timer)
    monkeypatch.setattr(module.time,'time',lambda:clock[0])
    m=MediaStore(store)
    try:
        # Distinct PCM contents prevent deduplication from hiding active refs.
        old=uploaded(m);active=uploaded(m,wav()+b'active',('task','active'));pinned=uploaded(m,wav()+b'pinned');m.pin(pinned['media_ref'],('owner','owner'))
        clock[0]+=31*86400
        service=SimpleNamespace(_closing=False,local_ai=SimpleNamespace(qualifications=SimpleNamespace(jobs={})))
        with store.transaction() as conn:
            for table in ('python_tasks','agent_runs','chats'):conn.execute('CREATE TABLE IF NOT EXISTS '+table+'(id TEXT PRIMARY KEY,body TEXT NOT NULL)')
        m.start_retention(service)
        assert m.usage()['objects']==2 and timers[-1].interval==86400
        with pytest.raises(PythonFailure):m.resolve(old['media_ref'],('owner','owner'))
        assert m.resolve(active['media_ref'],('task','active')) and m.resolve(pinned['media_ref'],('owner','owner'))
        m.pin(pinned['media_ref'],('owner','owner'),False)
        clock[0]+=86400;timers[-1].callback()
        assert m.usage()['objects']==1 and len(timers)==2
    finally:m.close()
    assert timers[-1].cancelled


@pytest.mark.parametrize('table,prefix,revoked,expires',[
    ('function_mcp_connections','',True,86400),
    ('function_mcp_connections','',False,-1),
    ('model_api_connections','model-api:',True,86400),
    ('model_api_connections','model-api:',False,-1),
])
def test_connection_retention_waits_for_exact_task_end_and_pin(store,table,prefix,revoked,expires):
    from types import SimpleNamespace
    from spl.personal.database import encode
    m=MediaStore(store)
    m.retention_service=SimpleNamespace(local_ai=SimpleNamespace(qualifications=SimpleNamespace(jobs={})))
    try:
        connection=new_id();task=new_id();scope=('mcp',prefix+connection)
        obj=uploaded(m,scope=scope);bound=m.grant(obj['media_ref'],scope,('task',task))
        with store.transaction() as conn:
            for name in ('python_tasks','agent_runs','chats',table):conn.execute('CREATE TABLE IF NOT EXISTS '+name+'(id TEXT PRIMARY KEY,body TEXT NOT NULL)')
            conn.execute('INSERT INTO '+table+' VALUES(?,?)',(connection,encode({'revoked':False,'expires_at':time.time()+86400})))
            conn.execute('INSERT INTO task_model_runs VALUES(?,?,?)',(task,new_id(),encode({'end_confirmed':False})))
        assert scope not in m.terminal_scopes()
        with store.transaction() as conn:conn.execute('UPDATE '+table+' SET body=? WHERE id=?',(encode({'revoked':revoked,'expires_at':time.time()+expires}),connection))
        assert scope in m.terminal_scopes()
        future=time.time()+31*86400
        assert m.cleanup(m.terminal_scopes(),now=future)['objects']==0
        with store.transaction() as conn:conn.execute('UPDATE task_model_runs SET body=? WHERE id=?',(encode({'end_confirmed':True}),task))
        m.pin(bound['media_ref'],('task',task))
        assert m.cleanup(m.terminal_scopes(),now=future)['objects']==0
        m.pin(bound['media_ref'],('task',task),False)
        assert m.cleanup(m.terminal_scopes(),now=future,execute=True)['objects']==1
    finally:m.close()
