"""
transcript_reformatter.py

Reformat raw YouTube transcripts into readable Russian articles using a
local Qwen3 model served by Ollama.

Usage:
    from transcript_reformatter import reformat_transcript

    article = reformat_transcript(raw_transcript)
    with open("article.txt", "w", encoding="utf-8") as f:
        f.write(article)
"""

import re
import logging
from ollama import chat

log = logging.getLogger(__name__)

MODEL = "qwen3:8b-16k"
MAX_CHARS = 30000          # ~7–8k tokens; safe inside num_ctx=16384
TAIL_WORDS = 200           # previous-section context carried between chunks
NUM_CTX = 16384
TEMPERATURE = 0.2

SYSTEM_PROMPT = (
    "You are a professional editor. The transcript below is in Russian. "
    "Reformat it into a readable, article-style piece IN RUSSIAN. "
    "Do not translate the content. Preserve all factual information. "
    "Fix disfluencies, add paragraph breaks, and use clear section "
    "headings where appropriate. Do not add new facts or opinions. "
    "Do not write a conclusion unless the transcript itself concludes."
)


def chunk_transcript(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """
    Split a transcript into chunks of <= max_chars, breaking on paragraph
    boundaries first, then sentences. Never cuts mid-sentence unless a
    single sentence itself exceeds max_chars.
    """
    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    chunks: list[str] = []
    current = ""

    for para in paragraphs:
        if len(current) + len(para) + 1 <= max_chars:
            current = f"{current}\n{para}".strip()
            continue

        # Paragraph doesn't fit — flush what we have.
        if current:
            chunks.append(current)
            current = ""

        # A single paragraph may itself be longer than max_chars.
        if len(para) > max_chars:
            sentences = re.split(r"(?<=[.!?])\s+", para)
            for sent in sentences:
                if len(current) + len(sent) + 1 <= max_chars:
                    current = f"{current} {sent}".strip()
                else:
                    if current:
                        chunks.append(current)
                    current = sent
        else:
            current = para

    if current:
        chunks.append(current)

    return chunks


def _reformat_chunk(chunk: str, is_first: bool, previous_tail: str) -> str:
    """Send one chunk to the model, optionally with continuity context."""
    parts: list[str] = []
    if not is_first:
        parts.append(
            "This continues an article (in Russian). Here is the end of the "
            f"previous section for context (do NOT repeat it):\n\n{previous_tail}\n\n"
            "Continue from here in Russian without re-introducing the topic:"
        )
    parts.append(chunk)

    response = chat(
        model=MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(parts) + "\n/no_think"},
        ],
        think=False,                       # disable Qwen3's <think> block
        options={
            "temperature": TEMPERATURE,
            "num_ctx": NUM_CTX,
        },
    )
    return response["message"]["content"].strip()


def reformat_transcript(raw_transcript: str, max_chars: int = MAX_CHARS) -> str:
    """
    Reformat a raw transcript into a readable Russian article.

    Short transcripts are sent in a single request. Longer ones are split
    into chunks; each chunk receives the tail of the previous chunk's output
    as continuity context so the article flows instead of restarting.
    """
    if not raw_transcript or not raw_transcript.strip():
        return ""

    if len(raw_transcript) <= max_chars:
        log.info("Reformatting transcript in a single pass (%d chars)", len(raw_transcript))
        return _reformat_chunk(raw_transcript, is_first=True, previous_tail="")

    chunks = chunk_transcript(raw_transcript, max_chars)
    log.info("Reformatting transcript in %d chunks", len(chunks))

    sections: list[str] = []
    previous_tail = ""

    for i, chunk in enumerate(chunks):
        out = _reformat_chunk(chunk, is_first=(i == 0), previous_tail=previous_tail)
        sections.append(out)

        # Carry the last ~TAIL_WORDS words of the output into the next chunk.
        words = out.split()
        previous_tail = " ".join(words[-TAIL_WORDS:])

        log.info("Chunk %d/%d done (%d chars)", i + 1, len(chunks), len(out))

    return "\n\n".join(sections)