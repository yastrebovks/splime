import pytest
from spl.model_client import ModelClient, ModelGenerationError


def test_scoped_predispatch_refusal_ends_wait_without_a_status_poll():
    class Transport:
        def call(self, path, body=None):
            assert path == "/task-models/run"
            return {
                "id": "refused",
                "state": "failed",
                "request_end_confirmed": True,
                "error_code": "media_scope_denied",
                "error": "This reference belongs to another scope.",
            }

    with pytest.raises(ModelGenerationError) as error:
        ModelClient(transport=Transport()).transcribe("media:foreign")
    assert error.value.generation["error_code"] == "media_scope_denied"


def test_unknown_end_is_never_an_empty_success_or_an_automatic_retry():
    class Transport:
        def call(self, path, body=None):
            assert path == "/task-models/run"
            return {"id": "unknown", "state": "unknown", "end_confirmed": False, "result": None}

    handle = ModelClient(transport=Transport()).transcribe("media:owned", wait=False)
    with pytest.raises(ModelGenerationError):
        handle.result(timeout=1)
