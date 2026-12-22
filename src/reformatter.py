"""Edit a raw transcript into an article with a local Ollama model."""

import hashlib
import logging
import re
import shutil
import textwrap
import time
from collections.abc import Callable
from pathlib import Path

import ollama

log = logging.getLogger(__name__)

# The model must obey think=False. qwen3:4b does not: it writes its reasoning
# into the answer, which is slow and ends up in the article.
MODEL = "gemma4:e4b"
MAX_CHARS = 4000
# The prompt (about 1500 tokens) plus NUM_PREDICT must fit into NUM_CTX,
# otherwise Ollama silently drops the beginning of the text.
NUM_CTX = 6144
NUM_PREDICT = 2500
TAIL_WORDS = 80
# First try, then a retry with a little more randomness.
TEMPERATURES = (0.1, 0.4)
# Edited length / source length. Outside this range the model has summarised
# the text or added something of its own.
MIN_RATIO = 0.5
MAX_RATIO = 1.4

SYSTEM_PROMPT = """
Отредактируй русскую расшифровку видео.

Правила:
- Сохрани все факты и смысл. Не сокращай и не пересказывай.
- Исправь грамматические ошибки.
- Расшифровка сделана автоматически: исправь неверно распознанные названия, если правильное название понятно из заголовка видео, списка названий или контекста.
- Список названий нужен только для исправления ошибок. Не добавляй названия, о которых в тексте не говорится.
- Удали слова-паразиты и лишние повторы.
- Раздели текст на абзацы.
- Добавь подзаголовки, если необходимо, в формате "## Подзаголовок".
- Не добавляй новые факты.
- Не включай в ответ заголовок видео, список названий и предыдущий контекст.
- Не добавляй вступление или заключение от себя.
- Верни только отредактированный текст.
"""


def write_atomic(path: Path, text: str) -> None:
    """Write via a temporary file, so a crash never leaves half a file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def chunk_transcript(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """Split into chunks of at most max_chars, at sentence ends if possible."""
    chunks = []
    current = ""

    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        # Whisper sometimes gives very long unpunctuated runs: split at words.
        for piece in textwrap.wrap(sentence, max_chars, break_on_hyphens=False):
            if current and len(current) + len(piece) + 1 > max_chars:
                chunks.append(current)
                current = piece
            else:
                current = f"{current} {piece}".strip()

    if current:
        chunks.append(current)
    return chunks


def build_prompt(chunk: str, previous_tail: str, title: str, names: list[str]) -> str:
    parts = []
    if title:
        parts.append(f"Заголовок видео: {title}")
    if names:
        parts.append(f"Список названий: {', '.join(names)}")
    if previous_tail:
        parts.append(
            f"Предыдущий контекст (не включай его в результат):\n{previous_tail}"
        )
    parts.append(f"Текст для редактирования:\n{chunk}")
    return "\n\n".join(parts)


def edit_chunk(chunk: str, prompt: str, model: str, label: str) -> str | None:
    """Return the edited chunk, or None if no attempt gave a usable result."""
    for temperature in TEMPERATURES:
        started = time.monotonic()
        response = ollama.chat(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            think=False,
            keep_alive="5m",
            options={
                "temperature": temperature,
                "num_ctx": NUM_CTX,
                "num_predict": NUM_PREDICT,
            },
        )
        text = (response.message.content or "").strip()
        ratio = len(text) / len(chunk)
        tokens = response.eval_count or 0
        seconds = (response.eval_duration or 0) / 1e9
        log.info(
            "Chunk %s: %.0f s, %d tokens, %.0f tokens/s, length ratio %.2f",
            label,
            time.monotonic() - started,
            tokens,
            tokens / seconds if seconds else 0,
            ratio,
        )
        if response.done_reason != "length" and MIN_RATIO <= ratio <= MAX_RATIO:
            return text
        log.warning(
            "Chunk %s rejected (done_reason=%s, length ratio %.2f)",
            label,
            response.done_reason,
            ratio,
        )
    return None


def reformat_transcript(
    raw_transcript: str,
    title: str = "",
    names: list[str] | None = None,
    model: str = MODEL,
    cache_dir: Path | None = None,
    progress: Callable[[float], None] = lambda fraction: None,
) -> str:
    """Edit the whole transcript.

    With cache_dir, finished chunks are kept there until the article is
    complete, so an interrupted run continues where it stopped.
    progress is called with the finished part, from 0 to 1, before every chunk.
    """
    chunks = chunk_transcript(raw_transcript or "")
    if not chunks:
        return ""
    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)

    sections = []
    try:
        # One at a time: Ollama handles a single request at once by default.
        for index, chunk in enumerate(chunks):
            progress(index / len(chunks))
            label = f"{index + 1}/{len(chunks)}"
            tail = " ".join(chunks[index - 1].split()[-TAIL_WORDS:]) if index else ""
            prompt = build_prompt(chunk, tail, title, names or [])

            cached = None
            if cache_dir:
                key = hashlib.sha256(
                    f"{model}\0{SYSTEM_PROMPT}\0{prompt}".encode()
                ).hexdigest()
                cached = cache_dir / f"{key[:16]}.md"
                if cached.exists():
                    log.info("Chunk %s: already done", label)
                    sections.append(cached.read_text(encoding="utf-8"))
                    continue

            edited = edit_chunk(chunk, prompt, model, label)
            if edited is None:
                log.warning("Chunk %s: keeping the unedited text", label)
                edited = chunk
            elif cached:
                write_atomic(cached, edited)
            sections.append(edited)
    finally:
        # Give the GPU memory back, so Whisper can use it for the next video.
        try:
            ollama.generate(model=model, keep_alive=0)
        except Exception as e:
            log.warning("Could not unload %s: %s", model, e)

    if cache_dir:
        shutil.rmtree(cache_dir)
    return "\n\n".join(sections)
