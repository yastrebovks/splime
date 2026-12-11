import pytest
from spl.personal.task_speech import fragments
from spl.personal.local_python.service import PythonFailure


def test_speech_preserves_words_and_sentence_boundaries_in_bounded_fragments():
    value = "Hello world. Привет, мир!\n" + ("Длинное предложение со словами " * 100)
    result = fragments(value)
    assert result[:2] == ["Hello world.", "Привет, мир!"]
    assert all(0 < len(part) <= 500 for part in result)
    assert " ".join(" ".join(result).split()) == " ".join(value.split())


@pytest.mark.parametrize(
    "text", ["", "  ", "x" * 501, "a\0b", "x" * 32769], ids=["empty", "blank", "long-word", "nul", "too-long"]
)
def test_speech_refuses_unsupported_text_before_dispatch(text):
    with pytest.raises(PythonFailure):
        fragments(text)


def test_generated_clips_join_in_order_with_a_single_valid_pcm_header(tmp_path):
    import wave
    from spl.personal.task_media_worker import join_wavs

    paths = []
    expected = []
    for i in range(2):
        path = tmp_path / f"{i}.wav"
        raw = bytes([i, 0]) * 16000
        with wave.open(str(path), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(raw)
        paths.append(path)
        expected.append(raw)
    result = join_wavs(paths, tmp_path / "combined.wav")
    assert result["duration_s"] == 2 and result["sample_rate"] == 16000
    with wave.open(result["path"], "rb") as out:
        assert out.getnframes() == 32000 and out.readframes(32000) == b"".join(expected)
    with pytest.raises(ValueError, match="task_input_too_large"):
        join_wavs(paths, tmp_path / "short.wav", maximum_seconds=1)
    assert not (tmp_path / "short.wav").exists()


def test_readable_markdown_and_formatting_do_not_become_empty_runtime_fragments():
    value = "**Hello world.**\n---\n😊\nNext sentence!"
    parts = fragments(value)
    assert parts == ["Hello world. --- 😊", "Next sentence!"]
    assert fragments("A **bold phrase** and `code_word` remain readable.") == [
        "A bold phrase and code_word remain readable."
    ]
    assert fragments("2 * 3 and a_b stay intact.") == ["2 * 3 and a_b stay intact."]
    assert fragments('```python\nprint("hello")\n```') == ['print("hello")']
    assert all(any(c.isalnum() for c in part) and len(part) <= 500 for part in parts)


@pytest.mark.parametrize("text", ["---", "😊", "**", "`", "```python\n```"])
def test_text_without_spoken_content_is_refused_before_runtime(text):
    with pytest.raises(PythonFailure) as error:
        fragments(text)
    assert error.value.code == "task_unsupported_input"


def test_formatting_at_the_start_stays_with_words_and_fragment_limits_stay_exact():
    assert fragments("😊\n---\n**Hello world.**") == ["😊 --- Hello world."]
    assert fragments("# Heading\n- **First** item.\n> Second item.") == ["Heading", "First item.", "Second item."]
    assert fragments("42") == ["42"]
    value = "a" * 499 + "\n---"
    with pytest.raises(PythonFailure) as error:
        fragments(value)
    assert error.value.code == "task_input_too_large"
    with pytest.raises(PythonFailure) as error:
        fragments("**" + "a" * 32765 + "**")
    assert error.value.code == "task_unsupported_input"
