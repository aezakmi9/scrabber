import pytest

import discover


def video(title="Видео", duration=600):
    return {"title": title, "duration": duration}


@pytest.mark.parametrize(
    ("item", "hidden"),
    [
        (video(), False),
        (video(duration=179), True),
        (video(duration=180), False),
        (video(duration=None), False),
        (video(title="Большой СТРИМ"), True),
    ],
)
def test_hidden(channel, item, hidden):
    assert discover.is_hidden(channel, item) is hidden


def test_starred(channel):
    assert discover.is_starred(channel, video("Diablo (Обзор)"))
    assert not discover.is_starred(channel, video("Новости"))


def test_rules_are_optional():
    assert not discover.is_hidden({}, video(duration=1))
    assert not discover.is_starred({}, video())


def entry(video_id, title, day, **extra):
    timestamp = 1_797_811_200 + day * 86_400  # day 0 is 2026-12-21
    return {"id": video_id, "title": title, "duration": 600, "timestamp": timestamp} | extra


def test_refresh(channel, monkeypatch):
    listed = [entry("a", "Old", 0), entry("live", "Live", 0, live_status="is_live")]

    def list_videos(url, limit, lang=None):
        assert url == "https://www.youtube.com/@Test/videos"
        # Localised lists have translated titles but no dates.
        entries = [e | {"title": "RU " + e["title"], "timestamp": None} for e in listed]
        return {"channel_id": "UC1", "entries": entries if lang else listed}

    monkeypatch.setattr(discover, "list_videos", list_videos)
    videos = discover.refresh_channel(channel, 50)
    assert [(v["title"], v["upload_date"]) for v in videos] == [("RU Old", "20261221")]

    listed.insert(0, entry("b", "New", 1))
    videos = discover.refresh_channel(channel, 50)
    assert [v["video_id"] for v in videos] == ["b", "a"]
