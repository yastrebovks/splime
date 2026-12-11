import time
import pytest
from spl.personal.search import SearchIndex
from spl.personal.search.normalize import normalize, variants, distance
from spl.personal.task_catalog import action_documents, load_catalog, model_document


def index():
    return SearchIndex(action_documents() + [model_document(p) for p in load_catalog()["profiles"]])


@pytest.mark.parametrize(
    "query,expected",
    [
        ("расшифровать созвон", "asr.transcribe"),
        ("transcribe meeting", "asr.transcribe"),
        ("распознать текст", "ocr.document"),
        ("raspoznat tekst", "ocr.document"),
        ("hfcgjpyfnm", "ocr.document"),
        ("remove background", "image.remove_background"),
        ("описать картинку", "vision.describe"),
        ("find speakers", "audio.diarize"),
        ("read aloud", "tts.speak"),
        ("создать изображение", "image.generate"),
        ("апскейл", "image.upscale"),
        ("transcripton", "asr.transcribe"),
    ],
)
def test_task_search_language_layout_transliteration_and_typo(query, expected):
    found = index().search(query, scope="actions")["results"]
    assert "task:" + expected in [d["id"] for d in found[:3]]


def test_parse_facets_and_and_or_semantics():
    idx = index()
    parsed = idx.parse("ocr russian commercial < 8 gb -cuda")
    assert (
        parsed["task"] == ["ocr.document"]
        and parsed["language"] == ["ru"]
        and parsed["license"] == ["commercial"]
        and parsed["max_bytes"] == 8_000_000_000
        and parsed["exclude_accelerator"] == ["cuda"]
    )
    docs = [
        {
            "id": str(i),
            "kind": "model_profile",
            "title": "Example",
            "bytes": i,
            "facets": {"language": [lang], "task": [task]},
        }
        for i, (lang, task) in enumerate([("ru", "ocr.document"), ("en", "ocr.document"), ("ru", "asr.transcribe")])
    ]
    got = SearchIndex(docs).search("", scope="models", facets={"language": ["ru", "en"], "task": ["ocr.document"]})
    assert {d["id"] for d in got["results"]} == {"0", "1"}
    assert got["facet_counts"]["language"] == {"en": 1, "ru": 1}


def test_normalization_distance_and_deterministic_ties():
    assert normalize("ＦＯＯ Ёж café") == "foo еж cafe"
    assert "распознать" in variants("hfcgjpyfnm")
    assert distance("whipse r", "whisper", 2) > 0
    assert distance("whispre", "whisper", 1) == 1
    docs = [{"id": str(i), "kind": "model_profile", "title": "test", "facets": {}} for i in reversed(range(200))]
    idx = SearchIndex(docs)
    assert [r["id"] for r in idx.search("test")["results"]][:3] == ["0", "1", "10"]
    samples = []
    for i in range(30):
        start = time.perf_counter()
        idx.search("test")
        samples.append((time.perf_counter() - start) * 1000)
    assert sorted(samples)[28] < 30


def test_task_phrases_respect_word_order_and_more_specific_intent():
    idx = index()
    assert idx.parse("a speech to text model")["task"] == ["asr.transcribe"]
    assert idx.parse("text to speech")["task"] == ["tts.speak"]
    assert idx.parse("распознать речь")["task"] == ["asr.transcribe"]
    assert set(idx.parse("ocr and speech to text")["task"]) == {"ocr.document", "asr.transcribe"}


def test_every_catalog_description_is_distinct_bounded_and_coding_is_discoverable():
    from spl.personal.task_catalog import recommendations, profile_v2

    profiles = load_catalog()["profiles"]
    assert len({p["description_short"] for p in profiles}) == len(profiles) == 45
    assert {"parakeet-tdt-0.6b-v3-int8", "gigaam-v3-e2e-int8"} <= {p["id"] for p in profiles}
    for profile in profiles:
        assert 1 <= len(profile["description_short"]) <= 120 and 1 <= len(profile["description"]) <= 600
        assert 2 <= len(profile["good_for"]) <= 4 and 1 <= len(profile["limitations"]) <= 3
        assert set(profile["recommended_rank"]) == {"8gb", "16gb", "32gb", "64gb+"}
    idx = index()
    for query in ("модель для кода", "coding model"):
        assert {"qwen3-coder-next", "devstral-small-2-24b"} & {
            r["id"] for r in idx.search(query, scope="models")["results"][:3]
        }
    candidates = [{**p, "fit": {"status": "Fits"}} for p in profiles]
    assert recommendations(candidates, 16 << 30)["chat"] != recommendations(candidates, 64 << 30)["chat"]
    imported = profile_v2({"id": "import-fixture", "origin": "imported", "kind": "chat"})
    assert imported["description_short"] == "Imported model · description not provided by the catalog"


def test_small_vm_fit_does_not_advertise_every_chat_model_as_coding_specialist():
    profiles = load_catalog()["profiles"]
    docs = []
    for profile in profiles:
        profile = {
            **profile,
            "state": "in_cache",
            "recommended": profile["id"] == "qwen3.5-2b",
            "fit": {
                "capacity": {
                    "status": "Fits in this Docker VM" if profile["bytes"] < 7 << 30 else "Won't fit in this Docker VM"
                }
            },
        }
        docs.append(model_document(profile))
    idx = SearchIndex(docs)
    for query in ("coding model", "модель для кода"):
        assert {"qwen3-coder-next", "devstral-small-2-24b"} & {
            r["id"] for r in idx.search(query, scope="models")["results"][:3]
        }
    generic = next(d for d in docs if d["id"] == "qwen3.5-2b")
    assert "coding" not in generic["task_names"] and idx.parse("coding model")["task"] == ["chat"]


def test_auto_voice_and_language_requirements_filter_before_a_profile_is_pinned():
    from spl.personal.task_catalog import accepts_options

    profiles = load_catalog()["profiles"]
    assert [p["id"] for p in profiles if accepts_options(p, "tts.speak", {"voice": "female_0", "language": "ru"})] == [
        "vosk-tts-ru-0.9-multi"
    ]
    assert not any(accepts_options(p, "tts.speak", {"voice": "female_0", "language": "en"}) for p in profiles)
