"""Name lookup, boolean connectors and profile-bound remote calls."""
from urllib.parse import urlsplit

import pytest
from spl.personal import outbound
from spl.personal.task_terms import label_match, parse
from .test_task_corrections import python_service, setup, register


@pytest.mark.parametrize("name", ["Plus", "Then", "Затем", "But", "далее"])
def test_bare_connector_is_a_searchable_identifier(python_service,monkeypatch,name):
    setup(python_service,monkeypatch)
    item=register(python_service,name,"def calculate(n: int) -> int:\n    return n + 1\n")
    assert item['name']==name and item['available']
    assert label_match(name.lower(),name)[0] > 0
    assert label_match("  "+name+"  ",name)[0] > 0
    assert label_match(name,"unrelated")[0]==0
    assert not any(parse(name).meaning)
    assert not python_service.list("tasks")


@pytest.mark.parametrize("connector", ["plus","then","затем","but","далее"])
def test_connector_between_operands_is_not_name_evidence(connector):
    query="revenue "+connector+" expenses"
    assert label_match(query,connector)[0]==0
    assert label_match(query,"revenue")[0]>0
    assert label_match(query,"expenses")[0]>0


def test_broken_profile_cannot_fall_back_to_direct_access(python_service,monkeypatch):
    store=python_service.service.store
    def broken(actual):
        assert actual is store
        raise OSError("unreadable settings")
    monkeypatch.setattr(outbound,"settings",broken)
    with pytest.raises(OSError,match="unreadable settings"):
        python_service.service.chats._connection({"base_url":"https://remote.invalid/v1"})
    with pytest.raises(OSError,match="unreadable settings"):
        outbound.connection(store,urlsplit("https://remote.invalid/mcp"),5)
