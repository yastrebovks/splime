"""Table metadata without decoding historical inputs, output or trace trees.

Full addressed task reads and the default public history API remain unchanged.
"""

from .database import decode

_REMOVED = (
    "result",
    "arguments",
    "input",
    "stdout",
    "stderr",
    "events",
    "trace",
    "messages",
    "snapshot",
    "steps",
    "chat_context",
    "prepared_speech_text",
    "stream_text",
    "page_previews",
    "input_media",
    "output_fragments",
    "continuation_results",
    "pinned",
    "calls",
    "model_calls",
    "answer",
    "error",
)
_COMPACT = "json_remove(body," + ",".join("'$." + key + "'" for key in _REMOVED) + ")"
_DENIED = "(SELECT count(*) FROM json_each(body,'$.trace') WHERE json_extract(value,'$.type')='approval_decision' AND json_extract(value,'$.decision')='deny')"
_EXECUTED = "(SELECT count(*) FROM json_each(body,'$.trace') WHERE json_extract(value,'$.type')='tool_result' AND json_extract(value,'$.tool_view.is_error')=0)"
_FAILED = "(SELECT count(*) FROM json_each(body,'$.trace') WHERE json_extract(value,'$.type')='tool_result' AND json_extract(value,'$.tool_view.is_error')=1)"
# Keep the business action outcome even when the large raw trace is omitted.
SQL_BODY = (
    "json_set("
    + _COMPACT
    + ",'$.model_pins',coalesce(json_extract(body,'$.snapshot.models'),json('[]')),'$.execution_kind',json_extract(body,'$.snapshot.config.kind'),'$.action_outcome',json_object('denied_calls',"
    + _DENIED
    + ",'completed_calls',"
    + _EXECUTED
    + ",'failed_calls',"
    + _FAILED
    + "))"
)


def rows(service, table, limit, where=""):
    # Only fixed internal table/query strings reach this helper.
    with service.store.transaction() as conn:
        return [
            decode(row[0])
            for row in conn.execute(f"SELECT {SQL_BODY} FROM {table} {where} ORDER BY rowid DESC LIMIT ?", (limit,))
        ]
