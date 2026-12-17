
import re
import logging

from concurrent.futures import ThreadPoolExecutor
from ollama import chat

log = logging.getLogger(__name__)

MODEL = "qwen3:4b"
MAX_CHARS = 6000
NUM_CTX = 8192
TEMPERATURE = 0.1
TAIL_WORDS = 80
WORKERS = 2

SYSTEM_PROMPT = """
Отредактируй русскую расшифровку видео.

Правила:
- Сохрани все факты и смысл.
- Исправь грамматические ошибки.
- Удали слова-паразиты и лишние повторы.
- Раздели текст на абзацы.
- Добавь подзаголовки, если необходимо.
- Не добавляй новые факты.
- Не пересказывай предыдущий контекст.
- Не добавляй вступление или заключение от себя.
- Верни только отредактированный текст.
"""


def chunk_transcript(
    text: str,
    max_chars: int = MAX_CHARS
) -> list[str]:

    sentences = re.split(r"(?<=[.!?])\s+|\n+", text)

    chunks = []
    current = []
    current_length = 0

    for sentence in sentences:
        sentence = sentence.strip()

        if not sentence:
            continue

        # Handle unusually long sentences.
        pieces = [
            sentence[i:i + max_chars]
            for i in range(0, len(sentence), max_chars)
        ]

        for piece in pieces:
            if current_length + len(piece) + 1 > max_chars:
                if current:
                    chunks.append(" ".join(current))

                current = []
                current_length = 0

            current.append(piece)
            current_length += len(piece) + 1

    if current:
        chunks.append(" ".join(current))

    return chunks


def _reformat_chunk(job: tuple) -> str:
    index, chunk, previous_tail = job

    prompt = chunk

    if previous_tail:
        prompt = (
            "Предыдущий контекст "
            "(не включай его в результат):\n"
            f"{previous_tail}\n\n"
            "Текст для редактирования:\n"
            f"{chunk}"
        )

    response = chat(
        model=MODEL,
        messages=[
            {
                "role": "system",
                "content": SYSTEM_PROMPT
            },
            {
                "role": "user",
                "content": prompt
            },
        ],
        think=False,
        keep_alive="30m",
        options={
            "temperature": TEMPERATURE,
            "num_ctx": NUM_CTX,
        },
    )

    duration = response.eval_duration or 0
    tokens = response.eval_count or 0

    speed = (
        tokens / (duration / 1e9)
        if duration else 0
    )

    if response.done_reason == "length":
        log.warning(
            "Chunk %d may be truncated", index + 1
        )

    log.info(
        "Chunk %d completed: %.1f tokens/sec",
        index + 1,
        speed
    )

    return response.message.content.strip()


def reformat_transcript(
    raw_transcript: str,
    max_chars: int = MAX_CHARS
) -> str:

    if not raw_transcript or not raw_transcript.strip():
        return ""

    chunks = chunk_transcript(
        raw_transcript,
        max_chars
    )

    jobs = []

    for index, chunk in enumerate(chunks):

        previous_tail = (
            " ".join(
                chunks[index - 1].split()[-TAIL_WORDS:]
            )
            if index > 0 else ""
        )

        jobs.append(
            (index, chunk, previous_tail)
        )

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        sections = list(
            executor.map(_reformat_chunk, jobs)
        )

    return "\n\n".join(sections)
