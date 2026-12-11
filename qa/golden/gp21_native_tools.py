#!/usr/bin/env python3
from support import Personal, main, APIError
from model_support import prepare, chat

TOOL = {
    "type": "function",
    "function": {
        "name": "add",
        "description": "Add two integers.",
        "parameters": {
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["a", "b"],
            "additionalProperties": False,
        },
    },
}


def check():
    with Personal() as app:
        prepare(app)
        result = chat(
            app,
            messages=[
                {"role": "system", "content": "Use the add tool. /no_think"},
                {"role": "user", "content": "Add 17 and 25 using add."},
            ],
            tools=[TOOL],
            max_tokens=512,
        )
        assert result["tool_calls"] and result["tool_calls"][0]["name"] == "add", result
        assert result["tool_calls"][0]["arguments"] == {"a": 17, "b": 25}, result
        for call, code in [
            ({"name": "add", "arguments": {"a": "bad", "b": 1}}, "tool_arguments_invalid"),
            ({"name": "shell", "arguments": {}}, "tool_unknown"),
        ]:
            try:
                app.request("/local-ai/tools/validate", {"tools": [TOOL], "call": call})
            except APIError as exc:
                assert exc.value["error"]["code"] == code, exc.value
            else:
                raise AssertionError("Invalid native tool accepted")


if __name__ == "__main__":
    main(21, check)
