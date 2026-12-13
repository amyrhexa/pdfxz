"""Pure formatting and calculation helpers (no Path, subprocess or Textual)."""

from __future__ import annotations

from .models import CompressionStatus

_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def format_bytes(num_bytes: int) -> str:
    """Render a byte count as a human-readable size (e.g. ``78.30 MB``)."""
    if num_bytes < 0:
        return f"-{format_bytes(-num_bytes)}"

    size = float(num_bytes)
    for i, unit in enumerate(_UNITS):
        if size < 1024 or i == len(_UNITS) - 1:
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}"
        size /= 1024

    return f"{size:.2f} {_UNITS[-1]}"


def format_duration(seconds: float) -> str:
    """Render a duration as ``MM:SS`` (or ``HH:MM:SS`` for long batches)."""
    total = max(0, round(seconds))

    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)

    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    return f"{minutes:02d}:{secs:02d}"


def reduction_percent(original: int, compressed: int) -> float:
    """Percentage size reduction. Negative if the output grew. 0 if original is 0."""
    if original <= 0:
        return 0.0

    return ((original - compressed) / original) * 100


def format_mb(num_bytes: int, decimals: int = 2) -> str:
    """Render a byte count in megabytes only, e.g. ``78.30 MB``.

    The TUI uses this exclusively so sizes stay easy to scan down a column.
    """
    mb = num_bytes / (1024 * 1024)
    return f"{mb:.{decimals}f} MB"


def truncate_filename(name: str, max_length: int = 28) -> str:
    """Shorten a filename to at most ``max_length`` characters with an ellipsis."""
    if len(name) <= max_length:
        return name

    if max_length <= 1:
        return name[:max_length]

    return name[: max_length - 1] + "\u2026"


def format_size_change(original: int, compressed: int) -> str:
    """Human-readable size delta, e.g. ``-78.30 MB (-68.16%)``."""
    size_delta = original - compressed
    reduction_pct = reduction_percent(original, compressed)

    if size_delta > 0:
        return f"-{format_bytes(size_delta)} (-{reduction_pct:.2f}%)"

    if size_delta < 0:
        return f"+{format_bytes(-size_delta)} (+{-reduction_pct:.2f}%)"

    return "0 B (0.00%)"


# Friendly, single-source-of-truth wording for every outcome. The second value
# is a Rich/Textual style used by the TUI.
STATUS_LABELS: dict[CompressionStatus, tuple[str, str]] = {
    CompressionStatus.SUCCESS: ("Shrunk", "green bold"),
    CompressionStatus.UNCHANGED: ("Same size", "cyan"),
    CompressionStatus.LARGER: ("Got bigger", "magenta"),
    CompressionStatus.SKIPPED: ("Skipped", "yellow"),
    CompressionStatus.FAILED: ("Problem", "red bold"),
    CompressionStatus.CANCELLED: ("Stopped", "dim"),
}


def status_label(status: CompressionStatus) -> str:
    """Friendly one- or two-word label for a status."""
    return STATUS_LABELS[status][0]


def status_style(status: CompressionStatus) -> str:
    """Rich style name matching `status_label`."""
    return STATUS_LABELS[status][1]
