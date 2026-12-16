import yt_dlp
import logging
import feedparser
import httpx2

from c import preload_cuda_libs
from reformatter import reformat_transcript

preload_cuda_libs()

from faster_whisper import WhisperModel, BatchedInferencePipeline

log = logging.basicConfig

url = "https://www.youtube.com/watch?v=CqMoQ6F_Vmo"

the_channel = "https://www.youtube.com/@IXBTGames"

options = {
    "format": "bestaudio/best",
    "outtmpl": "downloads/%(title)s.%(ext)s",
    "postprocessors": [
        {
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }
    ]
}


with yt_dlp.YoutubeDL(options) as ydl:
    info = ydl.extract_info(url, download=True)

mp3_path = ydl.prepare_filename(info).rsplit(".", 1)[0] + ".mp3"

model = WhisperModel("large-v3-turbo", device="cuda", compute_type="float16")
segments, info = model.transcribe(mp3_path, language="ru")

batched_model = BatchedInferencePipeline(model=model)

segments, info = batched_model.transcribe(
    mp3_path,
    batch_size=16,
    language=None,
    log_progress=True,
    vad_filter=True
)


transcript = " ".join(s.text.strip() for s in segments)

with open(mp3_path.replace(".mp3", ".txt"), "w", encoding="utf-8") as f:
    f.write(transcript)

article = reformat_transcript(transcript)
with open(mp3_path.replace(".mp3", ".article.txt"), "w", encoding="utf-8") as f:
    f.write(article)