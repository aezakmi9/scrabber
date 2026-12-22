from types import SimpleNamespace

import pytest

import reformatter


@pytest.fixture
def fake_ollama(monkeypatch):
    """Replace Ollama. Set .answer to decide what the model returns."""
    fake = SimpleNamespace(calls=[], answer=lambda prompt: prompt.split("\n")[-1])

    def chat(**kwargs):
        prompt = kwargs["messages"][1]["content"]
        fake.calls.append(kwargs)
        return SimpleNamespace(
            message=SimpleNamespace(content=fake.answer(prompt)),
            done_reason="stop",
            eval_count=10,
            eval_duration=1_000_000_000,
        )

    monkeypatch.setattr(reformatter.ollama, "chat", chat)
    monkeypatch.setattr(reformatter.ollama, "generate", lambda **kwargs: None)
    return fake


TEXT = " ".join(f"Предложение номер {i}." for i in range(400))


def test_chunks_lose_no_words_and_respect_the_limit():
    text = TEXT + " " + "слово " * 1000  # a long run without punctuation
    chunks = reformatter.chunk_transcript(text, max_chars=500)
    assert " ".join(chunks).split() == text.split()
    assert max(len(chunk) for chunk in chunks) <= 500


@pytest.mark.parametrize("text", ["", "  \n ", None])
def test_empty_transcript_does_not_call_the_model(fake_ollama, text):
    assert reformatter.reformat_transcript(text) == ""
    assert fake_ollama.calls == []


def test_progress(fake_ollama):
    seen = []
    reformatter.reformat_transcript(TEXT, progress=seen.append)
    total = len(reformatter.chunk_transcript(TEXT))
    assert seen == [i / total for i in range(total)]


def test_prompt_contains_title_and_names(fake_ollama):
    reformatter.reformat_transcript("Текст.", title="Заголовок", names=["Diablo"])
    prompt = fake_ollama.calls[0]["messages"][1]["content"]
    assert "Заголовок" in prompt
    assert "Diablo" in prompt


def test_thinking_is_off(fake_ollama):
    reformatter.reformat_transcript("Текст.")
    assert fake_ollama.calls[0]["think"] is False


@pytest.mark.parametrize("answer", ["коротко", "слишком длинно " * 200])
def test_bad_answers_are_retried_then_the_source_is_kept(fake_ollama, answer):
    source = "Исходный текст. " * 20
    fake_ollama.answer = lambda prompt: answer
    assert reformatter.reformat_transcript(source) == source.strip()
    assert len(fake_ollama.calls) == len(reformatter.TEMPERATURES)


def test_interrupted_run_continues_where_it_stopped(fake_ollama, tmp_path):
    cache = tmp_path / "parts"
    total = len(reformatter.chunk_transcript(TEXT))
    assert total > 1

    def fail_on_second(prompt):
        if len(fake_ollama.calls) == 2:
            raise KeyboardInterrupt
        return prompt.split("\n")[-1]

    fake_ollama.answer = fail_on_second
    with pytest.raises(KeyboardInterrupt):
        reformatter.reformat_transcript(TEXT, cache_dir=cache)

    fake_ollama.calls.clear()
    fake_ollama.answer = lambda prompt: prompt.split("\n")[-1]
    article = reformatter.reformat_transcript(TEXT, cache_dir=cache)
    assert len(fake_ollama.calls) == total - 1
    assert article.split() == TEXT.split()
    assert not cache.exists()
