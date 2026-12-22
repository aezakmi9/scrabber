import pytest

import db
import loader


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    """Every test gets its own empty database and data directory."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(loader, "ROOT", tmp_path)
    config = tmp_path / "channels.toml"
    config.write_text('[settings]\ndata_dir = "data"  # a comment\n', encoding="utf-8")
    monkeypatch.setattr(loader, "CONFIG_PATH", config)
    db.init_db()
    return tmp_path


@pytest.fixture
def channel():
    return {
        "name": "Test channel",
        "url": "https://www.youtube.com/@Test",
        "lang": "ru",
        "include": ["обзор"],
        "exclude": ["стрим"],
        "min_minutes": 3,
        "names": ["Diablo", "Хуанг"],
    }
