"""Typed data models shared across pdfxz.

Dependency-free (no Textual, no subprocess) so every layer can import them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class CompressionStatus(str, Enum):
    """Outcome of attempting to compress a single file."""

    SUCCESS = "success"
    UNCHANGED = "unchanged"
    LARGER = "larger"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"

    @property
    def is_completed(self) -> bool:
        """True if Ghostscript actually ran and produced a usable output."""
        return self in (
            CompressionStatus.SUCCESS,
            CompressionStatus.UNCHANGED,
            CompressionStatus.LARGER,
        )


@dataclass(slots=True)
class CompressionResult:
    """Structured outcome for a single input file.

    ``original_size`` is ``None`` when the size was never measured (for
    example a job that was cancelled before it started), so UIs can show
    "--" instead of a misleading "0 MB".
    """

    input_path: Path
    output_path: Path | None
    status: CompressionStatus
    original_size: int | None = None
    compressed_size: int | None = None
    elapsed_seconds: float = 0.0
    error: str | None = None

    @property
    def has_sizes(self) -> bool:
        return self.original_size is not None and self.compressed_size is not None

    @property
    def saved_bytes(self) -> int:
        if self.original_size is None or self.compressed_size is None:
            return 0

        return self.original_size - self.compressed_size

    @property
    def reduction_percent(self) -> float:
        if not self.original_size or self.compressed_size is None:
            return 0.0

        return (self.saved_bytes / self.original_size) * 100

    @property
    def ratio(self) -> float | None:
        """Compression ratio as original:compressed, or None if not applicable."""
        if (
            self.original_size is None
            or self.compressed_size is None
            or self.compressed_size <= 0
        ):
            return None

        return self.original_size / self.compressed_size


@dataclass(slots=True)
class BatchResult:
    """Aggregate outcome for a batch of input files.

    Size totals only cover files that were actually measured on both sides
    (``has_sizes``). That keeps ``original_size - compressed_size ==
    saved_bytes`` true even when some files failed, were skipped or were
    cancelled.
    """

    results: list[CompressionResult] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    cancelled: bool = False

    def _count(self, status: CompressionStatus) -> int:
        return sum(1 for result in self.results if result.status == status)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def completed(self) -> int:
        """Files where Ghostscript ran to completion (SUCCESS, UNCHANGED, LARGER)."""
        return sum(1 for result in self.results if result.status.is_completed)

    @property
    def succeeded(self) -> int:
        """Files that actually got smaller."""
        return self._count(CompressionStatus.SUCCESS)

    @property
    def unchanged(self) -> int:
        return self._count(CompressionStatus.UNCHANGED)

    @property
    def larger(self) -> int:
        return self._count(CompressionStatus.LARGER)

    @property
    def failed(self) -> int:
        return self._count(CompressionStatus.FAILED)

    @property
    def skipped(self) -> int:
        return self._count(CompressionStatus.SKIPPED)

    @property
    def cancelled_count(self) -> int:
        return self._count(CompressionStatus.CANCELLED)

    @property
    def problems(self) -> int:
        """Files that failed or were skipped."""
        return self.failed + self.skipped

    @property
    def original_size(self) -> int:
        return sum(
            result.original_size or 0 for result in self.results if result.has_sizes
        )

    @property
    def compressed_size(self) -> int:
        return sum(
            result.compressed_size or 0 for result in self.results if result.has_sizes
        )

    @property
    def saved_bytes(self) -> int:
        return self.original_size - self.compressed_size

    @property
    def reduction_percent(self) -> float:
        if not self.original_size:
            return 0.0

        return (self.saved_bytes / self.original_size) * 100

    @property
    def largest_saving(self) -> CompressionResult | None:
        measured = [result for result in self.results if result.has_sizes]

        if not measured:
            return None

        return max(measured, key=lambda result: result.saved_bytes)
