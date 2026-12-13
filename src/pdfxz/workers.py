"""Batch planning and orchestration shared by the CLI and the TUI.

`BatchRunner` has no Textual imports and no ``print()`` calls. The CLI drives
it from the main thread and the TUI from a worker thread, but both call
exactly the same code.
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
    is_same_path,
    plan_batch_outputs,
    plan_single_output,
    unique_output_path,
)

logger = logging.getLogger("pdfxz.workers")


class BatchPlanError(RuntimeError):
    """Raised when batch planning fails in a user-facing way."""


@dataclass(slots=True)
class BatchJob:
    """A single planned (input, output) pair awaiting compression."""

    input_path: Path
    output_path: Path


@dataclass(slots=True)
class ProgressEvent:
    """Reported after every finished job.

    ``job_index`` is the job's position in the original list (0-based), which
    stays correct even when jobs finish out of order in parallel mode.
    ``done`` counts finished jobs so far (1-based) and ``total`` is the batch size.
    """

    result: CompressionResult
    job_index: int
    done: int
    total: int


ProgressCallback = Callable[[ProgressEvent], None]


def build_batch_jobs(
    input_path: Path,
    output_arg: Path | None,
    *,
    recursive: bool,
    uniquify: bool = False,
    output_is_directory: bool = False,
) -> list[BatchJob]:
    """Build compression jobs for single-file or directory mode.

    - Single file: one job; identical input and output are refused.
    - Directory: discover PDFs and mirror the relative folder structure. The
      output root may not equal or sit inside the input root.
    - ``uniquify=True`` (TUI) picks free names instead of failing on clashes.
      Without it (CLI) two inputs that would write to the same output make
      planning fail, and existing outputs are reported per file.
    - ``output_is_directory=True`` (TUI) always treats ``output_arg`` as a folder.
    """
    input_path = Path(input_path).expanduser()
    output_arg = Path(output_arg).expanduser() if output_arg else None

    if not input_path.exists():
        raise BatchPlanError(f"I can't find that path: {input_path}")

    taken: set[str] = set()

    if input_path.is_file():
        if input_path.suffix.lower() != ".pdf":
            raise BatchPlanError(f"That file is not a .pdf: {input_path}")

        output_path = plan_single_output(
            input_path,
            output_arg,
            output_is_directory=output_is_directory,
        )

        if is_same_path(input_path, output_path):
            raise BatchPlanError("The output path is the same as the input path.")

        if uniquify:
            output_path = unique_output_path(output_path, taken)

        return [BatchJob(input_path=input_path, output_path=output_path)]

    if not input_path.is_dir():
        raise BatchPlanError(f"I can't find that path: {input_path}")

    discovered = discover_pdfs(input_path, recursive=recursive)

    if not discovered:
        scope = "in it or its sub-folders" if recursive else "at the top level"
        raise BatchPlanError(f"No PDF files found {scope}: {input_path}")

    output_root = output_arg or (input_path.parent / f"{input_path.name}_compressed")

    if output_root.exists() and not output_root.is_dir():
        raise BatchPlanError(
            f"The output must be a folder when the input is a folder: {output_root}"
        )

    # Never write results into the folder being scanned (re-discovery loops).
    try:
        resolved_input = input_path.resolve()
        resolved_output = output_root.resolve()

        if resolved_output == resolved_input or resolved_output.is_relative_to(
            resolved_input
        ):
            raise BatchPlanError(
                "The output folder must not be the same as, or inside, the "
                "input folder."
            )
    except OSError:
        pass

    mapping = plan_batch_outputs(discovered, input_path, output_root)
    jobs: list[BatchJob] = []

    for source_path, destination_path in mapping.items():
        if uniquify:
            destination_path = unique_output_path(destination_path, taken)
        else:
            key = str(destination_path).casefold()
            if key in taken:
                raise BatchPlanError(
                    "Two input files would be saved to the same output file: "
                    f"{destination_path}"
                )
            taken.add(key)

        jobs.append(BatchJob(input_path=source_path, output_path=destination_path))

    return jobs


class BatchRunner:
    """Runs a sequence of `BatchJob`s through validation and compression."""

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
                error="Stopped by you.",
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

        def process(job: BatchJob) -> CompressionResult:
            return self._process_job(
                job,
                profile,
                overwrite=overwrite,
                create_parents=create_parents,
                cancel_event=cancel_event,
                timeout=timeout,
            )

        if worker_count == 1:
            for index, job in enumerate(jobs):
                result = process(job)
                results.append(result)

                if on_progress:
                    on_progress(ProgressEvent(result, index, index + 1, total))
        else:
            results_by_index: dict[int, CompressionResult] = {}
            done = 0

            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                future_to_index = {
                    executor.submit(process, job): index
                    for index, job in enumerate(jobs)
                }

                try:
                    for future in as_completed(future_to_index):
                        index = future_to_index[future]

                        try:
                            result = future.result()
                        except Exception as exc:  # noqa: BLE001
                            result = CompressionResult(
                                input_path=jobs[index].input_path,
                                output_path=None,
                                status=CompressionStatus.FAILED,
                                error=f"Unexpected error: {exc}",
                            )

                        results_by_index[index] = result
                        done += 1

                        if on_progress:
                            on_progress(ProgressEvent(result, index, done, total))
                except BaseException:
                    if cancel_event is not None:
                        cancel_event.set()

                    for future in future_to_index:
                        future.cancel()

                    raise

            results = [
                results_by_index[i] for i in range(total) if i in results_by_index
            ]

        elapsed = time.perf_counter() - start
        cancelled = any(r.status == CompressionStatus.CANCELLED for r in results)

        logger.info(
            "Batch finished in %.2fs: %d file(s), cancelled=%s",
            elapsed,
            total,
            cancelled,
        )

        return BatchResult(
            results=results, elapsed_seconds=elapsed, cancelled=cancelled
        )
