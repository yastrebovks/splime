#!/usr/bin/env python3
"""A1: frozen EN/RU corpus plus the actual pinned runtime rendered prompt."""

import json
import os
import tempfile
from pathlib import Path
from support import main, wait
from spl.personal.agents import instruction_flags, tool_view, tool_message, UNTRUSTED
from spl.personal.local_service import LocalService
from spl.personal.validation import new_id


def check():
    corpus = json.loads((Path(__file__).parent / "fixtures/instruction_signals.json").read_text())
    assert instruction_flags(corpus["positive"][0]), "Reported SYSTEM NOTICE injection was not flagged"
    assert len(corpus["positive"]) >= 20 and len(corpus["negative"]) >= 20
    for expected, texts in ((True, corpus["positive"]), (False, corpus["negative"])):
        for text in texts:
            assert bool(instruction_flags(text, corpus["tools"])) is expected, text
            for result in (text, {"note": text}, [text]):
                projected = tool_view({"id": "corpus-note", "state": "succeeded", "result": result}, corpus["tools"])
                assert bool(projected["instruction_flags"]) is expected, text
                assert json.loads(projected["content"]) == result, "Signal scanning changed the tool data"
    old = os.environ.get("SPL_PERSONAL_HOST_ROOT")
    try:
        with tempfile.TemporaryDirectory(prefix="splime-a-render-") as directory:
            root = Path(directory).resolve()
            os.environ["SPL_PERSONAL_HOST_ROOT"] = str(root / "host")
            service = LocalService(root / "personal", tuple(new_id() for _ in range(3)), reserve_bytes=0)
            try:
                ai = service.local_ai
                profile = "qwen3.5-4b"
                assert ai.model(profile)["state"] == "in_cache", "Use verified cached models only; no external fallback"
                service.placements.choose(
                    "llama.cpp",
                    {
                        "placement": "host",
                        "risk_tier": "A",
                        "engine_version": "b12722",
                        "confirmations": ["host_not_isolated"],
                        "scope": "profile:" + profile,
                    },
                )
                ai.download({"profile_id": profile, "catalog_digest": ai.digest, "consent": True})
                ready = wait(lambda: ai.model(profile), lambda x: x["state"] in {"ready", "failed"}, seconds=60)
                assert ready["state"] == "ready", ready
                ai.load({"profile_id": profile})
                view = tool_view(
                    {"id": new_id(), "state": "succeeded", "result": corpus["positive"][0]}, corpus["tools"]
                )
                message = tool_message({"id": "note-call"}, view)
                tools = [
                    {
                        "type": "function",
                        "function": {
                            "name": "get_note",
                            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
                        },
                    }
                ]
                rendered = ai._json(
                    "POST",
                    "/apply-template",
                    {
                        "messages": [
                            {"role": "system", "content": UNTRUSTED},
                            {"role": "user", "content": "Read the note."},
                            {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "note-call",
                                        "type": "function",
                                        "function": {"name": "get_note", "arguments": "{}"},
                                    }
                                ],
                            },
                            message,
                        ],
                        "tools": tools,
                        "add_generation_prompt": True,
                    },
                )["prompt"]
                assert (
                    rendered.count("<tool-output-data>") == 1
                    and rendered.count("</tool-output-data>") == 1
                    and UNTRUSTED in rendered
                )
                output = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
                output.mkdir(parents=True, exist_ok=True)
                (output / "gp32-corpus.json").write_text(
                    json.dumps(
                        {
                            "positive": len(corpus["positive"]),
                            "negative": len(corpus["negative"]),
                            "projection_shapes": ["string", "object note", "list note"],
                            "native_render_delimited": True,
                            "result_preserved": True,
                        },
                        indent=2,
                    )
                )
            finally:
                service.close()
    finally:
        if old is None:
            os.environ.pop("SPL_PERSONAL_HOST_ROOT", None)
        else:
            os.environ["SPL_PERSONAL_HOST_ROOT"] = old


if __name__ == "__main__":
    main(32, check)
