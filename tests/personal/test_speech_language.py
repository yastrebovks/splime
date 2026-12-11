"""Speech never silently drops an unsupported writing system."""

import json
from pathlib import Path
import pytest
from spl.personal.task_speech import fragments, readable_text
from spl.personal.task_speech_text import compatible, SpeechTextError, SpeechRuntimeError, safe_diagnostic
from spl.personal.task_catalog import accepts_options, recommendations
from spl.personal.local_python.service import PythonFailure


def profiles():
    value = json.loads((Path(__file__).parents[2] / "src/spl/personal/local-ai-catalog.json").read_text())
    from spl.personal.task_catalog import compatible_profile

    return {p["id"]: compatible_profile(p) for p in value["profiles"]}


def test_real_vosk_preparation_retains_words_and_normalizes_publisher_punctuation():
    profile = profiles()["vosk-tts-ru-0.9-multi"]
    text = "# Проверка объявления\nДобрый день! Конференция «Маяк» состоится восемнадцатого декабря.\n- Регистрация — в девять\u00a0тридцать.\n- Первый доклад “Облака” — в десять часов.\nСпасибо!"
    parts = fragments(text, profile=profile)
    assert "«" not in "".join(parts) and "“" not in "".join(parts)
    assert 'Конференция "Маяк" состоится восемнадцатого декабря.' in parts
    assert 'Первый доклад "Облака" - в десять часов.' in parts
    assert all(any(c.isalpha() for c in part) for part in parts)
    assert text.startswith("# Проверка") and "«Маяк»" in text
    assert fragments("№ 21 — 2026 рублей.", profile=profile) == [
        "номер двадцать один - две тысячи двадцать шесть рублей."
    ]
    assert fragments("Баланс −5 рублей.", profile=profile) == ["Баланс минус пять рублей."]
    assert fragments("Код 007. Баланс -5 рублей.", profile=profile) == [
        "Код ноль ноль семь.",
        "Баланс минус пять рублей.",
    ]
    with pytest.raises(PythonFailure) as error:
        fragments("Число " + ("9" * 10000), profile=profile)
    assert error.value.code == "task_unsupported_input"


def test_auto_filters_ready_models_before_pin_and_explicit_voice_refuses_language_loss():
    catalog = profiles()
    ru = catalog["vosk-tts-ru-0.9-multi"]
    en = catalog["kokoro-en-v1-int8"]
    for p in (ru, en):
        p.update(state="ready", fit={"status": "fits"})
    for text, expected in [("Привет, мир!", ru), ("Hello world!", en)]:
        eligible = [p for p in (en, ru) if accepts_options(p, "tts.speak", {}, {"text": text})]
        assert recommendations(eligible, 128 << 30, ready_only=True)["tts.speak"] == expected["id"]
        other = en if expected is ru else ru
        with pytest.raises(SpeechTextError) as error:
            compatible(other, text)
        assert error.value.code == "task_language_unsupported"
    mixed = "Встреча начинается. Hello everyone."
    assert not any(accepts_options(p, "tts.speak", {}, {"text": mixed}) for p in (ru, en))
    with pytest.raises(SpeechTextError, match="task_language_unsupported") as error:
        compatible(ru, mixed)
    assert "mixes Russian and English" in error.value.public_message
    assert not accepts_options(
        ru, "tts.speak", {"voice": en["tasks"]["tts.speak"]["default_voice"]}, {"text": "Привет!"}
    )


def test_diagnostic_cannot_export_exception_message_or_private_text():
    error = SpeechRuntimeError(1, 3, 45, KeyError("private user words"))
    value = safe_diagnostic(error.diagnostic)
    assert value == {
        "stage": "speech_synthesis",
        "fragment": 2,
        "total_fragments": 3,
        "characters": 45,
        "exception_type": "KeyError",
    }
    assert "private" not in json.dumps(value)
    assert safe_diagnostic({**value, "text": "private"}) is None
    assert safe_diagnostic({**value, "fragment": 4}) is None
    assert safe_diagnostic({**value, "exception_type": "private"}) is None


from .test_local_python import python_service as python_service


def test_auto_mixed_text_has_specific_prestart_reason_and_creates_no_task(python_service):
    s = python_service.service
    before = s.task_models.list()
    with pytest.raises(PythonFailure) as error:
        s.task_models.run({"task": "tts.speak", "profile": "auto", "input": {"text": "Hello world — Привет, мир."}})
    assert error.value.code == "task_language_unsupported"
    assert (
        "Russian and English" in error.value.public_message
        and "No words have been submitted" in error.value.public_message
    )
    assert s.task_models.list() == before
