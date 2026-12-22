import asyncio
import io

import pytest

import discover
import loader
import tui

FOUND = {
    "name": 'Игры "[red]"',
    "handle": "@games",
    "channel_url": "https://www.youtube.com/channel/UCgames",
    "uploader_url": "https://www.youtube.com/@games",
    "followers": 515_000,
    "description": "Все про игры",
}


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/@Test",
        "https://www.youtube.com/@Test/",
        "https://www.youtube.com/@Test/videos",
        "https://www.youtube.com/@Test/featured?si=abc",
        "https://www.youtube.com/@Test?si=abc",
    ],
)
def test_videos_url(url):
    assert discover.videos_url(url) == "https://www.youtube.com/@Test/videos"


@pytest.mark.parametrize(
    ("query", "url"),
    [
        ("@Test", "https://www.youtube.com/@Test/videos"),
        ("https://youtube.com/@Test", "https://youtube.com/@Test/videos"),
        (
            "two games",
            "https://www.youtube.com/results?search_query=two+games&sp=EgIQAg%3D%3D",
        ),
    ],
)
def test_search_by_name_handle_or_link(monkeypatch, query, url):
    raw = {"channel": "Test", "channel_url": "u", "description": "a\n b"}
    asked = []

    def list_videos(url, limit, lang=None):
        asked.append(url)
        return raw | {"entries": [raw, {"title": "not a channel"}]}

    monkeypatch.setattr(discover, "list_videos", list_videos)
    found = discover.search_channels(query)
    assert asked == [url]
    assert [(c["name"], c["description"]) for c in found] == [("Test", "a b")]


@pytest.mark.parametrize(
    ("titles", "language"),
    [
        (["Обзор GTA 6", "Самая ожидаемая игра"], "ru"),
        (["Анонс Tainted Grail: A King Foretold, Star Wars: KOTOR без ИИ"], "ru"),
        (["Why does everything run on Linux?"], None),
        (["Найкращі ігри року", "Що відомо про новинки"], None),
        ([], None),
    ],
)
def test_guess_language(titles, language):
    assert discover.guess_language(titles) == language


FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Игры</title>
<entry><title>Новости недели</title></entry></feed>"""


def test_original_name_and_language_come_from_the_feed(monkeypatch):
    asked = []

    def urlopen(url, timeout):
        asked.append(url)
        return io.BytesIO(FEED.encode())

    monkeypatch.setattr(discover, "urlopen", urlopen)
    found = discover.add_original_details(FOUND | {"name": "Games"})
    assert asked == ["https://www.youtube.com/feeds/videos.xml?channel_id=UCgames"]
    assert (found["name"], found["lang"]) == ("Игры", "ru")


def test_channel_can_be_added_without_the_feed(monkeypatch):
    def urlopen(url, timeout):
        raise OSError("offline")

    monkeypatch.setattr(discover, "urlopen", urlopen)
    assert discover.add_original_details(FOUND) == FOUND | {"lang": None}


def test_add_channel_keeps_the_file_and_escapes_the_name():
    name = 'A "quoted" \\ name'
    loader.add_channel(name, "https://a", "ru", "@a")
    loader.add_channel("B", "https://b", None)
    assert "# a comment" in loader.CONFIG_PATH.read_text(encoding="utf-8")
    assert loader.load_config()["channel"] == [
        {"name": name, "url": "https://a", "lang": "ru"},
        {"name": "B", "url": "https://b"},
    ]


def add_in_tui(monkeypatch, channels, *keys):
    loaded = []

    def refresh(channel, limit):
        loaded.append(channel["name"])
        return []

    monkeypatch.setattr(tui, "refresh_channel", refresh)
    monkeypatch.setattr(tui, "search_channels", lambda query: [FOUND])
    monkeypatch.setattr(tui, "add_original_details", lambda c: c | {"lang": "ru"})
    app = tui.VideoPicker(channels)

    async def scenario():
        async with app.run_test() as pilot:
            for key in keys:
                await pilot.press(key)
                await app.workers.wait_for_complete()
                await pilot.pause()
            await pilot.pause()
            assert app.query_one(tui.Tabs).tab_count == len(app.channels)
            assert app.query_one(tui.Tabs).active == f"channel-{app.current}"
            assert not isinstance(app.screen, tui.ChannelSearch)

    asyncio.run(scenario())
    return app, loaded


def test_add_a_channel(monkeypatch, channel):
    # "q" and "t" must be typed, not quit the app or start transcribing.
    app, loaded = add_in_tui(monkeypatch, [channel], "a", "q", "t", "enter", "enter")
    assert loaded == [channel["name"], FOUND["name"]]
    assert app.current == 1
    saved = {"name": FOUND["name"], "url": FOUND["channel_url"], "lang": "ru"}
    assert loader.load_config()["channel"] == [saved]


def test_first_channel_is_asked_for(monkeypatch):
    app, loaded = add_in_tui(monkeypatch, [], "x", "enter", "enter")
    assert loaded == [FOUND["name"]]
    assert app.current == 0


def test_known_channel_is_not_added_twice(monkeypatch, channel):
    channels = [channel, {"name": "Games", "url": "https://www.youtube.com/@Games"}]
    app, _ = add_in_tui(monkeypatch, channels, "a", "x", "enter", "enter")
    assert len(app.channels) == 2
    assert app.current == 1
    assert "channel" not in loader.load_config()


def test_closing_adds_nothing(monkeypatch, channel):
    app, _ = add_in_tui(monkeypatch, [channel], "a", "x", "enter", "escape")
    assert app.channels == [channel]


@pytest.mark.parametrize(
    ("count", "text"),
    [(None, "?"), (13, "13"), (1510, "1.51K"), (515_000, "515K"), (21_500_000, "21.5M")],
)
def test_format_followers(count, text):
    assert tui.format_followers(count) == text
