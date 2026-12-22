# scrabber

Turn YouTube videos into readable articles, on your own computer.

Pick videos from the channels you follow, and scrabber downloads the audio,
transcribes it with Whisper and edits the transcript into an article with a local
language model. There are no API keys, and your transcripts stay on your machine.

![Choosing videos in the terminal](docs/tui.svg)

*Screenshot with sample data.*

## Features

- **Choose from a list:** browse, search and tick videos in a terminal interface
- **Find channels** by name, @handle or link, without leaving the terminal
- **Whole articles, not summaries:** filler words go, headings and paragraphs are added, the content stays
- **Sponsor segments removed** before transcription, where [SponsorBlock](https://sponsor.ajay.app) has them marked
- **Name dictionary** per channel, for names that speech recognition gets wrong
- **Live progress** for every video, with a key to stop
- **Safe to interrupt:** finished steps are saved, and the next run continues from there

On a laptop with an NVIDIA RTX A2000 (8 GB), an 87-minute video took about 7.5
minutes, not counting the download.

## Requirements

- Linux with an NVIDIA GPU (developed on 8 GB of video memory)
- [uv](https://docs.astral.sh/uv/), which also installs Python and the CUDA libraries
- [Ollama](https://ollama.com)
- `ffmpeg`
- [Deno](https://deno.com), which yt-dlp needs for YouTube

The article prompt is written for **Russian** videos. For another language,
translate `SYSTEM_PROMPT` and `build_prompt` in `src/reformatter.py`.

## Install

```sh
git clone https://github.com/aezakmi9/scrabber.git
cd scrabber
uv sync
ollama pull gemma4:e4b
```

The Whisper model is downloaded on the first run.

## Use

```sh
uv run src/tui.py                          # choose videos from your channels
uv run src/loader.py "URL"                 # process one video
uv run src/loader.py "URL" --redo-article  # write the article again
```

Results are saved in `data/`: `<video id>.txt` is the transcript and
`<video id>.article.md` is the article. Details of a failure are in `scrabber.log`.

| Key | Action |
|---|---|
| `Space` / `Enter` | Choose a video |
| `t` | Transcribe the chosen videos and show the progress |
| `/` | Search in titles, `Esc` to go back |
| `a` | Search YouTube for a channel and add it |
| `m` | Load older videos |
| `h` | Show or hide filtered videos |
| `c` / `r` / `q` | Clear the choice / refresh / quit |
| `s` | Stop, while videos are processed. They continue from there next time |

## Configure

Press `a` to add a channel, or edit `src/channels.toml` for all settings:

```toml
[settings]
model = "large-v3-turbo"        # Whisper model
data_dir = "data"
article_model = "gemma4:e4b"    # Ollama model
remove_segments = ["sponsor"]   # SponsorBlock categories to cut, [] for none

[[channel]]                     # repeat this block for every channel
name = "My channel"
url = "https://www.youtube.com/@handle"
lang = "ru"
include = ["обзор"]             # titles with these words get a ★
exclude = ["стрим"]             # titles with these words are hidden
min_minutes = 3                 # shorter videos are hidden
names = ["Diablo", "BioWare"]   # names to recognise correctly
```

The article model has to support Ollama's `think=False`. `qwen3:4b`, for example,
ignores it and writes its reasoning into the article, which is also much slower.

## How it works

```
channel list ─► choose ─► audio ─► cut sponsors ─► Whisper ─► edit in chunks ─► article
  (yt-dlp)      (Textual)      (SponsorBlock)   (faster-whisper)    (Ollama)
```

- Whisper is unloaded before the language model starts, so that both fit on a small GPU.
- The transcript is edited in chunks. If an edited chunk is much shorter or longer than
  its source, it is tried again, and then the original text is kept.
- SQLite remembers which videos are new, chosen, done or failed.

## Limitations

- A small local model makes mistakes. Check an article against the video before relying on it.
- Dates in the list are approximate, because YouTube only shows "2 weeks ago".
- YouTube changes often. If downloads stop working, run `uv lock --upgrade-package yt-dlp && uv sync`.

## Tests

```sh
uv run pytest
```

They need no network, GPU or Ollama.

## Legal

This is a personal tool. You are responsible for following YouTube's terms and
copyright law. Articles are derived from other people's videos, so don't publish
them without permission.

## License

[MIT](LICENSE)
