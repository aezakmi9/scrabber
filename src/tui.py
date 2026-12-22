"""Choose videos from the channels in channels.toml, then transcribe them.

    uv run src/tui.py
"""

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Footer, Header, Input, Static, Tab, Tabs

from db import get_conn, init_db
from discover import is_hidden, is_starred, refresh_channel
from helpers import mark_status
from loader import load_config, process_queue, setup_logging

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


class VideoPicker(App[list[dict]]):
    """Returns the chosen videos, or None if the user quits."""

    TITLE = "scrabber"
    CSS = """
    DataTable { height: 1fr; }
    #summary { height: 1; padding: 0 1; background: $panel; }
    """
    BINDINGS = [
        Binding("space", "toggle", "Choose"),
        Binding("t", "transcribe", "Transcribe chosen"),
        Binding("slash", "search", "Search", key_display="/"),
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
            *(Tab(c["name"], id=f"channel-{i}") for i, c in enumerate(self.channels))
        )
        with Vertical():
            yield Input(placeholder="Search in titles", id="search")
            yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Static(id="summary")
        yield Footer()

    def on_mount(self) -> None:
        self.table = self.query_one(DataTable)
        self.table.add_columns(" ", "Date ≈", "Length", "Status", "★", "Title")
        self.table.focus()
        for index in range(len(self.channels)):
            self.load_channel(index)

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
        previous = self.video_under_cursor()
        channel = self.channels[self.current]
        search = self.query_one("#search", Input).value.casefold()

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
        self.query_one("#summary", Static).update(text)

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

    @on(DataTable.RowSelected)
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
        self.query_one("#search", Input).focus()

    def action_more(self) -> None:
        if self.current not in self.loading_channels:
            self.limits[self.current] += PAGE_SIZE
            self.load_channel(self.current)

    def action_refresh(self) -> None:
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
        self.exit(list(self.chosen.values()))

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
    channels = load_config().get("channel", [])
    if not channels:
        raise SystemExit("Add at least one [[channel]] to src/channels.toml")

    init_db()
    videos = VideoPicker(channels).run()
    if not videos:
        return

    # The app is closed now, so progress is printed to the normal terminal.
    setup_logging()
    try:
        process_queue(videos)
    except KeyboardInterrupt:
        raise SystemExit(
            "\nStopped. Unfinished videos will be ticked when you start again."
        ) from None


if __name__ == "__main__":
    main()
