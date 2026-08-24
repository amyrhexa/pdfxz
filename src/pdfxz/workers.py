"""Batch orchestration and shared batch planning.

`BatchRunner` sits between the scanner/compressor and any UI. It has no
Textual imports and no `print()` calls - the CLI drives it synchronously
in the main thread, and the TUI drives it inside a Textual worker thread,
but both call exactly the same code.

This module also contains `build_batch_jobs()`, the shared planning entry
point used by both CLI and TUI.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from .compressor import PDFCompressor
from .models import BatchResult, CompressionResult, CompressionStatus
from .profiles import CompressionProfile
from .scanner import discover_pdfs, validate_pdf
from .utils import (
    plan_batch_outputs,
    plan_single_output,
    unique_output_path,
)

logger = logging.getLogger("pdfxz.workers")

ProgressCallback = Callable[[CompressionResult, int, int], None]


class BatchPlanError(RuntimeError):
    """Raised when CLI/TUI batch planning fails in a user-facing way."""


@dataclass(slots=True)
class BatchJob:
    """A single planned (input, output) pair awaiting compression."""

    input_path: Path
    output_path: Path


def build_batch_jobs(
    input_path: Path,
    output_arg: Path | None,
    *,
    recursive: bool,
    uniquify: bool = False,
) -> list[BatchJob]:
    """Build compression jobs for either single-file or directory mode.

    This is the shared planning logic for CLI and TUI.

    - Single file: one job.
    - Directory: discover PDFs, preserve relative directory structure.
    - Recursive directory scans refuse output roots inside the input root.
    - `uniquify=True` is used by the TUI to avoid overwriting outputs.
    """
    input_path = Path(input_path).expanduser()
    output_arg = Path(output_arg).expanduser() if output_arg else None

    if not input_path.exists():
        raise BatchPlanError(f"Input path does not exist: {input_path}")

    if input_path.is_file():
        if input_path.suffix.lower() != ".pdf":
            raise BatchPlanError(f"Input file is not a .pdf: {input_path}")

        output_path = plan_single_output(input_path, output_arg)

        if uniquify:
            output_path = unique_output_path(output_path)

        return [BatchJob(input_path=input_path, output_path=output_path)]

    if not input_path.is_dir():
        raise BatchPlanError(f"Input path does not exist: {input_path}")

    discovered = discover_pdfs(input_path, recursive=recursive)

    if not discovered:
        scope = "recursively" if recursive else "at the top level"
        raise BatchPlanError(f"No PDF files found {scope} in: {input_path}")

    output_root = output_arg or (input_path.parent / f"{input_path.name}_compressed")

    if output_root.exists() and not output_root.is_dir():
        raise BatchPlanError(
            "Output destination must be a directory when INPUT is a directory: "
            f"{output_root}"
        )

    if recursive:
        try:
            resolved_input = input_path.resolve()
            resolved_output = output_root.resolve()

            if resolved_output == resolved_input or resolved_output.is_relative_to(
                resolved_input
            ):
                raise BatchPlanError(
                    "Output directory must not be inside the recursively scanned "
                    "input directory."
                )
        except OSError:
            # If resolution fails, allow downstream filesystem errors to be
            # reported naturally during compression.
            pass

    mapping = plan_batch_outputs(discovered, input_path, output_root)
    jobs: list[BatchJob] = []

    for source_path, destination_path in mapping.items():
        if uniquify:
            destination_path = unique_output_path(destination_path)

        jobs.append(BatchJob(input_path=source_path, output_path=destination_path))

    return jobs


class BatchRunner:
    """Runs a sequence of `BatchJob`s through validation and compression.

    One failed file never aborts the batch - the loop always continues to
    the next job.

    Parallelism is opt-in via `max_workers > 1`. The default remains fully
    sequential for predictable resource usage.
    """

    def __init__(self, compressor: PDFCompressor | None = None) -> None:
        self.compressor = compressor or PDFCompressor()

    def _process_job(
        self,
        job: BatchJob,
        profile: CompressionProfile,
        *,
        overwrite: bool,
        create_parents: bool,
        cancel_event: threading.Event | None,
        timeout: float | None,
    ) -> CompressionResult:
        if cancel_event is not None and cancel_event.is_set():
            return CompressionResult(
                input_path=job.input_path,
                output_path=None,
                status=CompressionStatus.CANCELLED,
                error="Cancelled by user.",
            )

        validation = validate_pdf(job.input_path)
        if not validation.ok:
            return CompressionResult(
                input_path=job.input_path,
                output_path=None,
                status=CompressionStatus.SKIPPED,
                error=validation.reason,
            )

        return self.compressor.compress(
            job.input_path,
            job.output_path,
            profile,
            overwrite=overwrite,
            create_parents=create_parents,
            cancel_event=cancel_event,
            timeout=timeout,
        )

    def run(
        self,
        jobs: Iterable[BatchJob],
        profile: CompressionProfile,
        *,
        overwrite: bool = False,
        create_parents: bool = False,
        on_progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        max_workers: int = 1,
        timeout: float | None = None,
    ) -> BatchResult:
        jobs = list(jobs)
        total = len(jobs)
        results: list[CompressionResult] = []

        worker_count = max(1, int(max_workers))
        start = time.perf_counter()

        logger.info(
            "Starting batch: %d file(s), profile '%s', workers=%d",
            total,
            profile.key,
            worker_count,
        )

        if total == 0:
            return BatchResult(results=[], elapsed_seconds=0.0, cancelled=False)

        if max_workers <= 1:
            for index, job in enumerate(jobs, start=1):
                result = self._process_job(
                    job,
                    profile,
                    overwrite=overwrite,
                    create_parents=create_parents,
                    cancel_event=cancel_event,
                    timeout=timeout,
                )
                results.append(result)

                if on_progress:
                    on_progress(result, index, total)
        else:
            results_by_index: dict[int, CompressionResult] = {}
            completed = 0

            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                future_to_index = {}
                future_to_job = {}

                for index, job in enumerate(jobs, start=1):
                    future = executor.submit(
                        self._process_job,
                        job,
                        profile,
                        overwrite=overwrite,
                        create_parents=create_parents,
                        cancel_event=cancel_event,
                        timeout=timeout,
                    )
                    future_to_index[future] = index
                    future_to_job[future] = job

                try:
                    for future in as_completed(future_to_index):
                        index = future_to_index[future]
                        job = future_to_job[future]

                        try:
                            result = future.result()
                        except Exception as exc:
                            result = CompressionResult(
                                input_path=job.input_path,
                                output_path=None,
                                status=CompressionStatus.FAILED,
                                error=f"Unexpected error: {exc}",
                            )

                        results_by_index[index] = result
                        completed += 1

                        if on_progress:
                            on_progress(result, completed, total)

                except BaseException:
                    # Deliberate cleanup-only handler: cancel pending work and
                    # propagate the original failure without masking it.
                    if cancel_event is not None:
                        cancel_event.set()

                    for future in future_to_index:
                        future.cancel()

                    raise

            results = [
                results_by_index[index]
                for index in range(1, total + 1)
                if index in results_by_index
            ]

        elapsed = time.perf_counter() - start
        cancelled = any(
            result.status == CompressionStatus.CANCELLED for result in results
        )

        logger.info(
            "Batch finished in %.2fs: %d file(s) processed, cancelled=%s",
            elapsed,
            total,
            cancelled,
        )

        return BatchResult(
            results=results,
            elapsed_seconds=elapsed,
            cancelled=cancelled,
        )
