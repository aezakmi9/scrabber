"""Find a channel's videos and apply the rules from channels.toml."""

import logging
import re
from datetime import UTC, datetime
from urllib.parse import urlencode
from urllib.request import urlopen

import feedparser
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


def videos_url(url: str) -> str:
    """The "Videos" tab of a channel, for a link to any of its tabs."""
    tabs = "videos|featured|streams|shorts|playlists|community|posts|about"
    url = re.split("[?#]", url.strip())[0].rstrip("/")
    return re.sub(f"/({tabs})$", "", url) + "/videos"


def search_channels(query: str, limit: int = 20) -> list[dict]:
    """Find channels by name, or the one channel for a link or an @handle."""
    query = query.strip()
    if query.startswith("@") and " " not in query:
        query = f"https://www.youtube.com/{query}"
    if "youtube.com/" in query:
        found = [list_videos(videos_url(query), 1)]
    else:
        # This "sp" value is YouTube's own search filter "Type: Channel".
        params = urlencode({"search_query": query, "sp": "EgIQAg=="})
        url = f"https://www.youtube.com/results?{params}"
        found = list_videos(url, limit)["entries"]
    return [
        {
            "name": c.get("channel") or c.get("title") or c["channel_id"],
            "handle": c.get("uploader_id") or "",
            "channel_url": c["channel_url"],
            "uploader_url": c.get("uploader_url"),
            "followers": c.get("channel_follower_count"),
            "description": " ".join((c.get("description") or "").split()),
        }
        for c in found
        if c.get("channel_url")
    ]


def guess_language(titles: list[str]) -> str | None:
    """"ru" for mostly Russian titles, else None: Whisper detects the language."""
    # Count titles, not letters: Russian titles can be full of English names.
    russian = [t for t in titles if re.search("[а-яё]{3}", t.lower())]
    # Letters that Ukrainian, Belarusian, Serbian and Macedonian have.
    other = [t for t in titles if re.search("[іїєґўјљњћђџ]", t.lower())]
    return "ru" if len(russian) > len(titles) / 2 and len(other) <= 1 else None


def add_original_details(found: dict) -> dict:
    """The search result with the channel's original name and its language.

    YouTube translates names and titles in the search, but not in the RSS feed.
    """
    channel_id = found["channel_url"].rsplit("/", 1)[-1]
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    try:
        with urlopen(url, timeout=10) as response:
            feed = feedparser.parse(response.read())
    except OSError:
        return found | {"lang": None}
    return found | {
        "name": feed.feed.get("title") or found["name"],
        "lang": guess_language([entry.title for entry in feed.entries]),
    }


def refresh_channel(channel: dict, limit: int) -> list[dict]:
    """Store the newest `limit` videos and return all known ones, newest first."""
    url = videos_url(channel["url"])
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
