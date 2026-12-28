"""A warm catalogue must survive draft writes without caching authorization."""
import sqlite3
from contextlib import closing
from unittest.mock import patch
import pytest
from .test_local_python import python_service, source
from spl.personal.validation import new_id


def test_drafts_page_boundaries_and_other_writer(python_service):
    p=python_service
    service=p.service
    search=service.search
    def find():
        return search.search("method0",scope="functions")["results"]
    with patch.object(search,"_build",wraps=search._build) as builds, patch.object(
            p.functions,"search_versions",wraps=p.functions.search_versions) as batches:
        for i in range(201):
            saved=p.save(source(name="method"+str(i),source=f"def method{i}(n: int) -> int:\n    return n"))
            p.approve(saved["id"],dict(operation_id=new_id(),source_digest=saved["source_digest"]))
            if i==0:first=saved
            if i<198:continue
            expected=find()
            assert expected[0]["title"]=="method0"
            before=(builds.call_count,batches.call_count)
            for rev in range(2):
                service.scheduler.input(f"draft-{i}",dict(expected_revision=rev,text=str(rev)))
                assert find()==expected
            assert before==(builds.call_count,batches.call_count)
            search.invalidate()
            assert find()==expected
            assert builds.call_count>before[0] and batches.call_count>before[1]
        with pytest.raises(RuntimeError),service.store.transaction() as c:
            c.execute("DELETE FROM input10")
            raise RuntimeError("abort")
        assert find()==expected
        with closing(sqlite3.connect(service.store.db_path)) as other,other:
            other.execute("UPDATE function_versions SET body=json_set(body,'$.state','deleted') WHERE id=?",(first['id'],))
        assert all(row["title"]!="method0" for row in find())


def test_invalidation_during_build_is_not_lost(python_service,monkeypatch):
    search=python_service.service.search
    build=search._build
    built=[]
    def delayed():
        built.append(build())
        if len(built)==1:search.invalidate()
        return built[-1]
    monkeypatch.setattr(search,"_build",delayed)
    assert search._index() is built[1][0]
    assert not search.dirty


def test_projection_reuse_after_unrelated_history(python_service,monkeypatch):
    p=python_service
    s=p.service
    f=p.save(source(name="ledger"))
    p.approve(f['id'],dict(operation_id=new_id(),source_digest=f['source_digest']))
    monkeypatch.setattr(s.local_ai,'model',lambda _:dict(state='ready'))
    def query():
        return s.search.search("ledger",scope="functions")["results"]
    with patch.object(p.functions,"_materialize",wraps=p.functions._materialize) as parse:
        first=query()
        assert first and parse.call_count
        count=parse.call_count
        entity=s.chats.create(dict(backend='local',model='qwen3.5-4b'))['id']
        assert query()==first
        s.chats.delete(entity,dict(confirm=True))
        assert query()==first and parse.call_count==count
        p.functions._search_projection.clear()
        s.search.invalidate()
        assert query()==first and parse.call_count>count
