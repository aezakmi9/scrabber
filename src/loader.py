"""Turn one YouTube video into a transcript and an edited article.

    uv run src/loader.py URL
    uv run src/loader.py URL --redo-article

Each stage writes a file into the data directory and is skipped when that file
already exists, so a failed run can simply be started again.
"""

import argparse
import gc
import json
import logging
import time
import tomllib
from pathlib import Path

import yt_dlp

from c import preload_cuda_libs
from db import get_conn, init_db
from helpers import mark_status, save_transcript, upsert_channel, upsert_video
from reformatter import reformat_transcript, write_atomic

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).with_name("channels.toml")
DOWNLOAD_ATTEMPTS = 4


def load_config() -> dict:
    with CONFIG_PATH.open("rb") as f:
        return tomllib.load(f)


def add_channel(name: str, url: str, lang: str | None, handle: str = "") -> dict:
    """Append a channel to channels.toml, keeping everything already in it."""
    channel = {"name": name, "url": url}
    if lang:
        channel["lang"] = lang
    lines = ["[[channel]]", f"# {handle}"] if handle else ["[[channel]]"]
    # A JSON string is also a valid TOML string.
    lines += [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in channel.items()]

    before = CONFIG_PATH.read_text(encoding="utf-8")
    after = before.rstrip() + "\n\n" + "\n".join(lines) + "\n"
    if tomllib.loads(after).get("channel", [])[-1] != channel:
        raise ValueError("could not add the channel to channels.toml")
    write_atomic(CONFIG_PATH, after)
    return channel


def find_channel(config: dict, info: dict) -> dict:
    """The video's channel from channels.toml, or {} if it is not there."""
    urls = {
        (info.get(key) or "").lower().rstrip("/")
        for key in ("uploader_url", "channel_url")
    }
    for channel in config.get("channel", []):
        if channel["url"].lower().rstrip("/") in urls:
            return channel
    return {}


def fetch_info(url: str) -> dict:
    with yt_dlp.YoutubeDL({"noplaylist": True}) as ydl:
        return ydl.extract_info(url, download=False)


def sponsorblock_steps(categories: list[str]) -> list[dict]:
    """yt-dlp steps that cut the given SponsorBlock categories out of the audio."""
    if not categories:
        return []
    return [
        {"key": "SponsorBlock", "categories": categories, "when": "after_filter"},
        {"key": "ModifyChapters", "remove_sponsor_segments": categories},
    ]


def download_audio(url: str, data_dir: Path, remove_segments: list[str]) -> Path:
    # No MP3 step: Whisper resamples the audio itself.
    options = {
        "format": "bestaudio/best",
        "outtmpl": str(data_dir / "%(id)s.%(ext)s"),
        "noplaylist": True,
    }
    # YouTube answers 403 at random. Asking again gives a fresh download link.
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        # An ad in the text is better than no text: if SponsorBlock is down,
        # the last attempt works without it.
        last = attempt == DOWNLOAD_ATTEMPTS
        steps = sponsorblock_steps([] if last else remove_segments)
        try:
            with yt_dlp.YoutubeDL(options | {"postprocessors": steps}) as ydl:
                info = ydl.extract_info(url, download=True)
            return Path(info["requested_downloads"][0]["filepath"])
        except yt_dlp.utils.DownloadError:
            if last:
                raise
            log.warning("Download attempt %d failed, trying again", attempt)
            time.sleep(5 * attempt)


def transcribe(
    audio: Path, model_name: str, language: str | None, names: list[str]
) -> tuple[str, str]:
    """Return (text, language). Whisper's GPU memory is free again afterwards.

    language=None lets Whisper detect it. names are words it should expect.
    """
    preload_cuda_libs()
    # Must come after the preload, and is slow, so it is not imported at the top.
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    model = WhisperModel(model_name, device="cuda", compute_type="float16")
    pipeline = BatchedInferencePipeline(model=model)
    try:
        segments, result = pipeline.transcribe(
            str(audio),
            batch_size=16,
            language=language,
            hotwords=", ".join(names) or None,
            log_progress=True,
            vad_filter=True,
        )
        # segments is a generator: the work happens in this line.
        text = " ".join(s.text.strip() for s in segments)
        return text, result.language
    finally:
        # The article model needs this memory. Without it, Ollama puts part
        # of the model on the CPU and becomes many times slower.
        model.model.unload_model()
        del pipeline, model
        gc.collect()


def process_video(url: str, redo_article: bool = False) -> Path:
    config = load_config()
    settings = config["settings"]
    data_dir = ROOT / settings["data_dir"]
    data_dir.mkdir(parents=True, exist_ok=True)

    init_db()
    info = fetch_info(url)
    video_id = info["id"]
    channel = find_channel(config, info)
    names = channel.get("names", [])
    with get_conn() as conn:
        upsert_channel(conn, info)
        upsert_video(conn, info)

    transcript_path = data_dir / f"{video_id}.txt"
    article_path = data_dir / f"{video_id}.article.md"

    try:
        if transcript_path.exists():
            log.info("Transcript exists, skipping download and Whisper")
            transcript = transcript_path.read_text(encoding="utf-8")
        else:
            audio = download_audio(
                url, data_dir, settings.get("remove_segments", [])
            )
            transcript, language = transcribe(
                audio, settings["model"], channel.get("lang"), names
            )
            with get_conn() as conn:
                save_transcript(
                    conn, video_id, transcript, language, settings["model"]
                )
            write_atomic(transcript_path, transcript)
            # Only now: if transcribing fails, a retry can reuse the audio.
            audio.unlink(missing_ok=True)

        if article_path.exists() and not redo_article:
            log.info("Article exists, skipping (use --redo-article to redo it)")
        else:
            article = reformat_transcript(
                transcript,
                title=info.get("title") or "",
                names=names,
                model=settings["article_model"],
                cache_dir=data_dir / f"{video_id}.parts",
            )
            write_atomic(article_path, f"# {info.get('title')}\n\n{article}\n")
    except Exception:
        with get_conn() as conn:
            mark_status(conn, video_id, "failed")
        raise

    with get_conn() as conn:
        mark_status(conn, video_id, "done")
    return article_path


def process_queue(videos: list[dict]) -> None:
    """Process several videos. One failure does not stop the others."""
    failed = []
    for number, video in enumerate(videos, 1):
        log.info("=== Video %d/%d: %s", number, len(videos), video["title"])
        try:
            log.info("Article: %s", process_video(video["url"]))
        except Exception:
            log.exception("Failed: %s", video["title"])
            failed.append(video["title"])

    log.info("Finished: %d done, %d failed", len(videos) - len(failed), len(failed))
    for title in failed:
        log.info("  failed: %s", title)


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main() -> None:
    parser = argparse.ArgumentParser(description="YouTube video -> article")
    parser.add_argument("url")
    parser.add_argument("--redo-article", action="store_true")
    args = parser.parse_args()

    setup_logging()
    path = process_video(args.url, args.redo_article)
    log.info("Article: %s", path)


if __name__ == "__main__":
    main()
