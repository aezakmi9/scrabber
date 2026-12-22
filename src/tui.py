"""Choose videos from the channels in channels.toml, then transcribe them.

    uv run src/tui.py
"""

import asyncio
import threading
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.coordinate import Coordinate
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import (
    DataTable,
    Footer,
    Header,
    Input,
    ProgressBar,
    Static,
    Tab,
    Tabs,
)

from db import get_conn, init_db
from discover import (
    add_original_details,
    is_hidden,
    is_starred,
    refresh_channel,
    search_channels,
)
from helpers import get_status, mark_status
from loader import (
    ROOT,
    Stopped,
    add_channel,
    find_channel,
    load_config,
    process_queue,
    setup_logging,
)

PAGE_SIZE = 50
STATUS_LABELS = {
    "pending": ("", ""),
    "selected": ("chosen", "yellow"),
    "transcribed": ("text only", "yellow"),
    "done": ("done", "green"),
    "failed": ("failed", "red"),
}
# Chosen earlier but not finished: ticked again when the app starts.
UNFINISHED = {"selected", "transcribed"}


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "?"
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def format_date(date: str | None) -> str:
    return f"{date[:4]}-{date[4:6]}-{date[6:]}" if date else "?"


def log_path() -> Path:
    return ROOT / load_config()["settings"]["data_dir"] / "scrabber.log"


def format_followers(count: int | None) -> str:
    if count is None:
        return "?"
    for size, letter in ((1_000_000, "M"), (1_000, "K")):
        if count >= size:
            return f"{count / size:.3g}{letter}"
    return str(count)


class ChannelSearch(ModalScreen[dict | None]):
    """Search YouTube for a channel. Returns the search result, or None."""

    CSS = """
    ChannelSearch { align: center middle; }
    #dialog { width: 90%; height: 80%; border: round $accent; background: $surface; }
    #channel-status { height: 1; padding: 0 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = "Add a channel"
            yield Input(placeholder="Name, @handle or link", id="channel-query")
            yield DataTable(cursor_type="row", zebra_stripes=True)
            yield Static("Enter: search", id="channel-status")
        yield Footer()

    def on_mount(self) -> None:
        self.results: list[dict] = []
        self.query_one(DataTable).add_columns(
            "Channel", "Subscribers", "Handle", "Description"
        )
        self.query_one(Input).focus()

    def show_status(self, text: str) -> None:
        self.query_one("#channel-status", Static).update(Text(text))

    @on(Input.Submitted)
    def submitted(self, event: Input.Submitted) -> None:
        if event.value.strip():
            self.search(event.value)

    # exclusive: a new search cancels the one before it.
    @work(exclusive=True)
    async def search(self, query: str) -> None:
        table = self.query_one(DataTable)
        table.clear()
        self.show_status("Searching…")
        try:
            self.results = await asyncio.to_thread(search_channels, query)
        except Exception as e:
            self.show_status(str(e))
            return
        for found in self.results:
            table.add_row(
                Text(found["name"]),
                Text(format_followers(found["followers"]), justify="right"),
                Text(found["handle"]),
                Text(found["description"]),
            )
        if self.results:
            self.show_status("Enter: add the channel   Esc: close")
            table.focus()
        else:
            self.show_status("Nothing found")

    @on(DataTable.RowSelected)
    def picked(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.finish(self.results[event.cursor_row])

    @work(exclusive=True)
    async def finish(self, found: dict) -> None:
        self.show_status("Adding…")
        self.dismiss(await asyncio.to_thread(add_original_details, found))


class QueueScreen(ModalScreen[None]):
    """Processes the videos and shows the progress."""

    CSS = """
    QueueScreen { background: $background; }
    QueueScreen DataTable { height: 1fr; }
    #stage { padding: 1 1 0 1; }
    #bar { margin: 0 1 1 1; width: 100%; height: 1; }
    #bar Bar { width: 1fr; }
    """
    BINDINGS = [
        Binding("s", "stop", "Stop"),
        Binding("escape", "back", "Back to the videos"),
        Binding("q", "quit", "Quit"),
    ]

    class Progress(Message):
        def __init__(self, index: int, stage: str, fraction: float | None) -> None:
            super().__init__()
            self.index = index
            self.stage = stage
            self.fraction = fraction

    class Finished(Message):
        pass

    def __init__(self, videos: list[dict]) -> None:
        super().__init__()
        self.videos = videos
        self.stages = [""] * len(videos)
        self.stopping = threading.Event()
        self.finished = False
        self.quit_when_finished = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Static("Starting…", id="stage")
        yield ProgressBar(id="bar", total=None, show_eta=False)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_column("Status", key="status", width=24)
        table.add_column("Length")
        table.add_column("Title")
        for index, video in enumerate(self.videos):
            table.add_row(
                Text("waiting", style="dim"),
                Text(format_duration(video["duration"]), justify="right"),
                Text(video["title"]),
                key=str(index),
            )
        self.process()

    def on_unmount(self) -> None:
        # However the app is closed, the thread must not keep working.
        self.stopping.set()

    # --- in the worker thread ----------------------------------------------

    @work(thread=True)
    def process(self) -> None:
        try:
            process_queue(self.videos, self.report)
        except Stopped:
            pass
        finally:
            self.post_message(self.Finished())

    def report(self, index: int, stage: str, fraction: float | None) -> None:
        # The result of a finished video is still shown when stopping.
        ended = stage == "Done" or stage.startswith("Failed")
        if self.stopping.is_set() and not ended:
            raise Stopped
        self.post_message(self.Progress(index, stage, fraction))

    # --- in the app --------------------------------------------------------

    @on(Progress)
    def show_progress(self, event: Progress) -> None:
        bar = self.query_one(ProgressBar)
        if event.stage != self.stages[event.index]:
            self.stages[event.index] = event.stage
            style = {"Done": "green", "Fail": "red"}.get(event.stage[:4], "yellow")
            self.query_one(DataTable).update_cell(
                str(event.index), "status", Text(event.stage, style=style)
            )
            if not self.stopping.is_set():
                position = f"Video {event.index + 1} of {len(self.videos)}"
                self.show_stage(f"{position}: {event.stage}")
        if event.fraction is None:
            bar.update(total=None)
        else:
            bar.update(total=100, progress=event.fraction * 100)

    @on(Finished)
    def show_result(self) -> None:
        self.finished = True
        if self.quit_when_finished:
            self.app.exit()
            return
        done = self.stages.count("Done")
        failed = sum(stage.startswith("Failed") for stage in self.stages)
        text = f"Finished: {done} done, {failed} failed"
        left = len(self.videos) - done - failed
        if left:
            text = f"Stopped: {done} done, {failed} failed, {left} not finished"
        if failed:
            text += f". Details are in {log_path()}"
        self.show_stage(text + ". Press Esc to go back.")
        self.query_one(ProgressBar).update(total=100, progress=100 if not left else 0)
        self.app.bell()

    def show_stage(self, text: str) -> None:
        self.query_one("#stage", Static).update(Text(text))

    def action_stop(self) -> None:
        if not self.finished:
            self.stopping.set()
            self.show_stage("Stopping after the current step…")

    def action_back(self) -> None:
        if self.finished:
            self.dismiss()
        else:
            self.notify("Still working. Press s to stop first.")

    def action_quit(self) -> None:
        if self.finished:
            self.app.exit()
        else:
            self.quit_when_finished = True
            self.action_stop()


class VideoPicker(App[None]):
    """Lists the videos of every channel."""

    TITLE = "scrabber"
    CSS = """
    DataTable { height: 1fr; }
    #summary { height: 1; padding: 0 1; background: $panel; }
    """
    BINDINGS = [
        Binding("space", "toggle", "Choose"),
        Binding("t", "transcribe", "Transcribe chosen"),
        Binding("slash", "search", "Search", key_display="/"),
        Binding("a", "add_channel", "Add channel"),
        Binding("m", "more", "Older videos"),
        Binding("h", "hidden", "Show/hide filtered"),
        Binding("c", "clear", "Clear choice"),
        Binding("r", "refresh", "Refresh"),
        Binding("escape", "leave_search", "Back to list", show=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, channels: list[dict]) -> None:
        super().__init__()
        self.channels = channels
        self.current = 0
        self.limits = [PAGE_SIZE] * len(channels)
        self.videos: list[list[dict]] = [[] for _ in channels]
        self.loading_channels: set[int] = set()
        self.chosen: dict[str, dict] = {}
        self.show_hidden = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield Tabs(
            *(Tab(Text(c["name"]), id=f"channel-{i}") for i, c in enumerate(self.channels))
        )
        with Vertical():
            yield Input(placeholder="Search in titles", id="search")
            yield DataTable(id="videos", cursor_type="row", zebra_stripes=True)
        yield Static(id="summary")
        yield Footer()

    def on_mount(self) -> None:
        self.table = self.query_one("#videos", DataTable)
        self.search_box = self.query_one("#search", Input)
        self.summary = self.query_one("#summary", Static)
        self.tabs = self.query_one(Tabs)
        self.table.add_columns(" ", "Date ≈", "Length", "Status", "★", "Title")
        self.table.focus()
        for index in range(len(self.channels)):
            self.load_channel(index)
        if not self.channels:
            self.action_add_channel()

    # --- adding a channel --------------------------------------------------

    def action_add_channel(self) -> None:
        self.push_screen(ChannelSearch(), self.channel_picked)

    def channel_picked(self, found: dict | None) -> None:
        if found is None:
            return
        known = find_channel({"channel": self.channels}, found)
        if known:
            index = self.channels.index(known)
            self.notify("This channel is already in your list.")
        else:
            try:
                channel = add_channel(
                    found["name"],
                    found["channel_url"],
                    found["lang"],
                    found["handle"],
                )
            except (OSError, ValueError) as e:
                self.notify(str(e), severity="error", markup=False)
                return
            index = len(self.channels)
            self.channels.append(channel)
            self.limits.append(PAGE_SIZE)
            self.videos.append([])
            self.tabs.add_tab(Tab(Text(channel["name"]), id=f"channel-{index}"))
            self.load_channel(index)
        self.call_after_refresh(self.open_channel, index)

    def open_channel(self, index: int) -> None:
        self.tabs.active = f"channel-{index}"
        self.table.focus()

    # --- loading -----------------------------------------------------------

    def load_channel(self, index: int) -> None:
        if index not in self.loading_channels:
            self.loading_channels.add(index)
            self.update_summary()
            self.fetch(index, self.limits[index])

    @work(thread=True)
    def fetch(self, index: int, limit: int) -> None:
        try:
            videos = refresh_channel(self.channels[index], limit)
        except Exception as e:
            self.call_from_thread(self.fetch_failed, index, str(e))
        else:
            self.call_from_thread(self.fetched, index, videos)

    def fetch_failed(self, index: int, error: str) -> None:
        self.loading_channels.discard(index)
        self.notify(
            error, title=self.channels[index]["name"], severity="error", markup=False
        )
        self.update_summary()

    def fetched(self, index: int, videos: list[dict]) -> None:
        self.loading_channels.discard(index)
        known = {v["video_id"] for v in self.videos[index]}
        self.videos[index] = videos
        for video in videos:
            if video["video_id"] not in known and video["status"] in UNFINISHED:
                self.chosen[video["video_id"]] = video
        if index == self.current:
            self.show_videos()
        self.update_summary()

    # --- drawing -----------------------------------------------------------

    def show_videos(self) -> None:
        """Fill the table, keeping the cursor on the same video."""
        if not self.channels:
            return
        previous = self.video_under_cursor()
        channel = self.channels[self.current]
        search = self.search_box.value.casefold()

        self.table.clear()
        for video in self.videos[self.current]:
            chosen = video["video_id"] in self.chosen
            # A chosen video always stays visible unless the search excludes it.
            if is_hidden(channel, video) and not (self.show_hidden or chosen):
                continue
            if search not in video["title"].casefold():
                continue
            label, style = STATUS_LABELS.get(video["status"], (video["status"], ""))
            self.table.add_row(
                self.mark(video),
                format_date(video["upload_date"]),
                Text(format_duration(video["duration"]), justify="right"),
                Text(label, style=style),
                Text("★" if is_starred(channel, video) else "", style="yellow"),
                Text(video["title"]),  # Text, so that [brackets] are not markup
                key=video["video_id"],
            )
        if previous and previous in self.table.rows:
            self.table.move_cursor(row=self.table.get_row_index(previous))

    def mark(self, video: dict) -> Text:
        chosen = video["video_id"] in self.chosen
        return Text("[x]" if chosen else "[ ]", style="bold green" if chosen else "dim")

    def update_summary(self) -> None:
        total = sum(v["duration"] or 0 for v in self.chosen.values())
        text = f"{len(self.chosen)} chosen, {format_duration(total)} of video"
        if self.loading_channels:
            text += "  |  loading…"
        self.summary.update(text)

    def video_under_cursor(self) -> str | None:
        if not self.table.is_valid_row_index(self.table.cursor_row):
            return None
        cell = Coordinate(self.table.cursor_row, 0)
        return self.table.coordinate_to_cell_key(cell).row_key.value

    # --- events and keys ---------------------------------------------------

    @on(Tabs.TabActivated)
    def switch_channel(self, event: Tabs.TabActivated) -> None:
        self.current = int(event.tab.id.removeprefix("channel-"))
        self.show_videos()

    @on(Input.Changed, "#search")
    def search_changed(self) -> None:
        self.show_videos()

    @on(Input.Submitted, "#search")
    def action_leave_search(self) -> None:
        self.table.focus()

    @on(DataTable.RowSelected, "#videos")
    def action_toggle(self) -> None:
        video_id = self.video_under_cursor()
        if video_id is None:
            return
        video = next(
            v for v in self.videos[self.current] if v["video_id"] == video_id
        )
        if video["status"] == "done":
            self.notify("This video already has an article.")
            return
        if self.chosen.pop(video_id, None) is None:
            self.chosen[video_id] = video
        self.table.update_cell_at(
            Coordinate(self.table.cursor_row, 0), self.mark(video)
        )
        self.update_summary()

    def action_search(self) -> None:
        self.search_box.focus()

    def action_more(self) -> None:
        if self.channels and self.current not in self.loading_channels:
            self.limits[self.current] += PAGE_SIZE
            self.load_channel(self.current)

    def action_refresh(self) -> None:
        if self.channels:
            self.load_channel(self.current)

    def action_hidden(self) -> None:
        self.show_hidden = not self.show_hidden
        self.show_videos()

    def action_clear(self) -> None:
        self.chosen.clear()
        self.show_videos()
        self.update_summary()

    def action_transcribe(self) -> None:
        if not self.chosen:
            self.notify("Choose at least one video with Space.", severity="warning")
            return
        self.save_choice()
        self.push_screen(QueueScreen(list(self.chosen.values())), self.queue_closed)

    def queue_closed(self, _: None) -> None:
        """Show the new statuses. Unfinished videos stay ticked."""
        with get_conn() as conn:
            for videos in self.videos:
                for video in videos:
                    video["status"] = get_status(conn, video["video_id"])
                    if video["status"] not in UNFINISHED:
                        self.chosen.pop(video["video_id"], None)
        self.show_videos()
        self.update_summary()

    def save_choice(self) -> None:
        """Remember the choice, so an interrupted run can be continued."""
        with get_conn() as conn:
            for videos in self.videos:
                for video in videos:
                    if video["video_id"] in self.chosen:
                        mark_status(conn, video["video_id"], "selected")
                    elif video["status"] == "selected":
                        mark_status(conn, video["video_id"], "pending")


def main() -> None:
    init_db()
    log_path().parent.mkdir(parents=True, exist_ok=True)
    setup_logging(log_path())
    VideoPicker(load_config().get("channel", [])).run()


if __name__ == "__main__":
    main()
