"""Real loopback task API and approved MCP Task Function media integration."""

import base64
import io
import json
import time
from copy import deepcopy
from pathlib import Path
from threading import Thread
import httpx
from support import Personal, operation, wait
from task_models_support import setup, FIXTURES, note


def approved(app, recipe, profile=None):
    row = app.request("/recipes/" + recipe + "/add", {"operation_id": operation()})
    if profile:
        access = deepcopy(row["model_access"])
        for rule in access["tasks"].values():
            rule["profiles"] = [profile]
        row = app.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": row["source"],
                "filename": row["filename"],
                "entrypoint": row["entrypoint"],
                "name": row["name"],
                "dependencies": row["dependencies"],
                "provenance": "owner",
                "model_access": access,
            },
        )
    return app.approve(row)


class MCP:
    def __init__(self, app, exports):
        self.app = app
        self.number = 0
        self.session = None
        self.row = app.request(
            "/registry/mcp/connections",
            {
                "operation_id": operation(),
                "name": "Golden scoped task client",
                "exports": exports,
                "expires_seconds": 600,
            },
        )
        config = app.request("/registry/mcp/connections/" + self.row["id"] + "/config")
        self.client = httpx.Client(base_url=app.origin, headers=config["headers"], trust_env=False, timeout=180)
        self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "golden-task-client", "version": "1"},
            },
        )
        self.rpc("notifications/initialized", {}, notification=True)

    def rpc(self, method, params, notification=False):
        self.number += 1
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            body["id"] = self.number
        response = self.client.post("/mcp", json=body, headers={"Mcp-Session-Id": self.session} if self.session else {})
        assert response.status_code in {200, 202}, response.status_code
        self.session = response.headers.get("Mcp-Session-Id", self.session)
        if notification:
            return
        reply = response.json()
        assert "error" not in reply, reply.get("error")
        return reply["result"]

    def call(self, name, args):
        return self.rpc("tools/call", {"name": name, "arguments": args})

    def close(self):
        self.client.close()


def gp76():
    with Personal() as app:
        profiles = ["whisper-base", "kokoro-en-v1-int8", "flux2-klein-4b-q4", "qwen3-reranker-0.6b-q8"]
        for profile in profiles:
            setup(app, profile)
        app.setup()
        allowed = {
            "asr.transcribe": [profiles[0]],
            "tts.speak": [profiles[1]],
            "image.generate": [profiles[2]],
            "image.edit": [profiles[2]],
            "text.rerank": [profiles[3]],
        }
        connection = app.request(
            "/model-api/connections",
            {
                "operation_id": operation(),
                "name": "Golden task transport",
                "profiles": [],
                "operations": [],
                "tasks": allowed,
                "expires_seconds": 600,
            },
        )
        config = app.request("/model-api/connections/" + connection["id"] + "/config")
        client = httpx.Client(
            base_url=config["base_url"],
            headers={"Authorization": "Bearer " + config["api_key"]},
            trust_env=False,
            timeout=180,
        )
        try:
            raw = (FIXTURES / "jfk.wav").read_bytes()
            for format in ["json", "text", "srt", "vtt", "verbose_json"]:
                response = client.post(
                    "/audio/transcriptions",
                    data={"model": profiles[0], "response_format": format, "language": "en"},
                    files={"file": ("clip.wav", raw, "audio/wav")},
                )
                assert response.status_code == 200, (format, response.status_code)
                if format in {"json", "verbose_json"}:
                    assert response.json()["text"].strip()
                elif format in {"srt", "vtt"}:
                    assert "-->" in response.text
                else:
                    assert response.text.strip()
            response = client.post(
                "/audio/speech",
                json={
                    "model": profiles[1],
                    "input": "Hello. This is a local scoped speech test.",
                    "voice": "af_alloy",
                    "response_format": "wav",
                    "speed": 1.25,
                },
            )
            assert response.status_code == 200 and response.content[:4] == b"RIFF" and len(response.content) > 1000
            response = client.post(
                "/images/generations",
                json={
                    "model": profiles[2],
                    "prompt": "A small red teapot on a plain white table.",
                    "size": "256x256",
                    "n": 1,
                    "response_format": "b64_json",
                    "seed": 42,
                },
            )
            assert response.status_code == 200, response.status_code
            picture = base64.b64decode(response.json()["data"][0]["b64_json"], validate=True)
            assert picture.startswith(b"\x89PNG")
            from PIL import Image, ImageChops
            import io

            source = Image.open(io.BytesIO(picture)).convert("RGBA")
            mask_image = Image.new("RGBA", source.size, (255, 255, 255, 255))
            mask_image.paste((0, 0, 0, 0), (0, 0, source.width // 2, source.height))
            buffer = io.BytesIO()
            mask_image.save(buffer, format="PNG")
            mask = buffer.getvalue()
            response = client.post(
                "/images/edits",
                data={"model": profiles[2], "prompt": "Make the teapot green.", "response_format": "b64_json"},
                files={"image": ("teapot.png", picture, "image/png"), "mask": ("mask.png", mask, "image/png")},
            )
            assert response.status_code == 200, response.status_code
            edited = base64.b64decode(response.json()["data"][0]["b64_json"], validate=True)
            assert edited.startswith(b"\x89PNG") and edited != picture
            output = Image.open(io.BytesIO(edited)).convert("RGBA")
            protected = (source.width // 2, 0, source.width, source.height)
            assert ImageChops.difference(source.crop(protected), output.crop(protected)).getbbox() is None
            assert ImageChops.difference(source.convert("RGB"), output.convert("RGB")).getbbox() is not None
            response = client.post(
                "/rerank",
                json={
                    "model": profiles[3],
                    "query": "What is the capital of France?",
                    "documents": ["Bananas are yellow.", {"text": "Paris is the capital of France."}],
                    "top_n": 1,
                    "return_documents": True,
                },
            )
            assert (
                response.status_code == 200
                and response.json()["results"][0]["index"] == 1
                and response.json()["results"][0]["relevance_score"] > 0.01
            )
            before = len(app.request("/task-models"))
            assert (
                client.post(
                    "/audio/speech",
                    json={"model": profiles[0], "input": "Text", "voice": "af_alloy", "response_format": "wav"},
                ).status_code
                == 403
            )
            assert len(app.request("/task-models")) == before
            # Revoke while an actual image worker is active, then wait for its
            # exact END. A transport failure alone cannot release the task hold.
            observed = []

            def long_request():
                try:
                    observed.append(
                        client.post(
                            "/images/generations",
                            json={
                                "model": profiles[2],
                                "prompt": "A blue ceramic bowl.",
                                "size": "512x512",
                                "n": 4,
                                "response_format": "b64_json",
                            },
                        ).status_code
                    )
                except httpx.TransportError:
                    observed.append("transport_closed")

            thread = Thread(target=long_request)
            thread.start()
            row = wait(
                lambda: next(
                    (
                        t
                        for t in app.request("/task-models")
                        if t["source"] == "Model API" and t["task"] == "image.generate" and not t["end_confirmed"]
                    ),
                    None,
                ),
                lambda r: r and r.get("dispatched"),
                seconds=30,
            )
            app.request("/model-api/connections/" + connection["id"] + "/revoke", {"operation_id": operation()})
            row = wait(lambda: app.request("/task-models/" + row["id"]), lambda t: t["end_confirmed"], seconds=60)
            thread.join(30)
            assert (
                not thread.is_alive()
                and row["state"] in {"cancelled", "partial", "failed"}
                and observed
                and observed[0] != 200
            )
        finally:
            client.close()
        transcribe = approved(app, "transcribe", "whisper-base")
        speak = approved(app, "read-aloud", "kokoro-en-v1-int8")
        generate = approved(app, "create-image", "flux2-klein-4b-q4")
        mcp = MCP(app, [t["function_ref"] for t in (transcribe, speak, generate)])
        foreign = MCP(app, [transcribe["function_ref"]])
        try:
            listing = mcp.rpc("tools/list", {})
            names = {t["name"] for t in listing["tools"]}
            assert "splime_media_put" in names
            uploaded = mcp.call(
                "splime_media_put",
                {"operation_id": operation(), "filename": "clip.wav", "base64": base64.b64encode(raw).decode()},
            )
            assert not uploaded["isError"]
            ref = uploaded["structuredContent"]["media_ref"]
            denied = foreign.call("transcribe", {"audio": ref, "language": "en"})
            assert denied["isError"]
            output = mcp.call("transcribe", {"audio": ref, "language": "en"})
            assert not output["isError"] and output["structuredContent"]["result"]["text"].strip()
            output = mcp.call("read_aloud", {"text": "Hello world. This is scoped MCP audio.", "voice": "af_alloy"})
            assert not output["isError"], output.get("structuredContent", {}).get("error")
            media = output["structuredContent"]["media"][0]
            assert media["media_ref"].startswith("media:") and media["expires_at"] <= mcp.row["expires_at"]
            with httpx.Client(trust_env=False) as read:
                audio = read.get(media["url"])
                assert audio.status_code == 200 and audio.content[:4] == b"RIFF"
                image = mcp.call(
                    "create_image",
                    {"prompt": "A yellow cup on a white table.", "width": 256, "height": 256, "count": 1},
                )
                assert not image["isError"]
                blocks = [b for b in image["content"] if b["type"] == "image"]
                assert (
                    blocks
                    and blocks[0]["mimeType"] == "image/png"
                    and base64.b64decode(blocks[0]["data"], validate=True).startswith(b"\x89PNG")
                )
                app.request("/registry/mcp/connections/" + mcp.row["id"] + "/revoke", {"operation_id": operation()})
                assert read.get(media["url"]).status_code == 401
        finally:
            mcp.close()
            foreign.close()
        note(
            76,
            {
                "task_endpoints": list(allowed),
                "transcription_formats": ["json", "text", "srt", "vtt", "verbose_json"],
                "transparent_edit_mask": "PASS",
                "explicit_task_profile_scope": "PASS",
                "active_revocation_positive_end": "PASS",
                "approved_task_function": "PASS",
                "mcp_media_upload_scope": "PASS",
                "mcp_inline_image": "PASS",
                "mcp_expiring_audio_link_and_revoke": "PASS",
                "execution": "macOS host; no native Linux/CUDA qualification",
                "no_private_media_or_tokens_in_evidence": True,
            },
        )
