from ollama import chat

def reformat_transcript(raw_transcript: str) -> str:
    response = chat(
        model="qwen3:8b-16k",
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a professional editor. Reformat the following "
                    "raw transcript into a readable, article-style piece. "
                    "Preserve all factual information. Fix disfluencies, "
                    "add paragraph breaks, and use clear section headings "
                    "where appropriate. Do not add new facts or opinions."
                ),
            },
            {"role": "user", "content": raw_transcript},
        ],
        options={
            "temperature": 0.2,   # low temperature for faithful reformatting
            "num_ctx": 16384,     # explicitly request the 16k window
        },
    )
    return response["message"]["content"]