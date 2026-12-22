import asyncio
import threading
import time

import pytest

import tui
from db import get_conn
from helpers import get_channel_videos, mark_status, upsert_channel, upsert_video


@pytest.fixture
def picker(channel, monkeypatch):
    with get_conn() as conn:
        upsert_channel(conn, {"channel_id": "UC1", "channel": "Test"})
        for video_id, title, minutes in [
            ("a", "Diablo [обзор]", 60),
            ("b", "Новости", 30),
            ("short", "Короткое", 1),
        ]:
            info = {"id": video_id, "title": title, "duration": minutes * 60}
            upsert_video(conn, info | {"channel_id": "UC1"})

    def refresh(channel, limit):
        with get_conn() as conn:
            return [dict(row) for row in get_channel_videos(conn, "UC1")]

    monkeypatch.setattr(tui, "refresh_channel", refresh)
    return lambda: tui.VideoPicker([channel])


def run(app, *keys, check=None):
    async def scenario():
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press(*keys)
            await pilot.pause()
            if check:
                check(app)

    asyncio.run(scenario())


def statuses():
    with get_conn() as conn:
        return dict(tuple(r) for r in conn.execute("SELECT video_id, status FROM videos"))


def finish(video_id):
    with get_conn() as conn:
        mark_status(conn, video_id, "done")


def test_choose_and_transcribe(picker, monkeypatch):
    seen = []

    def process_queue(videos, report):
        seen.extend(v["video_id"] for v in videos)
        assert statuses() == {"a": "selected", "b": "selected", "short": "pending"}
        report(0, "Transcribing", 0.5)
        finish("a")
        report(0, "Done", 1)
        report(1, "Failed: broken", None)

    monkeypatch.setattr(tui, "process_queue", process_queue)
    app = picker()

    async def scenario():
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("space", "down", "enter", "t")
            await app.workers.wait_for_complete()
            await pilot.pause()
            screen = app.screen
            assert screen.stages == ["Done", "Failed: broken"]
            assert screen.finished
            await pilot.press("escape")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not isinstance(app.screen, tui.QueueScreen)
            assert list(app.chosen) == ["b"]  # still to do, so ticked again

    asyncio.run(scenario())
    assert seen == ["a", "b"]


@pytest.mark.parametrize("key", ["s", "q"])
def test_stop_or_quit_while_working(picker, monkeypatch, key):
    ended = threading.Event()

    def process_queue(videos, report):
        try:
            for _ in range(1000):
                report(0, "Transcribing", 0.5)
                time.sleep(0.01)
        finally:
            ended.set()

    monkeypatch.setattr(tui, "process_queue", process_queue)
    app = picker()

    async def scenario():
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("space", "t")
            await pilot.pause(0.1)
            bar = app.screen.query_one(tui.ProgressBar)
            assert bar.percentage == 0.5
            assert bar.query_one("#bar").size.height == 1  # really visible
            await pilot.press("escape")  # only works when finished
            assert isinstance(app.screen, tui.QueueScreen)
            await pilot.press(key)
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.is_running == (key == "s")

    asyncio.run(scenario())
    assert ended.is_set()


def test_list_is_usable_right_after_the_queue(picker, monkeypatch):
    monkeypatch.setattr(tui, "process_queue", lambda videos, report: finish("a"))
    app = picker()

    async def scenario():
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("space", "t")
            await app.workers.wait_for_complete()
            await pilot.pause()
            # From here on YouTube answers slowly.
            monkeypatch.setattr(tui, "refresh_channel", lambda *args: time.sleep(1) or [])
            await pilot.press("escape", "space", "down", "space")
            await pilot.pause()
            assert list(app.chosen) == ["b"]  # "a" is done, so it is locked

    asyncio.run(scenario())


def test_enter_in_the_queue_does_not_change_the_list_behind_it(picker, monkeypatch):
    monkeypatch.setattr(tui, "process_queue", lambda videos, report: None)
    app = picker()

    async def scenario():
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("space", "t")
            await app.workers.wait_for_complete()
            await pilot.press("enter")
            await pilot.pause()
            assert list(app.chosen) == ["a"]

    asyncio.run(scenario())


@pytest.mark.parametrize("keys", [["a"], ["space", "t"]])
def test_videos_may_arrive_while_another_screen_is_open(picker, monkeypatch, keys):
    monkeypatch.setattr(tui, "process_queue", lambda videos, report: None)
    app = picker()

    async def scenario():
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            answer = threading.Event()
            refresh = tui.refresh_channel

            def slow(channel, limit):
                answer.wait(5)
                return refresh(channel, limit)

            monkeypatch.setattr(tui, "refresh_channel", slow)
            await pilot.press("r", *keys)
            await pilot.pause()
            assert len(app.screen_stack) == 2
            answer.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert app.table.row_count == 2

    asyncio.run(scenario())


def test_quit_changes_nothing(picker):
    run(picker(), "space", "q")
    assert set(statuses().values()) == {"pending"}


def test_nothing_chosen_keeps_the_app_open(picker):
    run(picker(), "t", check=lambda app: _assert(app.is_running))


def test_filtered_videos_can_be_shown(picker):
    run(picker(), check=lambda app: _assert(app.table.row_count == 2))
    run(picker(), "h", check=lambda app: _assert(app.table.row_count == 3))


def test_search(picker):
    # "q" and "t" are typed into the search box instead of quitting or starting.
    run(picker(), "slash", *"diablo", check=lambda a: _assert(a.table.row_count == 1))
    run(picker(), "slash", *"qt", check=lambda a: _assert(a.table.row_count == 0))


def test_unfinished_videos_are_ticked_again_and_done_ones_are_locked(picker):
    with get_conn() as conn:
        mark_status(conn, "a", "done")
        mark_status(conn, "b", "selected")
    run(picker(), "space", check=lambda app: _assert(list(app.chosen) == ["b"]))


def _assert(condition):
    assert condition


@pytest.mark.parametrize(
    ("seconds", "text"), [(None, "?"), (59, "0:59"), (3600, "1:00:00"), (5198, "1:26:38")]
)
def test_format_duration(seconds, text):
    assert tui.format_duration(seconds) == text
