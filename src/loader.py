import yt_dlp
import logging

log = logging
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
    ydl.download([url])
    inf = ydl.extract_info(the_channel,download=False)

print(inf)