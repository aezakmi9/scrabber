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
import sys
import time
import tomllib
from collections.abc import Callable
from functools import partial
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
GPU_WAIT_MINUTES = 15

# Called with the current stage and its finished part from 0 to 1, or None if
# that is not known. It may raise Stopped to end the work.
Progress = Callable[[str, float | None], None]


class Stopped(BaseException):
    """The user stopped the work.

    Like KeyboardInterrupt this is not an Exception, so that it is never
    handled as a failed video.
    """


def no_progress(stage: str, fraction: float | None) -> None:
    pass


class YtDlpLogger:
    """Send yt-dlp's messages to the log instead of the screen."""

    def debug(self, message: str) -> None:
        # yt-dlp uses this for normal messages too.
        if not message.startswith("[debug] "):
            log.info(message)

    info = debug

    def warning(self, message: str) -> None:
        log.warning(message)

    def error(self, message: str) -> None:
        log.error(message)


YT_DLP_OPTIONS = {"noplaylist": True, "logger": YtDlpLogger(), "color": "no_color"}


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
    with yt_dlp.YoutubeDL(YT_DLP_OPTIONS) as ydl:
        return ydl.extract_info(url, download=False)


def sponsorblock_steps(categories: list[str]) -> list[dict]:
    """yt-dlp steps that cut the given SponsorBlock categories out of the audio."""
    if not categories:
        return []
    return [
        {"key": "SponsorBlock", "categories": categories, "when": "after_filter"},
        {"key": "ModifyChapters", "remove_sponsor_segments": categories},
    ]


def download_audio(
    url: str,
    data_dir: Path,
    remove_segments: list[str],
    progress: Progress = no_progress,
) -> Path:
    def downloading(status: dict) -> None:
        total = status.get("total_bytes") or status.get("total_bytes_estimate")
        done = status.get("downloaded_bytes")
        progress("Downloading", done / total if done and total else None)

    # No MP3 step: Whisper resamples the audio itself.
    options = YT_DLP_OPTIONS | {
        "format": "bestaudio/best",
        "outtmpl": str(data_dir / "%(id)s.%(ext)s"),
        "noprogress": True,
        "progress_hooks": [downloading],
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


def load_whisper(model_name: str, progress: Progress):
    """Load Whisper, waiting while another program uses the GPU's memory."""
    # Must come after preload_cuda_libs, and is slow, so it is not at the top.
    from faster_whisper import WhisperModel

    give_up = time.monotonic() + GPU_WAIT_MINUTES * 60
    while True:
        progress("Loading Whisper", None)
        try:
            return WhisperModel(model_name, device="cuda", compute_type="float16")
        except RuntimeError as e:
            if "out of memory" not in str(e):
                raise
            if time.monotonic() > give_up:
                raise RuntimeError(
                    "Not enough free GPU memory. Is another program using the GPU?"
                ) from e
        log.warning("Not enough free GPU memory, trying again")
        for _ in range(10):
            # Called every second, so that the user can stop the waiting.
            progress("Waiting for GPU memory", None)
            time.sleep(1)


def transcribe(
    audio: Path,
    model_name: str,
    language: str | None,
    names: list[str],
    progress: Progress = no_progress,
) -> tuple[str, str]:
    """Return (text, language). Whisper's GPU memory is free again afterwards.

    language=None lets Whisper detect it. names are words it should expect.
    """
    preload_cuda_libs()
    model = load_whisper(model_name, progress)
    from faster_whisper import BatchedInferencePipeline

    pipeline = BatchedInferencePipeline(model=model)
    try:
        progress("Preparing the audio", None)
        segments, result = pipeline.transcribe(
            str(audio),
            batch_size=16,
            language=language,
            hotwords=", ".join(names) or None,
            vad_filter=True,
        )
        # segments is a generator: the work happens in this loop.
        texts = []
        for segment in segments:
            texts.append(segment.text.strip())
            progress("Transcribing", min(segment.end / result.duration, 1))
        return " ".join(texts), result.language
    finally:
        # The article model needs this memory. Without it, Ollama puts part
        # of the model on the CPU and becomes many times slower.
        model.model.unload_model()
        del pipeline, model
        gc.collect()


def process_video(
    url: str, redo_article: bool = False, progress: Progress = no_progress
) -> Path:
    config = load_config()
    settings = config["settings"]
    data_dir = ROOT / settings["data_dir"]
    data_dir.mkdir(parents=True, exist_ok=True)

    init_db()
    progress("Reading the video page", None)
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
                url, data_dir, settings.get("remove_segments", []), progress
            )
            transcript, language = transcribe(
                audio, settings["model"], channel.get("lang"), names, progress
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
                progress=partial(progress, "Writing the article"),
            )
            write_atomic(article_path, f"# {info.get('title')}\n\n{article}\n")
    except Exception:
        with get_conn() as conn:
            mark_status(conn, video_id, "failed")
        raise

    with get_conn() as conn:
        mark_status(conn, video_id, "done")
    return article_path


def process_queue(
    videos: list[dict], report: Callable[[int, str, float | None], None]
) -> None:
    """Process several videos. One failure does not stop the others.

    report gets the video's index, its stage and the finished part of that stage.
    The last stage of a video is "Done", or starts with "Failed".
    """
    for index, video in enumerate(videos):
        log.info("=== Video %d/%d: %s", index + 1, len(videos), video["title"])
        try:
            path = process_video(video["url"], progress=partial(report, index))
        except Exception as e:
            log.exception("Failed: %s", video["title"])
            report(index, f"Failed: {e}", None)
        else:
            log.info("Article: %s", path)
            report(index, "Done", 1)


def setup_logging(path: Path | None = None) -> None:
    """Log to a file, or to the terminal without a path."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        filename=path,
        encoding="utf-8" if path else None,
    )
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def print_progress(stage: str, fraction: float | None) -> None:
    """A single line that is updated in place, for the terminal."""
    if sys.stderr.isatty():
        percent = "" if fraction is None else f" {fraction:.0%}"
        print(f"\r\033[K{stage}{percent}", end="", file=sys.stderr, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="YouTube video -> article")
    parser.add_argument("url")
    parser.add_argument("--redo-article", action="store_true")
    args = parser.parse_args()

    setup_logging()
    path = process_video(args.url, args.redo_article, print_progress)
    log.info("Article: %s", path)


if __name__ == "__main__":
    main()
