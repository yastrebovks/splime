"""Bounded OpenAI audio/image and Jina/Cohere rerank transport."""

import asyncio
import base64
import time
from quart import Response, g, jsonify, request
from .validation import loads
from .model_api import error
from . import model_api_tasks as tasks


def fields(value, required, allowed):
    if type(value) is not dict or not required <= set(value) or set(value) - allowed:
        error("unsupported_parameter", "Provide the documented parameters; unsupported parameters are refused.")
    if not isinstance(value.get("model"), str):
        error("invalid_model", "Choose an explicit profile ID allowed for this task.")


def generate(value):
    fields(
        value,
        {"model", "prompt"},
        {"model", "prompt", "n", "size", "response_format", "seed", "steps", "guidance_scale", "negative_prompt"},
    )
    if value.get("response_format", "b64_json") != "b64_json":
        error("unsupported_parameter", "Use response_format=b64_json. Remote image URLs are not supported.")
    size = value.get("size", "512x512")
    if not isinstance(size, str):
        error("invalid_size", "Choose widthxheight, for example 512x512.")
    import re

    match = re.fullmatch(r"(\d{3,4})x(\d{3,4})", size)
    if not match:
        error("invalid_size", "Choose widthxheight, for example 512x512.")
    options = {"width": int(match[1]), "height": int(match[2]), "count": value.get("n", 1)}
    options.update(
        {
            name: value[key]
            for key, name in [("seed", "seed"), ("steps", "steps"), ("guidance_scale", "guidance")]
            if key in value
        }
    )
    return {
        "task": "image.generate",
        "profile": value["model"],
        "input": {
            "prompt": value["prompt"],
            **({"negative_prompt": value["negative_prompt"]} if "negative_prompt" in value else {}),
        },
        "options": options,
    }


def rerank(value):
    fields(value, {"model", "query", "documents"}, {"model", "query", "documents", "top_n", "return_documents"})
    docs = value["documents"]
    if not isinstance(docs, list) or not docs or len(docs) > 64:
        error("invalid_documents", "Provide 1–64 text documents or objects containing only text.")
    texts = []
    for doc in docs:
        text = doc["text"] if type(doc) is dict and set(doc) == {"text"} else doc
        if not isinstance(text, str):
            error("invalid_documents", "Documents must be strings or objects containing only text.")
        texts.append(text)
    top = value.get("top_n", len(texts))
    if type(top) is not int or not 1 <= top <= len(texts) or type(value.get("return_documents", False)) is not bool:
        error("invalid_parameter", "Choose a bounded top_n and boolean return_documents.")
    return {
        "task": "text.rerank",
        "profile": value["model"],
        "input": {"query": value["query"], "documents": texts},
    }, top


def register(app, api, new_request):
    async def json_body():
        if request.args or request.mimetype != "application/json":
            error("invalid_request", "Send application/json without query parameters.")
        return loads(await request.get_data(), max_bytes=tasks.MAX_BODY)

    async def multipart(required, allowed, files_required, files_allowed):
        if request.args or request.mimetype != "multipart/form-data":
            error("invalid_request", "Send multipart/form-data without query parameters.")
        form = await request.form
        files = await request.files
        if (
            not required <= set(form)
            or set(form) - allowed
            or not files_required <= set(files)
            or set(files) - files_allowed
            or any(len(form.getlist(k)) != 1 for k in form)
            or any(len(files.getlist(k)) != 1 for k in files)
        ):
            error("unsupported_parameter", "Provide one value for each documented field and file.")
        value = dict(form)
        fields(value, required, allowed)
        return value, files

    async def finish(r, value):
        row = await asyncio.to_thread(tasks.start, api, r, value)
        while not row["end_confirmed"] and row["state"] != "unknown":
            api.live(r)
            await asyncio.sleep(0.05)
            row = await asyncio.to_thread(api.snapshot, r)
        api.guard(r)
        return tasks.completed(row)

    async def images(r, row):
        data = []
        for image in row["result"]["images"]:
            raw, obj = await asyncio.to_thread(tasks.media_bytes, api, r, row, image["media"])
            if obj["media_type"] != "image/png":
                error("invalid_output", "The task did not produce PNG images.", 502)
            data.append({"b64_json": base64.b64encode(raw).decode()})
        return jsonify({"created": int(row["created_at"]), "data": data})

    @app.post("/v1/audio/transcriptions")
    async def transcribe():
        value, files = await multipart(
            {"model"},
            {"model", "language", "prompt", "response_format", "temperature", "timestamp_granularities[]"},
            {"file"},
            {"file"},
        )
        format = value.get("response_format", "json")
        if format not in {"json", "text", "srt", "vtt", "verbose_json"}:
            error("unsupported_format", "Choose json, text, srt, vtt or verbose_json.")
        if "temperature" in value and value["temperature"] not in {"0", "0.0"}:
            error("unsupported_parameter", "This ASR adapter supports temperature=0 only.")
        if "prompt" in value and value["prompt"]:
            error(
                "unsupported_parameter",
                "Freeform ASR prompting is unavailable. Use the Studio glossary for supported profiles.",
            )
        granularity = value.get("timestamp_granularities[]", "segment")
        if granularity not in {"segment", "word"}:
            error("unsupported_parameter", "Choose segment or word timestamps.")
        r = await new_request(g.model_api_connection["id"], value["model"], "asr.transcribe")
        try:
            file = files["file"]
            raw = file.read(tasks.MAX_BODY + 1)
            ref = await asyncio.to_thread(tasks.upload, api, r, raw, file.filename)
            row = await finish(
                r,
                {
                    "task": "asr.transcribe",
                    "profile": value["model"],
                    "input": {"audio": ref},
                    "options": {"language": value.get("language", "auto"), "timestamps": granularity},
                },
            )
            result = row["result"]
            if format in {"text", "srt", "vtt"}:
                return Response(
                    result["text"] if format == "text" else tasks.subtitles(result, format == "vtt"),
                    content_type="text/plain; charset=utf-8",
                )
            if format == "json":
                return jsonify({"text": result["text"]})
            return jsonify(
                {
                    "task": "transcribe",
                    "language": result["language"],
                    "duration": result["duration_s"],
                    "text": result["text"],
                    "segments": [
                        {"id": i, "start": s["start"], "end": s["end"], "text": s["text"]}
                        for i, s in enumerate(result["segments"])
                    ],
                    **(
                        {
                            "words": [
                                {"word": w["text"], "start": w["start"], "end": w["end"]}
                                for s in result["segments"]
                                for w in s.get("words", [])
                            ]
                        }
                        if granularity == "word"
                        else {}
                    ),
                }
            )
        finally:
            api.cancel(r)

    @app.post("/v1/audio/speech")
    async def speech():
        value = await json_body()
        fields(value, {"model", "input", "voice"}, {"model", "input", "voice", "speed", "response_format"})
        if value.get("response_format", "wav") != "wav":
            error("unsupported_format", 'This local speech adapter provides WAV only. Set response_format="wav".')
        r = await new_request(g.model_api_connection["id"], value["model"], "tts.speak")
        transferred = False
        try:
            row = await finish(
                r,
                {
                    "task": "tts.speak",
                    "profile": value["model"],
                    "input": {"text": value["input"]},
                    "options": {"voice": value["voice"], "speed": value.get("speed", 1)},
                },
            )
            ref = row["result"]["audio"]
            scope = ("task", row["id"])
            media = api.service.media
            obj = media.resolve(ref, scope)
            if obj["media_type"] != "audio/wav":
                error("invalid_output", "The task did not produce WAV audio.", 502)

            async def chunks():
                try:
                    with media.opened(ref, scope) as (stream, _):
                        while True:
                            api.guard(r)
                            raw = await asyncio.to_thread(stream.read, 256 << 10)
                            if not raw:
                                return
                            yield raw
                finally:
                    api.cancel(r)

            response = Response(
                chunks(),
                content_type="audio/wav",
                headers={
                    "Content-Length": str(obj["bytes"]),
                    "Content-Disposition": 'attachment; filename="speech.wav"',
                },
            )
            response.timeout = 7200
            transferred = True
            return response
        finally:
            if not transferred:
                api.cancel(r)

    @app.post("/v1/images/generations")
    async def image_generate():
        value = generate(await json_body())
        r = await new_request(g.model_api_connection["id"], value["profile"], "image.generate")
        try:
            return await images(r, await finish(r, value))
        finally:
            api.cancel(r)

    @app.post("/v1/images/edits")
    async def image_edit():
        value, files = await multipart(
            {"model", "prompt"},
            {"model", "prompt", "n", "response_format", "seed", "steps"},
            {"image"},
            {"image", "mask"},
        )
        if value.get("n", "1") != "1" or value.get("response_format", "b64_json") != "b64_json":
            error("unsupported_parameter", "This edit adapter provides one b64_json image per request.")
        options = {}
        for key in ("seed", "steps"):
            if key in value:
                try:
                    options[key] = int(value[key])
                except ValueError:
                    error("invalid_parameter", "Choose integer seed and steps.")
        r = await new_request(g.model_api_connection["id"], value["model"], "image.edit")
        try:
            media = {}
            for key, file in files.items():
                media[key] = await asyncio.to_thread(tasks.upload, api, r, file.read(tasks.MAX_BODY + 1), file.filename)
            row = await finish(
                r,
                {
                    "task": "image.edit",
                    "profile": value["model"],
                    "input": {"prompt": value["prompt"], **media},
                    "options": options,
                },
            )
            return await images(r, row)
        finally:
            api.cancel(r)

    @app.post("/v1/rerank")
    async def text_rerank():
        body = await json_body()
        value, top = rerank(body)
        r = await new_request(g.model_api_connection["id"], value["profile"], "text.rerank")
        try:
            row = await finish(r, value)
            rows = [
                {
                    "index": v["index"],
                    "relevance_score": v["score"],
                    **(
                        {"document": {"text": value["input"]["documents"][v["index"]]}}
                        if body.get("return_documents")
                        else {}
                    ),
                }
                for v in row["result"]["results"][:top]
            ]
            return jsonify(
                {
                    "id": row["id"],
                    "model": value["profile"],
                    "results": rows,
                    "usage": {"total_tokens": row["usage"].get("tokens", 0)},
                }
            )
        finally:
            api.cancel(r)
