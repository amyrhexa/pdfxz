"""The friendly interactive Textual TUI."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.reactive import reactive
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widgets import (
    Button,
    DataTable,
    DirectoryTree,
    Footer,
    Header,
    Input,
    ProgressBar,
    Static,
)
from textual.widgets.data_table import RowKey

from .compressor import GS_MISSING_MESSAGE, PDFCompressor
from .config import load_theme, save_theme
from .formatting import (
    format_duration,
    format_mb,
    status_label,
    status_style,
    truncate_filename,
)
from .models import BatchResult, CompressionResult, CompressionStatus
from .profiles import DEFAULT_QUALITY, QUALITY_ORDER, QUALITY_PROFILES, get_profile
from .themes import DEFAULT_THEME, PDFXZ_THEMES
from .workers import (
    BatchJob,
    BatchPlanError,
    BatchRunner,
    ProgressEvent,
    build_batch_jobs,
)

logger = logging.getLogger("pdfxz.app")

_FILENAME_COLUMN_WIDTH = 30
_VALIDATION_DEBOUNCE_SECONDS = 0.25
_HIDDEN_THEMES = {"ansi-dark", "ansi-light"}


def _note(text: str, style: str = "") -> Text:
    """Plain (non-markup) text, so paths containing ``[`` can't break rendering."""
    return Text(text, style=style)


class QualitySlider(Static, can_focus=True):
    """A compact, volume-control-style widget for picking a compression level."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("left", "decrease", "Gentler"),
        ("right", "increase", "Stronger"),
        ("home", "minimum", "Gentlest"),
        ("end", "maximum", "Strongest"),
    ]
    KEYS: ClassVar[tuple[str, ...]] = QUALITY_ORDER

    index: reactive[int] = reactive(0)

    class Changed(Message):
        """Posted whenever the selected level changes."""

        def __init__(self, key: str) -> None:
            self.key = key
            super().__init__()

    def on_mount(self) -> None:
        self.index = self.KEYS.index(DEFAULT_QUALITY)
        self._render_text()

    @property
    def value(self) -> str:
        return self.KEYS[self.index]

    def watch_index(self) -> None:
        self._render_text()

    def _render_text(self) -> None:
        profile = QUALITY_PROFILES[self.value]
        blocks = "".join(
            "\u25ae" if i <= self.index else "\u25af" for i in range(len(self.KEYS))
        )
        self.update(_note(f"{blocks}  {profile.label}"))

    def action_decrease(self) -> None:
        self._set_index(self.index - 1)

    def action_increase(self) -> None:
        self._set_index(self.index + 1)

    def action_minimum(self) -> None:
        self._set_index(0)

    def action_maximum(self) -> None:
        self._set_index(len(self.KEYS) - 1)

    def _set_index(self, new_index: int) -> None:
        new_index = max(0, min(len(self.KEYS) - 1, new_index))
        if new_index != self.index:
            self.index = new_index
            self.post_message(self.Changed(self.value))

    def on_click(self, event: events.Click) -> None:
        self.focus()
        width = self.size.width
        if width > 0:
            self._set_index(round((event.x / width) * (len(self.KEYS) - 1)))


class PDFDirectoryTree(DirectoryTree):
    """A DirectoryTree that only shows folders and PDF files."""

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        return [
            path for path in paths if path.is_dir() or path.suffix.lower() == ".pdf"
        ]


class DirectoryPicker(ModalScreen[Path | None]):
    """A file/folder browser built on a filtered Textual DirectoryTree."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
        ("u", "use_folder", "Use folder"),
    ]

    def __init__(self, start_path: Path, select_files: bool = True) -> None:
        super().__init__()
        self.start_path = start_path if start_path.is_dir() else start_path.parent
        self.select_files = select_files

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="picker-body"):
            title = (
                "Choose a PDF or a folder"
                if self.select_files
                else "Choose where the new files should go"
            )
            yield Static(title, id="picker-title")
            yield PDFDirectoryTree(str(self.start_path), id="picker-tree")

            hint = (
                "Enter: pick a PDF   U: use the highlighted folder   Esc: cancel"
                if self.select_files
                else "Enter: open a folder   U: use the highlighted folder   Esc: cancel"
            )
            yield Static(hint, id="picker-hint")

        with Horizontal(id="picker-actions"):
            yield Button("Use this folder", id="use-folder-button", variant="primary")
            yield Button("Cancel", id="picker-cancel-button")

    def on_mount(self) -> None:
        self.query_one(PDFDirectoryTree).focus()

    def on_directory_tree_file_selected(
        self,
        event: DirectoryTree.FileSelected,
    ) -> None:
        path = Path(event.path)
        if self.select_files:
            if path.suffix.lower() == ".pdf":
                self.dismiss(path)
            else:
                self.query_one("#picker-hint", Static).update(
                    _note("Only PDF files can be chosen here.", "red")
                )
        elif path.is_file():
            self.dismiss(path.parent)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "use-folder-button":
            self.action_use_folder()
        elif event.button.id == "picker-cancel-button":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_use_folder(self) -> None:
        node = self.query_one(PDFDirectoryTree).cursor_node

        if node is None or node.data is None:
            self.dismiss(self.start_path)
            return

        node_data = node.data
        if hasattr(node_data, "path"):
            path = Path(str(node_data.path))
        elif isinstance(node_data, (str, Path)):
            path = Path(node_data)
        else:
            self.dismiss(self.start_path)
            return

        self.dismiss(path.parent if path.is_file() else path)


class ConfigScreen(Screen):
    """Screen 1: what to shrink, where to save it, and how small."""

    BINDINGS: ClassVar[list[BindingType]] = [("q", "quit_app", "Quit")]

    _compressor: PDFCompressor | None = None
    _validate_timer: Timer | None = None
    _preparing: bool = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)

        with VerticalScroll(id="config-body"):
            yield Static("P D F X Z", id="title")
            yield Static(
                "Make your PDFs smaller \u2014 safely. Your originals are never touched.",
                id="subtitle",
            )

            yield Static("1 \u00b7 WHAT SHOULD I SHRINK?", classes="field-label")
            with Horizontal(classes="field-row"):
                yield Input(
                    placeholder="Paste a PDF or folder path, or press Browse\u2026",
                    id="input-field",
                )
                yield Button(
                    "Browse\u2026",
                    id="browse-input-button",
                    classes="browse-button",
                )
            yield Static(
                "Folders are searched including their sub-folders.",
                classes="field-hint",
            )

            yield Static(
                "2 \u00b7 WHERE SHOULD THE NEW FILES GO?", classes="field-label"
            )
            with Horizontal(classes="field-row"):
                yield Input(
                    placeholder="Optional \u2014 a folder (it's created if needed)",
                    id="output-field",
                )
                yield Button(
                    "Browse\u2026",
                    id="browse-output-button",
                    classes="browse-button",
                )
            yield Static(
                "Leave empty to save a \u201c_compressed\u201d copy next to the original.",
                classes="field-hint",
            )

            yield Static(
                "3 \u00b7 HOW SMALL?  (\u2190 \u2192 to change)", classes="field-label"
            )
            yield QualitySlider(id="quality-slider")
            yield Static("", id="quality-description")

            yield Static("", id="validation-message")
            yield Button(
                "Shrink my PDFs",
                id="compress-button",
                variant="primary",
                disabled=True,
            )

        yield Footer()

    def on_mount(self) -> None:
        self._compressor = PDFCompressor()
        self._validate_timer = None
        self._preparing = False
        self.query_one("#input-field", Input).focus()
        self._show_quality_description(DEFAULT_QUALITY)

        if not self._compressor.is_available():
            logger.warning("Ghostscript not found; compression is disabled.")
            self.query_one("#validation-message", Static).update(
                _note(GS_MISSING_MESSAGE, "red")
            )

    def on_screen_resume(self) -> None:
        """Refresh button and message state when coming back to this screen."""
        self._preparing = False
        self._validate()

    def _show_quality_description(self, key: str) -> None:
        self.query_one("#quality-description", Static).update(
            _note(QUALITY_PROFILES[key].description)
        )

    def on_quality_slider_changed(self, event: QualitySlider.Changed) -> None:
        self._show_quality_description(event.key)

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._validate_timer is not None:
            self._validate_timer.stop()

        self._validate_timer = self.set_timer(
            _VALIDATION_DEBOUNCE_SECONDS,
            self._validate,
        )

    def _validate(self) -> bool:
        input_text = self.query_one("#input-field", Input).value.strip()
        message = self.query_one("#validation-message", Static)
        button = self.query_one("#compress-button", Button)

        compressor = self._compressor or PDFCompressor()

        if self._preparing or not compressor.is_available():
            button.disabled = True
            return False

        if not input_text:
            message.update("")
            button.disabled = True
            return False

        path = Path(input_text).expanduser()

        if not path.exists():
            message.update(
                _note(
                    f"I can't find \u201c{path}\u201d. Is the path spelled right?",
                    "red",
                )
            )
            button.disabled = True
            return False

        if path.is_file() and path.suffix.lower() != ".pdf":
            message.update(
                _note(
                    "That file isn't a PDF \u2014 choose a .pdf file or a folder.",
                    "red",
                )
            )
            button.disabled = True
            return False

        message.update(_note("Ready when you are!", "green"))
        button.disabled = False
        return True

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "compress-button":
            self._start_compression()
        elif event.button.id == "browse-input-button":
            self._browse(
                "#input-field", select_files=True, callback=self._on_input_picked
            )
        elif event.button.id == "browse-output-button":
            self._browse(
                "#output-field", select_files=False, callback=self._on_output_picked
            )

    def _browse(
        self,
        field_id: str,
        *,
        select_files: bool,
        callback: Callable[[Path | None], None],
    ) -> None:
        current = self.query_one(field_id, Input).value.strip()
        start = Path(current).expanduser() if current else Path.home()

        if not start.exists():
            start = Path.home()

        self.app.push_screen(
            DirectoryPicker(start, select_files=select_files), callback
        )

    def _on_input_picked(self, path: Path | None) -> None:
        if path is None:
            return

        self.query_one("#input-field", Input).value = str(path)
        self._validate()

    def _on_output_picked(self, path: Path | None) -> None:
        if path is not None:
            self.query_one("#output-field", Input).value = str(path)

    def _start_compression(self) -> None:
        if not self._validate():
            return

        input_text = self.query_one("#input-field", Input).value.strip()
        output_text = self.query_one("#output-field", Input).value.strip()
        quality = self.query_one("#quality-slider", QualitySlider).value

        self._preparing = True
        self.query_one("#compress-button", Button).disabled = True
        self.query_one("#validation-message", Static).update(
            _note("Looking for PDFs\u2026", "cyan")
        )

        self._prepare_jobs(input_text, output_text, quality)

    @work(thread=True)
    def _prepare_jobs(self, input_text: str, output_text: str, quality: str) -> None:
        input_path = Path(input_text).expanduser()
        output_path = Path(output_text).expanduser() if output_text else None

        try:
            jobs = build_batch_jobs(
                input_path,
                output_path,
                recursive=True,
                uniquify=True,
                output_is_directory=True,
            )
        except BatchPlanError as exc:
            self.app.call_from_thread(self._planning_failed, str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.debug("Unexpected batch planning failure", exc_info=True)
            self.app.call_from_thread(
                self._planning_failed, f"Something went wrong while planning: {exc}"
            )
            return

        self.app.call_from_thread(self._planning_succeeded, jobs, quality)

    def _planning_failed(self, error: str) -> None:
        self._preparing = False
        self.query_one("#validation-message", Static).update(_note(error, "red"))
        self.query_one("#compress-button", Button).disabled = False

    def _planning_succeeded(self, jobs: list[BatchJob], quality: str) -> None:
        self._preparing = False
        self._validate()
        self.app.push_screen(ProcessingScreen(jobs=jobs, quality=quality))

    def action_quit_app(self) -> None:
        self.app.exit()


class ProcessingScreen(Screen):
    """Screen 2: live progress for a running batch. Can be stopped with Esc."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Stop"),
    ]

    def __init__(self, jobs: list[BatchJob], quality: str) -> None:
        super().__init__()
        self.jobs = jobs
        self.quality = quality
        self.cancel_event = threading.Event()

        self._done = 0
        self._total_saved = 0
        self._start_time = 0.0
        self._cancelling = False
        self._row_keys: list[RowKey] = []

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)

        with VerticalScroll(id="processing-body"):
            yield Static("Shrinking your PDFs\u2026", id="processing-title")
            yield ProgressBar(id="batch-progress", show_eta=False)

            with Horizontal(id="metrics-row"):
                yield Static("0%", id="metric-percent")
                yield Static("File 0 of 0", id="metric-files")
                yield Static("Saved so far: 0.00 MB", id="metric-saved")
                yield Static("Time left: --:--", id="metric-eta")

            yield DataTable(id="processing-table")
            yield Button("Stop (Esc)", id="cancel-button", variant="error")

        yield Footer()

    def on_mount(self) -> None:
        self._start_time = time.perf_counter()
        self.set_interval(1.0, self._tick_elapsed)

        self.query_one("#batch-progress", ProgressBar).total = len(self.jobs)
        self.query_one("#metric-files", Static).update(f"File 0 of {len(self.jobs)}")

        table = self.query_one("#processing-table", DataTable)
        table.cursor_type = "row"
        table.add_column("File", width=_FILENAME_COLUMN_WIDTH, key="file")
        table.add_column("Status", width=14, key="status")

        for index, job in enumerate(self.jobs):
            label = "Working\u2026" if index == 0 else "Waiting"
            style = "cyan" if index == 0 else "dim"
            self._row_keys.append(
                table.add_row(
                    truncate_filename(job.input_path.name, _FILENAME_COLUMN_WIDTH),
                    Text(label, style=style),
                )
            )

        self.run_compression()

    def on_unmount(self) -> None:
        # Leaving the screen (or quitting the app) must never leave Ghostscript running.
        self.cancel_event.set()

    def _post(self, callback: Callable[..., object], *args: object) -> None:
        """Call into the UI thread; if the app is already gone, just stop."""
        try:
            self.app.call_from_thread(callback, *args)
        except Exception:  # noqa: BLE001
            self.cancel_event.set()

    def _tick_elapsed(self) -> None:
        eta = self.query_one("#metric-eta", Static)

        if self._cancelling:
            eta.update(_note("Stopping\u2026", "yellow"))
            return

        total = len(self.jobs)
        if 0 < self._done < total:
            elapsed = time.perf_counter() - self._start_time
            eta.update(
                f"Time left: {format_duration(elapsed / self._done * (total - self._done))}"
            )
        elif self._done == total and total > 0:
            eta.update("Time left: 00:00")

    @work(thread=True, exclusive=True)
    def run_compression(self) -> None:
        runner = BatchRunner(PDFCompressor())
        results: dict[int, CompressionResult] = {}

        def on_progress(event: ProgressEvent) -> None:
            results[event.job_index] = event.result
            self._post(self._update_progress, event)

        try:
            batch = runner.run(
                self.jobs,
                get_profile(self.quality),
                overwrite=False,
                create_parents=True,
                on_progress=on_progress,
                cancel_event=self.cancel_event,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected error during batch compression")
            message = str(exc) or type(exc).__name__

            for index, job in enumerate(self.jobs):
                if index in results:
                    continue

                if self.cancel_event.is_set():
                    status, error = CompressionStatus.CANCELLED, "Stopped by you."
                else:
                    status, error = (
                        CompressionStatus.FAILED,
                        f"Unexpected error: {message}",
                    )

                results[index] = CompressionResult(
                    input_path=job.input_path,
                    output_path=job.output_path,
                    status=status,
                    error=error,
                )

            batch = BatchResult(
                results=[results[i] for i in range(len(self.jobs))],
                elapsed_seconds=time.perf_counter() - self._start_time,
                cancelled=self.cancel_event.is_set(),
            )
            self._post(
                lambda: self.app.notify(
                    f"Something went wrong: {message}", severity="error"
                )
            )

        self._post(self._finish, batch)

    def _update_progress(self, event: ProgressEvent) -> None:
        result, total = event.result, event.total
        self._done = event.done
        self.query_one("#batch-progress", ProgressBar).advance()

        if result.status.is_completed:
            self._total_saved += result.saved_bytes

        table = self.query_one("#processing-table", DataTable)
        table.update_cell(
            self._row_keys[event.job_index],
            "status",
            Text(status_label(result.status), style=status_style(result.status)),
        )

        # The TUI runs jobs one at a time, so the next row is the one in progress.
        next_index = event.job_index + 1
        if next_index < total and not self._cancelling:
            table.update_cell(
                self._row_keys[next_index],
                "status",
                Text("Working\u2026", style="cyan"),
            )
            table.move_cursor(row=next_index)

        self.query_one("#metric-percent", Static).update(
            f"{int(event.done / total * 100) if total else 0}%"
        )
        self.query_one("#metric-files", Static).update(f"File {event.done} of {total}")
        self.query_one("#metric-saved", Static).update(
            f"Saved so far: {format_mb(self._total_saved)}"
        )

    def _finish(self, batch: BatchResult) -> None:
        self.app.pop_screen()
        self.app.push_screen(ReportScreen(batch))

    def action_cancel(self) -> None:
        if self.cancel_event.is_set():
            return

        logger.info("User requested stop (%d job(s) queued).", len(self.jobs))
        self._cancelling = True
        self.cancel_event.set()
        self.query_one("#cancel-button", Button).disabled = True
        self.query_one("#metric-eta", Static).update(_note("Stopping\u2026", "yellow"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel-button":
            self.action_cancel()


class ReportScreen(Screen):
    """Screen 3: a friendly summary and a per-file results table."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("q", "quit_app", "Quit"),
        ("n", "new_batch", "Shrink more"),
    ]

    def __init__(self, batch: BatchResult) -> None:
        super().__init__()
        self.batch_result = batch
        self._results_by_row: dict[RowKey, CompressionResult] = {}

    def _headline(self) -> str:
        batch = self.batch_result

        if batch.cancelled_count:
            first = f"Stopped early \u2014 {batch.completed} of {batch.total} file(s) were finished."
        elif batch.problems:
            first = (
                "Finished, with a few hiccups \u2014 details are in the table below."
            )
        else:
            first = "All done! \U0001f389"

        if batch.completed and batch.original_size:
            second = (
                f"Saved {format_mb(batch.saved_bytes)} ({batch.reduction_percent:.0f}%) "
                f"in {format_duration(batch.elapsed_seconds)}."
            )
        else:
            second = "No space was saved this time."

        return f"{first}\n{second}"

    def compose(self) -> ComposeResult:
        batch = self.batch_result
        yield Header(show_clock=False)

        with VerticalScroll(id="report-body"):
            yield Static("Your results", id="report-title")
            yield Static(self._headline(), id="report-headline")

            with Horizontal(id="summary-cards"):
                for value, label, css in (
                    (str(batch.total), "Files", ""),
                    (str(batch.completed), "Finished", " success"),
                    (str(batch.problems), "Problems", " error"),
                    (format_mb(batch.saved_bytes), "Space saved", " accent"),
                ):
                    with Vertical(classes="stat-card"):
                        yield Static(value, classes=f"stat-value{css}")
                        yield Static(label, classes="stat-label")

            yield DataTable(id="report-table")
            yield Static("Highlight a row to see the details.", id="detail-preview")

            with Horizontal(id="report-actions"):
                yield Button(
                    "Shrink more PDFs (N)", id="new-batch-button", variant="primary"
                )
                yield Button("Quit (Q)", id="quit-button", variant="error")

        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.cursor_type = "row"

        table.add_column("File", width=_FILENAME_COLUMN_WIDTH, key="file")
        table.add_column("Status", width=12, key="status")
        table.add_column("Before", width=10, key="before")
        table.add_column("After", width=10, key="after")
        table.add_column("Saved", width=12, key="saved")

        for result in self.batch_result.results:
            if result.status == CompressionStatus.SUCCESS:
                saved = f"{result.reduction_percent:.0f}%"
            elif result.status == CompressionStatus.LARGER:
                saved = f"+{-result.reduction_percent:.0f}% bigger"
            elif result.status == CompressionStatus.UNCHANGED:
                saved = "0%"
            else:
                saved = "--"

            row_key = table.add_row(
                truncate_filename(result.input_path.name, _FILENAME_COLUMN_WIDTH),
                Text(status_label(result.status), style=status_style(result.status)),
                format_mb(result.original_size)
                if result.original_size is not None
                else "--",
                format_mb(result.compressed_size)
                if result.compressed_size is not None
                else "--",
                saved,
            )
            self._results_by_row[row_key] = result

        if self.batch_result.results:
            table.move_cursor(row=0)
            self._show_details(self.batch_result.results[0])

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        result = self._results_by_row.get(event.row_key)
        if result is not None:
            self._show_details(result)

    def _show_details(self, result: CompressionResult) -> None:
        text = Text()
        text.append("Original: ", style="bold")
        text.append(f"{result.input_path}\n")
        text.append("Saved as: ", style="bold")
        text.append(f"{result.output_path or 'nothing was saved'}")

        if not result.status.is_completed and result.error:
            text.append(f"\n{result.error}", style="red")

        self.query_one("#detail-preview", Static).update(text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "quit-button":
            self.app.exit()
        elif event.button.id == "new-batch-button":
            self.app.pop_screen()

    def action_quit_app(self) -> None:
        self.app.exit()

    def action_new_batch(self) -> None:
        self.app.pop_screen()


class PDFXZApp(App):
    """The pdfxz Textual application."""

    CSS_PATH = "app.tcss"
    TITLE = "pdfxz"
    SUB_TITLE = "make PDFs smaller"

    BINDINGS: ClassVar[list[BindingType]] = [
        ("ctrl+t", "next_theme", "Next theme"),
    ]

    _theme_persistence_ready: bool = False

    def on_mount(self) -> None:
        for theme in PDFXZ_THEMES:
            self.register_theme(theme)

        saved_theme = load_theme()
        wanted = saved_theme if saved_theme in self.available_themes else DEFAULT_THEME
        self.theme = wanted

        self._theme_persistence_ready = True
        self.push_screen(ConfigScreen())

    def watch_theme(self, theme: object) -> None:
        if not self._theme_persistence_ready:
            return

        theme_name = getattr(theme, "name", theme)
        if isinstance(theme_name, str) and theme_name:
            save_theme(theme_name)

    def theme_names(self) -> list[str]:
        """Theme names in cycling order: pdfxz's own first, then Textual's."""
        own = [theme.name for theme in PDFXZ_THEMES]
        others = sorted(
            name
            for name in self.available_themes
            if name not in own and name not in _HIDDEN_THEMES
        )
        return own + others

    def action_next_theme(self) -> None:
        names = self.theme_names()
        current = self.theme if self.theme in names else names[0]
        new_name = names[(names.index(current) + 1) % len(names)]
        self.theme = new_name
        self.notify(f"Theme: {new_name}", timeout=2)
