# scrabber: TODO

## Goal

Follow several YouTube channels, notice new videos, let **me** choose which ones matter,
and transcribe the chosen ones automatically on a schedule.

```
channels.toml ─► Discover ─► Inbox (new videos) ─► Select (rules + my choice)
                                                        │
                    ┌───────────────────────────────────┘
                    ▼
              Fetch: subtitles? ──yes──► Transcript
                    │ no                     ▲
                    ▼                        │
              Download audio ─► Transcribe (faster-whisper)
                                             │
                                             ▼
                          Store (SQLite + .txt/.srt/.md) ─► Search / Notify
```

Every stage reads **state** from one database and writes state back. A stage can crash
and be re-run without redoing the stages before it.

---

## 0. Project hygiene (do first, small)

- [ ] `.gitignore`: `downloads/`, `.venv/`, `data/`, `*.db`, then `git rm -r --cached .idea`
- [ ] Put the code in a package: `src/scrabber/` (look up the **uv "src layout"**, `uv init --package`)
- [ ] `if __name__ == "__main__":` guard. Nothing should run on import
- [ ] `logging` instead of `print`, configured once in the entry point
- [ ] `ruff` for lint/format (`uv add --dev ruff`)
- [ ] Descriptive commit messages, one step of this file per commit

---

## 1. Configuration: which channels

**Clue:** keep *what to follow* out of the code, in a file you edit by hand.

- [ ] `channels.toml` with a list of channels: name, URL/handle, language, optional filters
- [ ] Read it with the standard library: **`tomllib`** (Python 3.11+, read-only, no extra dependency)
- [ ] Validate it: **`pydantic`** models (or plain `dataclasses` to start)
- [ ] Global settings (paths, model name, GPU/CPU, schedule) → **`pydantic-settings`** or a `[settings]` table in the same TOML

Example shape (data, not code):

```toml
[settings]
model = "large-v3-turbo"
data_dir = "data"

[[channel]]
name = "iXBT Games"
url = "https://www.youtube.com/@IXBTGames"
lang = "ru"
include = ["обзор", "GTA"]      # title keywords → auto-select
exclude = ["#shorts", "стрим"]
min_minutes = 3
```

- [ ] **Resolve handle → channel ID once.** `@handles` can change; the `UC…` channel ID doesn't.
      Clue: `extract_info(url, download=False)` + `extract_flat`, look for `channel_id` in the dict.
      Cache it (in the DB, step 2).

---

## 2. State: the database

**Clue:** a "periodic" tool is all about *remembering what it already did*. A folder of files
is not enough; use a database.

- [ ] **SQLite** via the standard `sqlite3` module (or **SQLModel** / **SQLAlchemy** if you want an ORM; you used SQLAlchemy in e-commerce)
- [ ] Tables to think about:
  - `channels`: id, name, channel_id, last_checked
  - `videos`: video_id (**primary key**, that's your dedup), channel, title, published, duration, url, **status**, error, attempts
  - `transcripts`: video_id, source (`youtube_subs` | `whisper`), language, text, path to .srt
- [ ] **Status as a state machine**, one column, explicit transitions:
  `new → selected | skipped → downloading → downloaded → transcribing → done`, plus `failed`
  Clue: look up "state machine" and Python **`enum.StrEnum`**
- [ ] `INSERT … ON CONFLICT DO NOTHING` (SQLite "upsert") so rediscovering a video is harmless
- [ ] Schema migrations later: **alembic**, or just a `user_version` PRAGMA for a hobby project
- [ ] Bonus: full-text search over transcripts with **SQLite FTS5** (step 8)

---

## 3. Discover: what's new on each channel

Two ways. Try both, compare speed:

- [ ] **A. RSS feed (cheap, recommended for polling).** Every channel has
      `https://www.youtube.com/feeds/videos.xml?channel_id=UC…` with the latest ~15 videos.
      Tools: **`httpx`** + **`feedparser`** (or `xml.etree`). No yt-dlp, no rate-limit risk.
- [ ] **B. yt-dlp flat playlist (for backfill / older videos).** `extract_flat`, `playlistend`,
      the channel's `/videos` tab. Slower, but goes further back.
- [ ] Insert each found video as `new`; the primary key skips ones you already have
- [ ] Store `published` as a real datetime (`datetime.fromisoformat`), not a string
- [ ] Shorts and live streams: decide how to detect them (URL contains `/shorts/`? duration? `live_status` field?)
- [ ] Update `channels.last_checked`

**Check yourself:** running discover twice in a row must add 0 videos the second time.

---

## 4. Select: "videos of my choice"

Decompose "my choice" into **automatic rules** + **manual decision**.

- [ ] Rules from `channels.toml`: include/exclude keywords (`re`, case-insensitive), min/max duration, max age
- [ ] Rules give one of three results: `selected`, `skipped`, or **leave as `new`** for me to decide
- [ ] Manual inbox in the CLI (step 7): list `new` videos, pick by number or ID → `selected` / `skipped`
- [ ] Nicer picker later: **`questionary`** (checkbox prompt) or **`textual`** (full TUI); **`fzf`** with `--multi` also works by piping a list
- [ ] Duration may be missing from RSS. Clue: fetch it lazily with `extract_info(download=False)` only for candidates

---

## 5. Fetch: subtitles first, audio second

- [ ] **Check YouTube captions first.** `extract_info(download=False)` → `subtitles` (human-made, best)
      and `automatic_captions` (auto, decent). Options: `writesubtitles`, `writeautomaticsub`,
      `subtitleslangs`, `skip_download`, `subtitlesformat` (`vtt` / `srt`)
- [ ] Decide the policy: human subs → use; auto subs → use or still run Whisper? (make it a setting)
- [ ] Parsing `.vtt` → plain text: **`webvtt-py`**. Auto-captions repeat lines; you'll need to dedupe
- [ ] **Audio only when needed.** `format: bestaudio`, **no MP3 re-encode** (Whisper resamples anyway)
- [ ] Output name by **`%(id)s`**, not title (stable, no weird characters)
- [ ] Get the real file path: `requested_downloads` in the returned info dict, or `postprocessor_hooks`
- [ ] `download_archive` as a second safety net against re-downloads
- [ ] Be polite / avoid bot checks: `sleep_interval`, `max_sleep_interval`, `ratelimit`, one download at a time.
      If YouTube asks "confirm you're not a bot": `cookiesfrombrowser` option
- [ ] Delete the audio after a successful transcription (or keep N days: a setting)
- [ ] Catch `yt_dlp.utils.DownloadError` per video → status `failed` + error text, continue with the next

---

## 6. Transcribe

- [ ] `uv add faster-whisper nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"`
- [ ] Known traps on this machine (from ~/AI/faster-whisper):
  - `LD_LIBRARY_PATH` must point to the pip **nvidia/cublas/lib** and **nvidia/cudnn/lib** *before* Python starts
    (PyCharm Run Configuration env vars, or the systemd unit in step 9, or `ctypes.CDLL` preload)
  - newest **PyAV** breaks faster-whisper (`metadata_errors`) → decode with **ffmpeg via `subprocess`** into a NumPy float32 array, 16 kHz mono
- [ ] **Load the model once** per run, not per video (it's the slow part); a class or a module-level lazy singleton
- [ ] `language` from channel config (skip auto-detect), `vad_filter=True` (skips silence/music), `beam_size`
- [ ] The segments are a **generator**: nothing happens until you iterate. Write to DB/files as you go
- [ ] Outputs: `.txt`, `.srt` (timestamp format `HH:MM:SS,mmm`, `divmod`), maybe `.md` with title + link + per-segment timestamps
      that link to `https://youtu.be/ID?t=SECONDS`
- [ ] GPU memory: if Forge/ComfyUI is running, CUDA will OOM → catch it, fall back to `device="cpu", compute_type="int8"`
      or retry later. Clue: check free VRAM with `nvidia-smi --query-gpu=memory.free --format=csv` or **`pynvml`**
- [ ] Long videos: show progress (`info.duration` vs `segment.end`) with **`rich.progress`** or **`tqdm`**

---

## 7. CLI: one entry point

Tool: **`typer`** (you'll also want it for fast-shoit). Register it in `pyproject.toml` under
`[project.scripts]` so `uv run scrabber …` works.

- [ ] `scrabber channels add URL` / `list` / `remove`
- [ ] `scrabber discover`: step 3 for all channels
- [ ] `scrabber inbox`: show `new` videos, choose (step 4)
- [ ] `scrabber select VIDEO_ID…` / `skip VIDEO_ID…`, plus `scrabber add URL` for a one-off video
- [ ] `scrabber run`: process everything `selected` (steps 5–6)
- [ ] `scrabber status`: counts per status, last errors
- [ ] `scrabber retry`: `failed` → `selected` (with an `attempts` limit)
- [ ] `scrabber search "word"` (step 8)
- [ ] Pretty tables: **`rich`** (`rich.table.Table`)

---

## 8. Use the transcripts

- [ ] Full-text search: **SQLite FTS5** virtual table, `MATCH`, `snippet()` / `highlight()` functions
- [ ] Summaries with your local LLM: Ollama is already installed (`qwen3:8b`, `gemma3:12b`).
      Tool: the **`ollama`** Python package or `httpx` to `/api/generate`. Long transcripts exceed the context:
      look up **"map-reduce summarization"** (summarize chunks, then summarize the summaries)
- [ ] Export: Markdown per video into a folder (Obsidian-friendly?)

---

## 9. Run it periodically

- [ ] One command does a full cycle: `discover → auto-select → run`. Manual inbox stays separate
- [ ] **systemd user timer** (Omarchy/Arch native, better than cron: logs, retries, runs missed jobs):
  - `~/.config/systemd/user/scrabber.service` (`Type=oneshot`, `ExecStart=`, `Environment=LD_LIBRARY_PATH=…`, `WorkingDirectory=`)
  - `~/.config/systemd/user/scrabber.timer` (`OnCalendar=`, `Persistent=true`)
  - `systemctl --user enable --now scrabber.timer`; logs: `journalctl --user -u scrabber`
  - Clue: `man systemd.timer`, `systemd-analyze calendar "…"` to test the schedule expression
- [ ] **Lock** so two runs never overlap (timer fires while a long transcription is going): `fcntl.flock` on a lock file,
      or `flock` in `ExecStart`
- [ ] Notify when done: **`notify-send`** (desktop) via `subprocess`; later maybe Telegram bot (`httpx` to the Bot API)
- [ ] Alternative inside Python: **APScheduler**, but only if you turn this into a long-running service (e.g. FastAPI)

---

## 10. Reliability

- [ ] Keep yt-dlp fresh: YouTube breaks it often → `uv lock --upgrade-package yt-dlp` (or a weekly timer for that too)
- [ ] Every stage idempotent: safe to kill at any moment and re-run (check: Ctrl+C mid-transcription, run again)
- [ ] Temp files: write to `.part`, rename when done (you already know this from fast-shoit)
- [ ] Videos stuck in `downloading` / `transcribing` after a crash → on startup reset them to `selected`

---

## 11. Tests

- [ ] **`pytest`**; pure functions first: rule matching (step 4), VTT → text, SRT timestamp formatting, filename/ID parsing
- [ ] Saved RSS XML and a saved `extract_info` JSON as fixtures. No network in tests
- [ ] **`respx`** to mock `httpx`; `unittest.mock.patch` for `yt_dlp.YoutubeDL`
- [ ] SQLite `:memory:` database per test (pytest **fixture**)
- [ ] A tiny 5-second WAV fixture + `tiny` Whisper model for one slow end-to-end test (mark it `@pytest.mark.slow`)

---

## Suggested order (milestones)

| # | Milestone | Steps | Done when |
|---|-----------|-------|-----------|
| 1 | One video, end to end | 0, 5, 6 | `python -m scrabber URL` → .txt + .srt, subtitles used when present |
| 2 | Memory | 2 | Running it twice doesn't redo anything |
| 3 | Channels | 1, 3 | `discover` fills the DB from channels.toml, twice = 0 new |
| 4 | My choice | 4, 7 | Inbox in the CLI, rules auto-select/skip |
| 5 | Autopilot | 9, 10 | Timer runs it; notification arrives; survives a crash |
| 6 | Value | 8, 11 | Search + summaries, tests green |

Rule of thumb: **finish a milestone fully before starting the next one**, and commit after each step.
