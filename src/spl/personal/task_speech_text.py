"""Deterministic speech preparation; no engines, telemetry or user-text logs."""

import re
import unicodedata


class SpeechTextError(ValueError):
    def __init__(self, code, message):
        super().__init__(code)
        self.code = code
        self.public_message = message


class SpeechRuntimeError(RuntimeError):
    def __init__(self, index, total, characters, error):
        super().__init__("runtime_unavailable")
        self.diagnostic = {
            "stage": "speech_synthesis",
            "fragment": index + 1,
            "total_fragments": total,
            "characters": characters,
            "exception_type": type(error).__name__,
        }


def punctuation(text):
    quotes = {ord(c): '"' for c in "«»‹›“”„‟"}
    quotes.update({ord(c): "'" for c in "‘’‚‛"})
    quotes.update({ord(c): " - " for c in "‐‑‒–—"})
    quotes[ord("−")] = "-"
    quotes.update({ord(c): " " for c in "\u00a0\u202f\u2007"})
    return unicodedata.normalize("NFC", text).translate(quotes).replace("…", "...")


def text_languages(text):
    found = set()
    for c in text:
        if not c.isalpha():
            continue
        name = unicodedata.name(c, "")
        found.add("ru" if "CYRILLIC" in name else "en" if "LATIN" in name else "unsupported")
    return found


def compatible(profile, text, options=None):
    options = options or {}
    settings = profile["tasks"]["tts.speak"]
    voices = settings.get("voices", [])
    voice = next((v for v in voices if v["id"] == options.get("voice", settings.get("default_voice"))), None)
    languages = set(profile.get("languages", []))
    if voice:
        languages &= set(voice.get("languages", [voice.get("locale", "").split("-")[0]]))
    requested = options.get("language", "auto")
    found = text_languages(text)
    if requested != "auto" and requested not in languages or not found <= languages:
        if {"ru", "en"} <= found:
            raise SpeechTextError(
                "task_language_unsupported",
                "This text mixes Russian and English. Choose a voice that supports both, or split it into Russian and English speech tasks. No words have been submitted.",
            )
        name = "Russian" if "ru" in found else "English" if "en" in found else "all writing systems in this text"
        raise SpeechTextError(
            "task_language_unsupported",
            "This speech model or voice does not support "
            + name
            + ". Choose a compatible Ready model and voice, or set one up explicitly.",
        )
    return found


def number_words(value):
    if len(value) > 9:
        raise SpeechTextError(
            "task_unsupported_input",
            "Write numbers or identifiers longer than nine digits in words before using this Russian speech profile.",
        )
    n = int(value.lstrip("0") or "0")
    if n >= 1_000_000_000:
        raise SpeechTextError(
            "task_unsupported_input",
            "Write numbers or identifiers longer than nine digits in words before using this Russian speech profile.",
        )
    small = [
        "ноль",
        "один",
        "два",
        "три",
        "четыре",
        "пять",
        "шесть",
        "семь",
        "восемь",
        "девять",
        "десять",
        "одиннадцать",
        "двенадцать",
        "тринадцать",
        "четырнадцать",
        "пятнадцать",
        "шестнадцать",
        "семнадцать",
        "восемнадцать",
        "девятнадцать",
    ]
    tens = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
    hundreds = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]

    def group(part, female=False):
        words = []
        if part >= 100:
            words.append(hundreds[part // 100])
            part %= 100
        if part >= 20:
            words.append(tens[part // 10])
            part %= 10
        if part:
            words.append("одна" if female and part == 1 else "две" if female and part == 2 else small[part])
        return words

    def plural(part, forms):
        return (
            forms[2]
            if 11 <= part % 100 <= 14
            else forms[0]
            if part % 10 == 1
            else forms[1]
            if 2 <= part % 10 <= 4
            else forms[2]
        )

    if len(value) > 1 and value.startswith("0"):
        return " ".join(small[int(c)] for c in value)
    if not n:
        return small[0]
    words = []
    for divisor, forms, female in [
        (1_000_000, ("миллион", "миллиона", "миллионов"), False),
        (1000, ("тысяча", "тысячи", "тысяч"), True),
    ]:
        part, n = divmod(n, divisor)
        if part:
            words.extend(group(part, female))
            words.append(plural(part, forms))
    words.extend(group(n))
    return " ".join(words)


def vosk_text(text):
    # The pinned g2p accepts Russian letters and this finite punctuation set.
    # Preserve words; verbalize common numeric symbols, refuse other alphabets.
    text = re.sub(r"(?<![\w\d])[-−](?=\d)", " минус ", text)
    text = punctuation(text).replace("'", '"')
    for symbol, words in {
        "№": " номер ",
        "%": " процентов ",
        "₽": " рублей ",
        "€": " евро ",
        "$": " долларов ",
        "+": " плюс ",
        "=": " равно ",
        "&": " и ",
        "_": " ",
    }.items():
        text = text.replace(symbol, words)
    text = re.sub(r"\d+", lambda m: number_words(m.group()), text)
    text = "".join(" " if unicodedata.category(c) == "So" else c for c in text)
    if re.search(r'[^А-Яа-яЁё\s,.?!;:"()\-]', text):
        raise SpeechTextError(
            "task_unsupported_input",
            "This Russian speech profile cannot read some symbols. Expand them into words or remove decorative formatting; the original text is kept.",
        )
    return re.sub(r"[ \t]+", " ", text).strip()


def safe_diagnostic(value):
    """Accept only typed worker facts, never exception strings or user content."""
    if not isinstance(value, dict) or set(value) != {
        "stage",
        "fragment",
        "total_fragments",
        "characters",
        "exception_type",
    }:
        return None
    if value["stage"] != "speech_synthesis" or value["exception_type"] not in {
        "OSError",
        "ValueError",
        "RuntimeError",
        "KeyError",
        "IndexError",
    }:
        return None
    if any(type(value[k]) is not int for k in ("fragment", "total_fragments", "characters")):
        return None
    if not 1 <= value["fragment"] <= value["total_fragments"] <= 512 or not 1 <= value["characters"] <= 500:
        return None
    return dict(value)
