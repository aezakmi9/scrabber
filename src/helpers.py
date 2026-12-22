def upsert_channel(conn, info):
    """info is the dict from ydl.extract_info(channel_url, download=False)."""
    conn.execute(
        """
        INSERT INTO channels (channel_id, name, url, followers, verified, last_checked)
        VALUES (?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(channel_id) DO UPDATE SET
            name         = excluded.name,
            followers    = COALESCE(excluded.followers, followers),
            verified     = excluded.verified,
            last_checked = datetime('now')
        """,
        (
            info.get("channel_id"),
            info.get("channel"),
            info.get("channel_url"),
            info.get("channel_follower_count"),
            int(bool(info.get("channel_is_verified"))),
        ),
    )

def upsert_video(conn, info):
    """info is a flat-playlist entry or a full video info dict."""
    conn.execute(
        """
        INSERT INTO videos (video_id, channel_id, title, url, upload_date, duration)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
            title       = excluded.title,
            upload_date = COALESCE(upload_date, excluded.upload_date),
            duration    = COALESCE(duration, excluded.duration)
        """,
        (
            info.get("id"),
            info.get("channel_id"),
            info.get("title"),
            info.get("webpage_url") or f"https://www.youtube.com/watch?v={info.get('id')}",
            info.get("upload_date"),
            info.get("duration"),
        ),
    )

def get_pending_videos(conn, channel_id=None):
    q = "SELECT video_id, url FROM videos WHERE status = 'pending'"
    params = ()
    if channel_id:
        q += " AND channel_id = ?"
        params = (channel_id,)
    return conn.execute(q, params).fetchall()

def get_channel_videos(conn, channel_id):
    """All known videos of a channel, newest first."""
    return conn.execute(
        "SELECT * FROM videos WHERE channel_id = ? ORDER BY upload_date DESC, rowid",
        (channel_id,),
    ).fetchall()

def get_status(conn, video_id):
    q = "SELECT status FROM videos WHERE video_id = ?"
    return conn.execute(q, (video_id,)).fetchone()["status"]

def mark_status(conn, video_id, status):
    conn.execute("UPDATE videos SET status = ? WHERE video_id = ?", (status, video_id))

def save_transcript(conn, video_id, text, language, model_name):
    conn.execute(
        """
        INSERT INTO transcripts (video_id, language, text, model)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
            text    = excluded.text,
            language = excluded.language,
            model   = excluded.model
        """,
        (video_id, language, text, model_name),
    )
    mark_status(conn, video_id, "transcribed")