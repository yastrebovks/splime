"""Chat speech uses task scopes and a durable at-most-once dictation delivery."""

from copy import deepcopy
from .local_python.service import PythonFailure

DEFAULTS = {"tts_profile": "auto", "voice": "", "speed": 1, "dictation_profile": "auto", "auto_send": False}


def preferences(chats, entity, value):
    chats.service.local_python._mutation()
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise PythonFailure(
            "invalid_chat", 422, "Choose speech profiles, a voice, speed and explicit auto-send preference."
        )
    with chats.lock:
        saved = chats._read(entity)
        prefs = {**DEFAULTS, **saved.get("speech_settings", {}), **value}
        if (
            type(prefs["auto_send"]) is not bool
            or type(prefs["speed"]) not in (int, float)
            or not 0.5 <= prefs["speed"] <= 2
            or any(
                not isinstance(prefs[k], str) or len(prefs[k]) > 160
                for k in ("tts_profile", "dictation_profile", "voice")
            )
        ):
            raise PythonFailure("invalid_chat", 422, "Use a speed from 0.5 to 2 and bounded profile/voice names.")
        for key, task in (("tts_profile", "tts.speak"), ("dictation_profile", "asr.transcribe")):
            if prefs[key] != "auto" and task not in chats.service.local_ai.profile(prefs[key])["tasks"]:
                raise PythonFailure("task_scope_denied", 403, "Choose a profile for this speech operation.")
        saved["speech_settings"] = prefs
        chats._save(saved)
        return deepcopy(prefs)


def start(chats, entity, value, *, dictation=False):
    chats.service.local_python._mutation()
    expected = {"media_ref", "operation_id"} if dictation else {"message_id", "operation_id"}
    if not isinstance(value, dict) or set(value) != expected:
        raise PythonFailure("invalid_chat", 422, "Choose one recording or assistant response for this chat.")
    with chats.lock:
        saved = chats._read(entity)
        prefs = {**DEFAULTS, **saved.get("speech_settings", {})}
        ids = saved.setdefault("dictation_tasks" if dictation else "read_aloud_tasks", [])
        for item in ids:
            row = chats.service.task_models.status(item if dictation else item["task_id"])
            if row["operation_id"] == value["operation_id"]:
                return chats.get(entity)
        if len(ids) >= 64:
            raise PythonFailure("chat_full", 409, "Start a new chat for more speech tasks. Saved results are kept.")
        if any(
            not chats.service.task_models.status(item if dictation else item["task_id"])["end_confirmed"]
            for item in ids
        ):
            raise PythonFailure("task_busy", 409, "Stop the current speech task or wait for confirmed END.")
        if dictation:
            media = chats.service.media.grant(value["media_ref"], ("owner", chats.store.owner_id), ("chat", entity))[
                "media_ref"
            ]
            request = {
                "task": "asr.transcribe",
                "profile": prefs["dictation_profile"],
                "input": {"audio": media},
                "options": {"timestamps": "segment", "vad": True},
            }
        else:
            message = next(
                (m for m in saved["messages"] if m["id"] == value["message_id"] and m["role"] == "assistant"), None
            )
            if not message or not message.get("end_confirmed") or not message.get("content", "").strip():
                raise PythonFailure("task_unsupported_input", 422, "Choose a completed assistant response with text.")
            request = {
                "task": "tts.speak",
                "profile": prefs["tts_profile"],
                "input": {"text": message["content"]},
                "options": {"speed": prefs["speed"], **({"voice": prefs["voice"]} if prefs["voice"] else {})},
            }
        request["operation_id"] = value["operation_id"]
        row = chats.service.task_models.run(
            request,
            scope=("chat", entity),
            source="Chat dictation" if dictation else "Chat read aloud",
            limits={"max_audio_seconds": 180} if dictation else {"max_characters": 32768},
        )
        ids.append(row["id"] if dictation else {"task_id": row["id"], "message_id": value["message_id"]})
        chats._save(saved)
        return chats.get(entity)


def deliver(chats, entity, value):
    chats.service.local_python._mutation()
    if not isinstance(value, dict) or set(value) != {"task_id", "send"} or type(value["send"]) is not bool:
        raise PythonFailure("invalid_chat", 422, "Choose whether to insert or send the completed dictation.")
    with chats.lock:
        saved = chats._read(entity)
        task = value["task_id"]
        if task not in saved.get("dictation_tasks", []):
            raise PythonFailure("media_scope_denied", 403, "This dictation belongs to another chat.")
        prior = saved.setdefault("dictation_deliveries", {}).get(task)
        if prior:
            return {"delivery": deepcopy(prior), "chat": chats.get(entity)}
        row = chats.service.task_models.status(task)
        text = (row.get("result") or {}).get("text", "")
        if not row["end_confirmed"]:
            raise PythonFailure("task_busy", 409, "Wait for dictation END before inserting its text.")
        if not text.strip():
            raise PythonFailure(
                "task_unsupported_input", 422, "No speech was recognized. Record again or choose an audio file."
            )
        if len(text.encode()) > (8192 if saved.get("agent_id") else 32768):
            raise PythonFailure(
                "task_input_too_large",
                413,
                "The dictation exceeds this chat’s message limit. Open the saved task and select a shorter excerpt.",
            )
        prefs = {**DEFAULTS, **saved.get("speech_settings", {})}
        send = value["send"] and prefs["auto_send"] and not saved.get("active") and row["state"] == "succeeded"
        delivery = {"task_id": task, "text": text, "status": "send_unconfirmed" if send else "editable", "sent": False}
        # Claim before an inference effect. A lost response/restart must never
        # replay this send; an unconfirmed claim remains visible and editable.
        saved["dictation_deliveries"][task] = delivery
        chats._save(saved)
        if send:
            try:
                chats.send(entity, {"text": text})
            except PythonFailure as error:
                saved = chats._read(entity)
                delivery = {**delivery, "error_code": error.code}
            else:
                saved = chats._read(entity)
                delivery = {**delivery, "status": "sent", "sent": True}
            saved["dictation_deliveries"][task] = delivery
            chats._save(saved)
        return {"delivery": deepcopy(delivery), "chat": chats.get(entity)}


def cards(chats, saved):
    saved["speech_settings"] = {**DEFAULTS, **saved.get("speech_settings", {})}
    saved["dictation_cards"] = [chats.service.task_models.status(i) for i in saved.get("dictation_tasks", [])]
    saved["read_aloud_cards"] = [
        {**chats.service.task_models.status(i["task_id"]), "message_id": i["message_id"]}
        for i in saved.get("read_aloud_tasks", [])
    ]
    return saved
