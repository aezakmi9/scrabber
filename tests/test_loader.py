import pytest
import yt_dlp

import loader
from db import get_conn

URL = "https://www.youtube.com/watch?v=vid1"


@pytest.fixture
def pipeline(project, channel, monkeypatch):
    """process_video with the network, Whisper and Ollama replaced."""
    audio = project / "data" / "vid1.webm"
    calls = {}

    def download(url, data_dir, remove_segments, progress):
        progress("Downloading", 0.5)
        calls["removed"] = remove_segments
        audio.write_bytes(b"audio")
        return audio

    def transcribe(path, model, language, names, progress):
        calls["whisper"] = (language, names)
        return "текст", "ru"

    def reformat(text, **kwargs):
        calls["article_names"] = kwargs["names"]
        return f"статья: {text}"

    config = {
        "settings": {
            "model": "whisper",
            "data_dir": "data",
            "article_model": "llm",
            "remove_segments": ["sponsor"],
        },
        "channel": [channel],
    }
    info = {
        "id": "vid1",
        "title": "Название",
        "channel_id": "UC1",
        "uploader_url": "https://www.youtube.com/@test",
        "webpage_url": URL,
    }
    monkeypatch.setattr(loader, "load_config", lambda: config)
    monkeypatch.setattr(loader, "fetch_info", lambda url: info)
    monkeypatch.setattr(loader, "download_audio", download)
    monkeypatch.setattr(loader, "transcribe", transcribe)
    monkeypatch.setattr(loader, "reformat_transcript", reformat)
    calls["audio"] = audio
    return calls


def status():
    with get_conn() as conn:
        return conn.execute("SELECT status FROM videos").fetchone()["status"]


def fail(*args, **kwargs):
    raise RuntimeError("broken")


def test_success(pipeline):
    article = loader.process_video(URL)
    assert article.read_text(encoding="utf-8") == "# Название\n\nстатья: текст\n"
    assert status() == "done"
    assert not pipeline["audio"].exists()


def test_channel_settings_are_used(pipeline):
    loader.process_video(URL)
    assert pipeline["removed"] == ["sponsor"]
    assert pipeline["whisper"] == ("ru", ["Diablo", "Хуанг"])
    assert pipeline["article_names"] == ["Diablo", "Хуанг"]


def test_audio_is_kept_when_whisper_fails(pipeline, monkeypatch):
    monkeypatch.setattr(loader, "transcribe", fail)
    with pytest.raises(RuntimeError):
        loader.process_video(URL)
    assert pipeline["audio"].exists()
    assert status() == "failed"


def test_transcript_is_reused_after_the_article_fails(pipeline, monkeypatch):
    with monkeypatch.context() as broken:
        broken.setattr(loader, "reformat_transcript", fail)
        with pytest.raises(RuntimeError):
            loader.process_video(URL)
    assert status() == "failed"

    monkeypatch.setattr(loader, "download_audio", fail)
    assert loader.process_video(URL).exists()
    assert status() == "done"


def test_queue_continues_after_a_failure(monkeypatch):
    seen = []

    def process(url, progress):
        seen.append(url)
        if url == "bad":
            fail()

    monkeypatch.setattr(loader, "process_video", process)
    reports = []
    videos = [{"url": u, "title": u} for u in ("bad", "good")]
    loader.process_queue(videos, lambda *report: reports.append(report))
    assert seen == ["bad", "good"]
    assert reports == [(0, "Failed: broken", None), (1, "Done", 1)]


def test_stopping_is_not_a_failure(pipeline):
    def stop(index, stage, fraction):
        if stage == "Downloading":
            raise loader.Stopped

    with pytest.raises(loader.Stopped):
        loader.process_queue([{"url": URL, "title": "a"}] * 2, stop)
    assert status() == "pending"


def test_unknown_channel_has_no_settings(channel):
    info = {"uploader_url": "https://www.youtube.com/@Other"}
    assert loader.find_channel({"channel": [channel]}, info) == {}


class FakeYoutubeDL:
    failures = 0
    attempts: list = []  # noqa: RUF012

    def __init__(self, options):
        self.attempts.append(options["postprocessors"])

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download):
        if len(self.attempts) <= self.failures:
            raise yt_dlp.utils.DownloadError("403")
        return {"requested_downloads": [{"filepath": "/audio.webm"}]}


@pytest.fixture
def fake_ydl(monkeypatch):
    monkeypatch.setattr(FakeYoutubeDL, "attempts", [])
    monkeypatch.setattr(FakeYoutubeDL, "failures", 0)
    monkeypatch.setattr(loader.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(loader.time, "sleep", lambda seconds: None)
    return FakeYoutubeDL


def test_download_cuts_sponsors(fake_ydl, tmp_path):
    loader.download_audio(URL, tmp_path, ["sponsor"])
    keys = [step["key"] for step in fake_ydl.attempts[0]]
    assert keys == ["SponsorBlock", "ModifyChapters"]


def test_last_download_attempt_works_without_sponsorblock(fake_ydl, tmp_path):
    fake_ydl.failures = loader.DOWNLOAD_ATTEMPTS - 1
    assert loader.download_audio(URL, tmp_path, ["sponsor"]).name == "audio.webm"
    assert fake_ydl.attempts[-1] == []
    assert all(fake_ydl.attempts[:-1])


def test_download_gives_up(fake_ydl, tmp_path):
    fake_ydl.failures = loader.DOWNLOAD_ATTEMPTS
    with pytest.raises(yt_dlp.utils.DownloadError):
        loader.download_audio(URL, tmp_path, [])
