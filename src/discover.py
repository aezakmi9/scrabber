"""Find a channel's videos and apply the rules from channels.toml."""

import logging
from datetime import UTC, datetime

import yt_dlp

from db import get_conn
from helpers import get_channel_videos, upsert_channel, upsert_video

# yt-dlp would otherwise print over the TUI. Errors still arrive as exceptions.
silent = logging.getLogger(f"{__name__}.silent")
silent.addHandler(logging.NullHandler())
silent.propagate = False

# Not possible to download (yet, or without a paid membership).
SKIP_LIVE = {"is_live", "is_upcoming"}
SKIP_AVAILABILITY = {"subscriber_only", "premium_only", "private"}


def list_videos(url: str, limit: int, lang: str | None = None) -> dict:
    """The channel info, with its newest videos in "entries"."""
    extractor_args = {"youtubetab": {"approximate_date": [""]}}
    if lang:
        extractor_args["youtube"] = {"lang": [lang]}
    options = {
        "extract_flat": "in_playlist",
        "playlistend": limit,
        "extractor_args": extractor_args,
        "logger": silent,
        "color": "no_color",
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    info["entries"] = list(info["entries"])
    return info


def refresh_channel(channel: dict, limit: int) -> list[dict]:
    """Store the newest `limit` videos and return all known ones, newest first."""
    url = channel["url"].rstrip("/").removesuffix("/videos") + "/videos"
    info = list_videos(url, limit)
    titles = {}
    if channel.get("lang"):
        # YouTube translates titles to English, unless asked for the language.
        # But yt-dlp only understands English dates ("2 days ago"), so the
        # titles need a request of their own.
        localized = list_videos(url, limit, channel["lang"])
        titles = {e["id"]: e["title"] for e in localized["entries"]}

    with get_conn() as conn:
        upsert_channel(conn, info)
        for entry in info["entries"]:
            if (
                entry.get("live_status") in SKIP_LIVE
                or entry.get("availability") in SKIP_AVAILABILITY
            ):
                continue
            timestamp = entry.get("timestamp")
            date = (
                datetime.fromtimestamp(timestamp, UTC).strftime("%Y%m%d")
                if timestamp
                else None
            )
            upsert_video(
                conn,
                entry
                | {
                    "title": titles.get(entry["id"], entry["title"]),
                    "channel_id": info["channel_id"],
                    "upload_date": date,
                },
            )
        return [dict(row) for row in get_channel_videos(conn, info["channel_id"])]


def _contains_any(title: str, words: list[str]) -> bool:
    return any(word.casefold() in title.casefold() for word in words)


def is_hidden(channel: dict, video: dict) -> bool:
    """True if the `exclude` or `min_minutes` rule filters the video out."""
    too_short = (
        video["duration"] is not None
        and video["duration"] < channel.get("min_minutes", 0) * 60
    )
    return too_short or _contains_any(video["title"], channel.get("exclude", []))


def is_starred(channel: dict, video: dict) -> bool:
    """True if the title has one of the `include` keywords."""
    return _contains_any(video["title"], channel.get("include", []))
