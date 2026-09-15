"""The interactive Textual TUI."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult, SystemCommand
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

from .compressor import PDFCompressor
from .config import load_theme, save_theme
from .formatting import (
    format_duration,
    format_mb,
    truncate_filename,
)
from .models import BatchResult, CompressionResult, CompressionStatus
from .profiles import DEFAULT_QUALITY, QUALITY_PROFILES, get_profile
from .workers import (
    BatchJob,
    BatchPlanError,
    BatchRunner,
    build_batch_jobs,
)

logger = logging.getLogger("pdfxz.app")

_FILENAME_COLUMN_WIDTH = 30
_TITLE_TEXT = "P D F X Z"
_VALIDATION_DEBOUNCE_SECONDS = 0.25


class QualitySlider(Static, can_focus=True):
    """A compact, volume-control-style widget for picking a compression profile."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("left", "decrease", "Less"),
        ("right", "increase", "More"),
        ("home", "minimum", "Min"),
        ("end", "maximum", "Max"),
    ]
    KEYS: ClassVar[tuple[str, ...]] = tuple(QUALITY_PROFILES.keys())

    index: reactive[int] = reactive(0)

    class Changed(Message):
        """Posted whenever the selected profile changes."""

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
        self.update(f"{blocks}  {profile.label}")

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
            target_index = round((event.x / width) * (len(self.KEYS) - 1))
            self._set_index(target_index)


class PDFDirectoryTree(DirectoryTree):
    """A DirectoryTree that only shows directories and PDF files."""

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
                "Select a PDF file or folder"
                if self.select_files
                else "Select a destination folder"
            )
            yield Static(title, id="picker-title")
            yield PDFDirectoryTree(str(self.start_path), id="picker-tree")

            hint = (
                "enter: choose    u: use folder    esc: cancel"
                if self.select_files
                else "enter: open folder    u: use folder    esc: cancel"
            )
            yield Static(hint, id="picker-hint")

        with Horizontal(id="picker-actions"):
            yield Button("Use this folder", id="use-folder-button")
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
                    "[red]Only PDF files can be selected as input.[/red]"
                )
        else:
            if path.is_file():
                self.dismiss(path.parent)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "use-folder-button":
            self.action_use_folder()
        elif event.button.id == "picker-cancel-button":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_use_folder(self) -> None:
        tree = self.query_one(PDFDirectoryTree)
        node = tree.cursor_node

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

        if path.is_file():
            path = path.parent

        self.dismiss(path)


class ConfigScreen(Screen):
    """Screen 1: input, output, and compression settings."""

    BINDINGS: ClassVar[list[BindingType]] = [("q", "quit_app", "Quit")]

    _compressor: PDFCompressor | None = None
    _validate_timer: Timer | None = None
    _preparing: bool = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)

        with VerticalScroll(id="config-body"):
            yield Static(_TITLE_TEXT, id="title")
            yield Static("PDF Compression Utility", id="subtitle")

            yield Static("INPUT", classes="field-label")
            with Horizontal(classes="field-row"):
                yield Input(placeholder="PDF file or folder…", id="input-field")
                yield Button(
                    "Browse…",
                    id="browse-input-button",
                    classes="browse-button",
                )
            yield Static(
                "Note: Folder selection always scans recursively.",
                classes="field-hint",
            )

            yield Static("OUTPUT", classes="field-label")
            with Horizontal(classes="field-row"):
                yield Input(
                    placeholder="Destination folder (optional)…",
                    id="output-field",
                )
                yield Button(
                    "Browse…",
                    id="browse-output-button",
                    classes="browse-button",
                )

            yield Static("QUALITY", classes="field-label")
            yield QualitySlider(id="quality-slider")

            yield Static("", id="validation-message")
            yield Button(
                "Compress PDFs",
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

        if not self._compressor.is_available():
            logger.warning(
                "Ghostscript not found on PATH; compression is disabled "
                "until it's installed."
            )
            self.query_one("#validation-message", Static).update(
                "[red]Ghostscript was not found on PATH. "
                "Install it before compressing.[/red]"
            )

    def on_screen_resume(self) -> None:
        """Ensure button and validation states are refreshed when returning to screen."""
        self._preparing = False
        self._validate()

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

        if self._preparing:
            button.disabled = True
            return False

        if not compressor.is_available():
            button.disabled = True
            return False

        if not input_text:
            message.update("")
            button.disabled = True
            return False

        path = Path(input_text).expanduser()

        if not path.exists():
            message.update(f"[red]Input does not exist: {path}[/red]")
            button.disabled = True
            return False

        if path.is_file() and path.suffix.lower() != ".pdf":
            message.update("[red]Input file must be a .pdf[/red]")
            button.disabled = True
            return False

        message.update("")
        button.disabled = False
        return True

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "compress-button":
            self._start_compression()
        elif event.button.id == "browse-input-button":
            self._browse_input()
        elif event.button.id == "browse-output-button":
            self._browse_output()

    def _browse_input(self) -> None:
        current = self.query_one("#input-field", Input).value.strip()
        start = Path(current).expanduser() if current else Path.home()

        if not start.exists():
            start = Path.home()

        self.app.push_screen(
            DirectoryPicker(start, select_files=True),
            self._on_input_picked,
        )

    def _on_input_picked(self, path: Path | None) -> None:
        if path is None:
            return

        self.query_one("#input-field", Input).value = str(path)
        self._validate()

    def _browse_output(self) -> None:
        current = self.query_one("#output-field", Input).value.strip()
        start = Path(current).expanduser() if current else Path.home()

        if not start.exists():
            start = Path.home()

        self.app.push_screen(
            DirectoryPicker(start, select_files=False),
            self._on_output_picked,
        )

    def _on_output_picked(self, path: Path | None) -> None:
        if path is None:
            return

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
            "[cyan]Scanning and planning jobs…[/cyan]"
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
            )
        except BatchPlanError as exc:
            self.app.call_from_thread(self._planning_failed, str(exc))
            return
        except Exception as exc:
            logger.debug("Unexpected batch planning failure", exc_info=True)
            self.app.call_from_thread(
                self._planning_failed,
                f"Planning failed: {exc}",
            )
            return

        self.app.call_from_thread(self._planning_succeeded, jobs, quality)

    def _planning_failed(self, error: str) -> None:
        self._preparing = False
        self.query_one("#validation-message", Static).update(f"[red]{error}[/red]")
        self.query_one("#compress-button", Button).disabled = True

    def _planning_succeeded(self, jobs: list[BatchJob], quality: str) -> None:
        self._preparing = False
        self._validate()
        self.app.push_screen(ProcessingScreen(jobs=jobs, quality=quality))

    def action_quit_app(self) -> None:
        self.app.exit()


class ProcessingScreen(Screen):
    """Screen 2: live progress for a running batch. Cancellable."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    def __init__(self, jobs: list[BatchJob], quality: str) -> None:
        super().__init__()
        self.jobs = jobs
        self.quality = quality
        self.cancel_event = threading.Event()

        self._completed = 0
        self._failed = 0
        self._cancelled = 0
        self._total_saved = 0
        self._start_time = 0.0
        self._row_keys: list[RowKey] = []

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)

        with VerticalScroll(id="processing-body"):
            yield Static("Compressing PDFs", id="processing-title")
            yield ProgressBar(id="batch-progress")

            with Horizontal(id="metrics-row"):
                yield Static("0%", id="metric-percent")
                yield Static("File 0 of 0", id="metric-files")
                yield Static("Saved: 0.00 MB", id="metric-saved")
                yield Static("ETA: --:--", id="metric-eta")

            yield DataTable(id="processing-table")
            yield Button("Cancel (Esc)", id="cancel-button", variant="error")

        yield Footer()

    def on_mount(self) -> None:
        self._start_time = time.perf_counter()
        self.set_interval(1.0, self._tick_elapsed)

        progress = self.query_one("#batch-progress", ProgressBar)
        progress.total = len(self.jobs)

        table = self.query_one("#processing-table", DataTable)
        table.cursor_type = "row"
        table.add_column("File", width=_FILENAME_COLUMN_WIDTH, key="file")
        table.add_column("Status", width=12, key="status")

        for job in self.jobs:
            row_key = table.add_row(
                truncate_filename(job.input_path.name, _FILENAME_COLUMN_WIDTH),
                Text.from_markup("[dim]Pending[/]"),
            )
            self._row_keys.append(row_key)

        self.run_compression()

    def _tick_elapsed(self) -> None:
        elapsed = time.perf_counter() - self._start_time
        completed = self._completed + self._failed + self._cancelled
        total = len(self.jobs)

        eta_text = "ETA: --:--"

        if 0 < completed < total:
            avg_time = elapsed / completed
            remaining_time = avg_time * (total - completed)
            eta_text = f"ETA: {format_duration(remaining_time)}"
        elif completed == total and total > 0:
            eta_text = "ETA: 00:00"

        self.query_one("#metric-eta", Static).update(eta_text)

    @work(thread=True, exclusive=True)
    def run_compression(self) -> None:
        compressor = PDFCompressor()
        runner = BatchRunner(compressor)
        partial_results: list[CompressionResult] = []

        def on_progress(result: CompressionResult, index: int, total: int) -> None:
            partial_results.append(result)
            self.app.call_from_thread(self._update_progress, result, index, total)

        try:
            profile = get_profile(self.quality)
            batch = runner.run(
                self.jobs,
                profile,
                overwrite=False,
                create_parents=True,
                on_progress=on_progress,
                cancel_event=self.cancel_event,
            )
        except Exception as exc:
            logger.exception("Unexpected error during batch compression")
            elapsed = time.perf_counter() - self._start_time
            completed_count = len(partial_results)

            for idx, job in enumerate(self.jobs[completed_count:]):
                if self.cancel_event.is_set() and idx > 0:
                    status = CompressionStatus.CANCELLED
                    err = "Cancelled by user."
                else:
                    status = CompressionStatus.FAILED
                    err = (
                        f"Worker error: {exc}"
                        if str(exc)
                        else f"Worker error: {type(exc).__name__}"
                    )

                partial_results.append(
                    CompressionResult(
                        input_path=job.input_path,
                        output_path=job.output_path,
                        status=status,
                        error=err,
                    )
                )

            batch = BatchResult(
                results=partial_results,
                elapsed_seconds=elapsed,
                cancelled=self.cancel_event.is_set(),
            )
            self.app.call_from_thread(
                self.app.notify,
                f"Batch execution error: {exc}",
                severity="error",
            )

        self.app.call_from_thread(self._finish, batch)

    def _update_progress(
        self,
        result: CompressionResult,
        index: int,
        total: int,
    ) -> None:
        progress = self.query_one("#batch-progress", ProgressBar)
        progress.advance()

        if result.status == CompressionStatus.CANCELLED:
            self._cancelled += 1
            status_text = Text.from_markup("[yellow]Cancelled[/]")
        elif result.status.is_completed:
            self._completed += 1
            self._total_saved += result.saved_bytes

            if result.status == CompressionStatus.SUCCESS:
                status_text = Text.from_markup("[green bold]OK[/]")
            else:
                status_text = Text.from_markup("[cyan]Unchanged[/]")
        else:
            self._failed += 1

            if result.status == CompressionStatus.FAILED:
                status_text = Text.from_markup("[red bold]FAILED[/]")
            else:
                status_text = Text.from_markup("[yellow]SKIPPED[/]")

        percent = int((index / total) * 100) if total > 0 else 0
        self.query_one("#metric-percent", Static).update(f"{percent}%")
        self.query_one("#metric-files", Static).update(f"File {index} of {total}")

        saved_mb = self._total_saved / (1024 * 1024)
        self.query_one("#metric-saved", Static).update(f"Saved: {saved_mb:.2f} MB")

        table = self.query_one("#processing-table", DataTable)
        row_key = self._row_keys[index - 1]
        table.update_cell(row_key, "status", status_text)

        if index < total:
            table.move_cursor(row=index)

    def _finish(self, batch: BatchResult) -> None:
        self.app.pop_screen()
        self.app.push_screen(ReportScreen(batch))

    def action_cancel(self) -> None:
        if not self.cancel_event.is_set():
            logger.info(
                "User requested batch cancellation (%d job(s) queued).",
                len(self.jobs),
            )
            self.cancel_event.set()
            self.query_one("#cancel-button", Button).disabled = True
            self.query_one("#metric-eta", Static).update(
                "[yellow]Cancelling after current file…[/yellow]"
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel-button":
            self.action_cancel()


class ReportScreen(Screen):
    """Screen 3: final summary and a per-file results table."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("q", "quit_app", "Quit"),
        ("n", "new_batch", "New batch"),
    ]

    def __init__(self, batch: BatchResult) -> None:
        super().__init__()
        self.batch_result = batch
        self._results_by_row: dict[RowKey, CompressionResult] = {}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)

        with VerticalScroll(id="report-body"):
            yield Static("PDFXZ REPORT", id="report-title")

            with Horizontal(id="summary-cards"):
                with Vertical(classes="stat-card"):
                    yield Static(str(self.batch_result.total), classes="stat-value")
                    yield Static("Total Files", classes="stat-label")

                with Vertical(classes="stat-card"):
                    yield Static(
                        str(self.batch_result.completed),
                        classes="stat-value success",
                    )
                    yield Static("Completed", classes="stat-label")

                with Vertical(classes="stat-card"):
                    yield Static(
                        str(self.batch_result.failed + self.batch_result.skipped),
                        classes="stat-value error",
                    )
                    yield Static("Failed/Skipped", classes="stat-label")

                with Vertical(classes="stat-card"):
                    yield Static(
                        format_mb(self.batch_result.saved_bytes),
                        classes="stat-value accent",
                    )
                    yield Static("Space Saved", classes="stat-label")

            yield DataTable(id="report-table")
            yield Static("Select a row to view details", id="detail-preview")

            with Horizontal(id="report-actions"):
                yield Button("New batch", id="new-batch-button", variant="primary")
                yield Button("Quit", id="quit-button", variant="error")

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
                status_str = "[green bold]OK[/]"
            elif result.status == CompressionStatus.UNCHANGED:
                status_str = "[cyan]Unchanged[/]"
            elif result.status == CompressionStatus.LARGER:
                status_str = "[magenta]Larger[/]"
            elif result.status == CompressionStatus.SKIPPED:
                status_str = "[yellow]SKIPPED[/]"
            elif result.status == CompressionStatus.CANCELLED:
                status_str = "[dim]CANCELLED[/]"
            else:
                status_str = "[red bold]FAILED[/]"

            if result.status.is_completed:
                saved_str = f"{result.reduction_percent:.0f}%"
            elif result.status == CompressionStatus.SKIPPED:
                saved_str = "invalid"
            elif result.status == CompressionStatus.CANCELLED:
                saved_str = "--"
            else:
                saved_str = "error"

            row_key = table.add_row(
                truncate_filename(result.input_path.name, _FILENAME_COLUMN_WIDTH),
                Text.from_markup(status_str),
                format_mb(result.original_size)
                if result.original_size is not None
                else "--",
                format_mb(result.compressed_size)
                if result.compressed_size is not None
                else "--",
                saved_str,
            )
            self._results_by_row[row_key] = result

        if self.batch_result.results:
            table.move_cursor(row=0)
            self._show_full_path(self.batch_result.results[0])

    def on_data_table_row_highlighted(
        self,
        event: DataTable.RowHighlighted,
    ) -> None:
        result = self._results_by_row.get(event.row_key)
        if result is not None:
            self._show_full_path(result)

    def _show_full_path(self, result: CompressionResult) -> None:
        preview = self.query_one("#detail-preview", Static)
        out_path = str(result.output_path) if result.output_path else "N/A"

        lines = [
            f"[b]Source:[/] {result.input_path}",
            f"[b]Output:[/] {out_path}",
        ]

        if not result.status.is_completed and result.error:
            lines.append(f"[red]Error: {result.error}[/]")

        preview.update("\n".join(lines))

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

    _theme_persistence_ready: bool = False

    def on_mount(self) -> None:
        saved_theme = load_theme()

        if saved_theme:
            try:
                available_themes = getattr(self, "available_themes", None)
                if available_themes is None or saved_theme in available_themes:
                    self.theme = saved_theme
            except Exception:  # noqa: BLE001
                logger.warning("Saved theme '%s' could not be applied.", saved_theme)

        self._theme_persistence_ready = True
        self.push_screen(ConfigScreen())

    def watch_theme(self, theme: object) -> None:
        if not self._theme_persistence_ready:
            return

        theme_name = getattr(theme, "name", theme)
        if isinstance(theme_name, str) and theme_name:
            save_theme(theme_name)

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        for command in super().get_system_commands(screen):
            if command.title == "Screenshot":
                continue
            yield command


def run() -> None:
    PDFXZApp().run()
