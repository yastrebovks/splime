"""Bounded RU/EN lexical normalization; no model, downloads or dependencies."""

import re
import unicodedata
from functools import lru_cache

_EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,."
_RU = "йцукенгшщзхъфывапролджэячсмитьбю"
_LAYOUT = str.maketrans(_EN + _RU, _RU + _EN)
_TRANSLIT = (
    ("shch", "щ"),
    ("sch", "щ"),
    ("yo", "е"),
    ("zh", "ж"),
    ("kh", "х"),
    ("ts", "ц"),
    ("ch", "ч"),
    ("sh", "ш"),
    ("yu", "ю"),
    ("ya", "я"),
    ("eh", "э"),
    ("a", "а"),
    ("b", "б"),
    ("v", "в"),
    ("g", "г"),
    ("d", "д"),
    ("e", "е"),
    ("z", "з"),
    ("i", "и"),
    ("j", "й"),
    ("k", "к"),
    ("l", "л"),
    ("m", "м"),
    ("n", "н"),
    ("o", "о"),
    ("p", "п"),
    ("r", "р"),
    ("s", "с"),
    ("t", "т"),
    ("u", "у"),
    ("f", "ф"),
    ("h", "х"),
    ("c", "ц"),
    ("y", "ы"),
)
_CYR = {v: k for k, v in reversed(_TRANSLIT)}
_CYR.update({"ь": "", "ъ": "", "й": "i", "щ": "shch"})
_RU_ENDINGS = (
    "иями",
    "ями",
    "ами",
    "овать",
    "ировать",
    "аться",
    "иться",
    "ного",
    "ение",
    "ения",
    "ений",
    "ость",
    "ости",
    "ать",
    "ять",
    "ить",
    "еть",
    "ему",
    "ому",
    "ыми",
    "ими",
    "ого",
    "его",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ый",
    "ий",
    "ой",
    "ым",
    "им",
    "ам",
    "ям",
    "ах",
    "ях",
    "ов",
    "ев",
    "ей",
    "ом",
    "ем",
    "ую",
    "юю",
    "ия",
    "ию",
    "ии",
    "ти",
    "ть",
    "ы",
    "и",
    "а",
    "я",
    "у",
    "ю",
    "е",
    "о",
)


@lru_cache(maxsize=4096)
def normalize(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    value = "".join(
        "".join(d for d in unicodedata.normalize("NFD", c) if not unicodedata.combining(d))
        if "LATIN" in unicodedata.name(c, "")
        else c
        for c in value
    )
    return " ".join(re.findall(r"[\w]+(?:[.-][\w]+)*", value, re.UNICODE))


@lru_cache(maxsize=8192)
def stem(word):
    if re.search("[а-я]", word):
        for ending in _RU_ENDINGS:
            if word.endswith(ending) and len(word) - len(ending) >= 4:
                return word[: -len(ending)]
    elif len(word) > 4:
        for ending in ("ational", "ation", "ments", "ment", "ingly", "ing", "ied", "ies", "ers", "es", "ed", "s"):
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                return word[: -len(ending)] + ("y" if ending in ("ies", "ied") else "")
    return word


@lru_cache(maxsize=4096)
def tokens(value):
    words = []
    for word in normalize(value).split():
        words.append(stem(word))
        if "." in word or "-" in word:
            words.extend(stem(w) for w in re.findall(r"[a-zа-я]+|\d+(?:\.\d+)?[a-z]?", word))
    return tuple(words)


def variants(value):
    value = normalize(value)
    converted = []
    i = 0
    while i < len(value):
        match = next(((a, b) for a, b in _TRANSLIT if value.startswith(a, i)), None)
        if match:
            converted.append(match[1])
            i += len(match[0])
        else:
            converted.append(value[i])
            i += 1
    reverse = "".join(_CYR.get(c, c) for c in value)
    return tuple(dict.fromkeys((value, normalize(value.translate(_LAYOUT)), "".join(converted), reverse)))


@lru_cache(maxsize=32768)
def distance(a, b, limit=1):
    """Restricted Damerau–Levenshtein, including adjacent transposition."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prior = list(range(len(b) + 1))
    older = None
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            value = min(row[-1] + 1, prior[j] + 1, prior[j - 1] + (ca != cb))
            if older is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                value = min(value, older[j - 2] + 1)
            row.append(value)
        if min(row) > limit:
            return limit + 1
        older, prior = prior, row
    return prior[-1]
