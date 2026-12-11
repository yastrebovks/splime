"""Bounded sentence/word fragments shared by local speech runtimes."""

import re
import textwrap
from .local_python.service import PythonFailure
from .task_speech_text import punctuation, vosk_text, SpeechTextError


def readable_text(text):
    # Keep visible words from common Markdown, including code, without sending
    # markup-wrapped words to runtimes whose lexicons treat them as unknown.
    text = re.sub(r"(?m)^[ \t]{0,3}(?:`{3,}|~{3,})[^\n]*$", "", text)
    text = re.sub(r"(?m)^[ \t]{0,3}(?:#{1,6}\s+|>\s*|[-+*]\s+|\d+[.)]\s+)", "", text)
    text = re.sub(r"(`+)([^`\n]+)\1", r"\2", text)
    for _ in range(2):
        text = re.sub(r"(?<!\w)(\*{1,3}|_{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", text)
    return punctuation(text)


def fragments(text, maximum=500, *, profile=None):
    if not isinstance(text, str) or not text.strip() or len(text) > 32768 or "\0" in text:
        raise PythonFailure("task_unsupported_input", 422, "Enter 1–32,768 characters of text to read aloud.")
    prepared = readable_text(text)
    if profile and profile.get("engine", {}).get("id") == "onnxruntime" and "tts.speak" in profile.get("tasks", {}):
        try:
            prepared = vosk_text(prepared)
        except SpeechTextError as error:
            raise PythonFailure(error.code, 422, error.public_message) from None
    result = []
    for sentence in re.split(r"(?<=[.!?…])\s+|\n+", prepared.strip()):
        if not sentence.strip():
            continue
        if any(len(word) > maximum for word in sentence.split()):
            raise PythonFailure(
                "task_input_too_large", 422, "Shorten words or links longer than 500 characters before reading aloud."
            )
        result.extend(textwrap.wrap(sentence, width=maximum, break_long_words=False, break_on_hyphens=False))
    # A standalone separator or emoji can produce no phonemes and make the
    # native TTS process exit. Keep these symbols beside spoken text instead.
    spoken = []
    pending = ""
    for part in result:
        if any(c.isalnum() for c in part):
            value = (pending + " " + part).strip()
            if len(value) > maximum:
                raise PythonFailure(
                    "task_input_too_large", 422, "Shorten the formatting-only section next to this speech fragment."
                )
            spoken.append(value)
            pending = ""
        elif spoken and len(spoken[-1]) + len(part) + 1 <= maximum:
            spoken[-1] += " " + part
        else:
            pending = (pending + " " + part).strip()
    if not spoken:
        raise PythonFailure(
            "task_unsupported_input",
            422,
            "Enter words or numbers to read aloud. This text contains only formatting or symbols.",
        )
    if pending:
        raise PythonFailure("task_input_too_large", 422, "Shorten the formatting-only section at the end of this text.")
    result = spoken
    if len(result) > 512:
        raise PythonFailure(
            "task_input_too_large", 422, "Use up to 512 speech fragments. Split this text into smaller tasks."
        )
    return result
