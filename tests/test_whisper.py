import sys
from types import SimpleNamespace

import pytest

import loader


@pytest.fixture
def whisper(monkeypatch):
    """Whisper that fails with each of .errors first, and a clock without waiting."""
    fake = SimpleNamespace(errors=[], now=0)

    def model(*args, **kwargs):
        if fake.errors:
            raise fake.errors.pop(0)
        return "model"

    def sleep(seconds):
        fake.now += seconds

    module = SimpleNamespace(WhisperModel=model)
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(loader.time, "sleep", sleep)
    monkeypatch.setattr(loader.time, "monotonic", lambda: fake.now)
    return fake


def full():
    return RuntimeError("CUDA failed with error out of memory")


def test_waits_for_gpu_memory(whisper):
    whisper.errors = [full(), full()]
    stages = []
    result = loader.load_whisper("x", lambda stage, fraction: stages.append(stage))
    assert result == "model"
    assert "Waiting for GPU memory" in stages


def test_waiting_ends_with_a_clear_message(whisper):
    whisper.errors = [full() for _ in range(1000)]
    with pytest.raises(RuntimeError, match="another program"):
        loader.load_whisper("x", loader.no_progress)


def test_other_errors_are_not_retried(whisper):
    whisper.errors = [RuntimeError("model not found")]
    with pytest.raises(RuntimeError, match="not found"):
        loader.load_whisper("x", loader.no_progress)


def test_waiting_can_be_stopped(whisper):
    whisper.errors = [full()]

    def stop(stage, fraction):
        if stage.startswith("Waiting"):
            raise loader.Stopped

    with pytest.raises(loader.Stopped):
        loader.load_whisper("x", stop)
