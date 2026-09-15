"""Typed data models shared across pdfxz.

Kept dependency-free (no Textual, no subprocess) so they can be imported
by every layer - scanner, compressor, CLI, and TUI - without pulling in
unrelated machinery.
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
        """True if Ghostscript actually ran and produced output."""
        return self in (
            CompressionStatus.SUCCESS,
            CompressionStatus.UNCHANGED,
            CompressionStatus.LARGER,
        )


@dataclass(slots=True)
class CompressionResult:
    """Structured outcome for a single input file."""

    input_path: Path
    output_path: Path | None
    status: CompressionStatus
    original_size: int = 0
    compressed_size: int | None = None
    elapsed_seconds: float = 0.0
    error: str | None = None

    @property
    def saved_bytes(self) -> int:
        if self.compressed_size is None:
            return 0

        return self.original_size - self.compressed_size

    @property
    def reduction_percent(self) -> float:
        if not self.original_size or self.compressed_size is None:
            return 0.0

        return (self.saved_bytes / self.original_size) * 100

    @property
    def ratio(self) -> float | None:
        """Compression ratio as original:compressed, or None if invalid/uncompressed."""
        if self.compressed_size is None or self.compressed_size <= 0:
            return None

        return self.original_size / self.compressed_size


@dataclass(slots=True)
class BatchResult:
    """Aggregate outcome for a batch of input files."""

    results: list[CompressionResult] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    cancelled: bool = False

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def completed(self) -> int:
        """Files where Ghostscript ran to completion (SUCCESS, UNCHANGED, LARGER)."""
        return sum(1 for result in self.results if result.status.is_completed)

    @property
    def succeeded(self) -> int:
        """Files that were successfully reduced in size (SUCCESS only)."""
        return sum(
            1 for result in self.results if result.status == CompressionStatus.SUCCESS
        )

    @property
    def unchanged(self) -> int:
        """Files where output size equaled input size."""
        return sum(
            1 for result in self.results if result.status == CompressionStatus.UNCHANGED
        )

    @property
    def larger(self) -> int:
        """Files where output size exceeded input size."""
        return sum(
            1 for result in self.results if result.status == CompressionStatus.LARGER
        )

    @property
    def successful(self) -> int:
        """Deprecated alias for `completed`."""
        return self.completed

    @property
    def failed(self) -> int:
        return sum(
            1 for result in self.results if result.status == CompressionStatus.FAILED
        )

    @property
    def skipped(self) -> int:
        return sum(
            1 for result in self.results if result.status == CompressionStatus.SKIPPED
        )

    @property
    def cancelled_count(self) -> int:
        return sum(
            1 for result in self.results if result.status == CompressionStatus.CANCELLED
        )

    @property
    def original_size(self) -> int:
        return sum(
            result.original_size
            for result in self.results
            if result.original_size is not None
        )

    @property
    def compressed_size(self) -> int:
        return sum(
            result.compressed_size
            for result in self.results
            if result.compressed_size is not None
        )

    @property
    def saved_bytes(self) -> int:
        """Sum of actual saved bytes across completed files; avoids ghost savings on failures."""
        return sum(result.saved_bytes for result in self.results)

    @property
    def reduction_percent(self) -> float:
        if not self.original_size:
            return 0.0

        return (self.saved_bytes / self.original_size) * 100

    @property
    def largest_saving(self) -> CompressionResult | None:
        completed_results = [
            result for result in self.results if result.compressed_size is not None
        ]

        if not completed_results:
            return None

        return max(completed_results, key=lambda result: result.saved_bytes)
