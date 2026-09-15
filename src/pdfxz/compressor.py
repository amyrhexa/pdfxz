"""Ghostscript-backed PDF compression engine.

`PDFCompressor` is the only module in pdfxz that knows Ghostscript exists.
It has no knowledge of the TUI or CLI. Given an input path, an output path,
and a profile, it returns a structured `CompressionResult` - never raises
for ordinary failure modes (missing Ghostscript, bad exit code, collisions),
only for programmer errors.
"""

from __future__ import annotations

import contextlib
import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import cast

from .models import CompressionResult, CompressionStatus
from .profiles import CompressionProfile
from .scanner import validate_pdf
from .utils import ensure_parent_dir, is_same_path, locate_ghostscript

logger = logging.getLogger("pdfxz.compressor")

DEFAULT_GS_TIMEOUT = 600.0

# Sentinel distinguishing "not yet resolved" from a resolved-but-absent
# Ghostscript path.
_UNRESOLVED_GS_PATH = object()


class GhostscriptNotFoundError(RuntimeError):
    """Raised internally when a command needs Ghostscript and it's absent."""


def _terminate_and_reap(process: subprocess.Popen) -> None:
    """Terminate/kill a Ghostscript subprocess and reap it.

    Two-stage shutdown pattern:
    1. SIGTERM (POSIX) or TerminateProcess (Windows) allows cooperative exit.
    2. A 3-second communicate() deadline waits for process shutdown while draining
       stdout/stderr pipes, preventing OS pipe buffer deadlocks.
    3. Escalates to SIGKILL if Ghostscript does not respond within 3 seconds.
    4. A final communicate(timeout=3) guarantees PID reaping to prevent zombie processes.
    """
    with contextlib.suppress(OSError):
        process.terminate()

    try:
        process.communicate(timeout=3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            process.kill()

        try:
            process.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def _cleanup_partial(output_path: Path) -> None:
    """Remove a partially-written output file after failure/cancellation.

    Never touches the input file.
    """
    try:
        if output_path.exists():
            output_path.unlink()
    except OSError:
        logger.warning("Failed to remove partial output file: %s", output_path)


class PDFCompressor:
    """Wraps a single Ghostscript invocation."""

    def __init__(self, gs_path: str | None = None) -> None:
        self._explicit_path = gs_path
        self._resolved_path: str | None | object = _UNRESOLVED_GS_PATH

    @property
    def gs_path(self) -> str | None:
        """The resolved Ghostscript executable path, or None if not found."""
        if self._resolved_path is _UNRESOLVED_GS_PATH:
            self._resolved_path = locate_ghostscript(self._explicit_path)

        return cast("str | None", self._resolved_path)

    def is_available(self) -> bool:
        """Whether a usable Ghostscript executable was found."""
        return self.gs_path is not None

    def build_command(
        self,
        input_path: Path,
        output_path: Path,
        profile: CompressionProfile,
    ) -> list[str]:
        """Build the Ghostscript argument list.

        - Uses argument lists, never shell=True.
        - Forces -dSAFER for safer processing of potentially untrusted PDFs.
        - Uses absolute paths to avoid ambiguity and leading-dash issues.
        """
        gs_path = self.gs_path
        if gs_path is None:
            raise GhostscriptNotFoundError(
                "Ghostscript is not installed.\n"
                "Install Ghostscript and ensure 'gs' (or 'gswin64c' on Windows) "
                "is available on PATH."
            )

        command = [gs_path, "-dSAFER"]
        command.extend(profile.gs_args())
        command.append(f"-sOutputFile={output_path.absolute()}")
        command.append(str(input_path.absolute()))

        return command

    def compress(
        self,
        input_path: Path,
        output_path: Path,
        profile: CompressionProfile,
        *,
        overwrite: bool = False,
        create_parents: bool = False,
        cancel_event: threading.Event | None = None,
        timeout: float | None = None,
    ) -> CompressionResult:
        """Compress a single file, returning a structured result.

        Safety guarantees:

        - refuses to run if input and output resolve to the same file
        - refuses to overwrite an existing output unless `overwrite=True`
        - deletes any partial output file on failure, cancellation, or timeout
        - never modifies or deletes the input file
        - validates output PDF signature before reporting success
        """
        input_path = Path(input_path)
        output_path = Path(output_path)

        if is_same_path(input_path, output_path):
            logger.error(
                "Refusing to compress: output path equals input path (%s)",
                input_path,
            )
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                error="Output path is the same as the input path.",
            )

        if output_path.exists() and not overwrite:
            logger.warning(
                "Refusing to overwrite existing output without --overwrite: %s",
                output_path,
            )
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                error=(
                    f"Output file already exists: {output_path} "
                    "(use --overwrite to replace it)."
                ),
            )

        try:
            ensure_parent_dir(output_path, create_parents)
        except OSError as exc:
            logger.error(
                "Could not prepare output directory for '%s': %s",
                output_path,
                exc,
            )
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                error=str(exc),
            )

        try:
            original_size = input_path.stat().st_size
        except OSError as exc:
            logger.error("Failed to read file size for '%s': %s", input_path, exc)
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                error=f"Failed to read file size for '{input_path}': {exc}",
            )

        try:
            command = self.build_command(input_path, output_path, profile)
        except GhostscriptNotFoundError as exc:
            logger.error("Ghostscript not found; cannot compress '%s'", input_path)
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                original_size=original_size,
                error=str(exc),
            )

        logger.debug("Running: %s", " ".join(command))
        logger.info(
            "Compressing '%s' -> '%s' (profile: %s)",
            input_path,
            output_path,
            profile.key,
        )

        effective_timeout = DEFAULT_GS_TIMEOUT if timeout is None else float(timeout)
        if effective_timeout <= 0:
            effective_timeout = None

        start = time.perf_counter()

        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except OSError as exc:
            logger.error(
                "Failed to launch Ghostscript for '%s': %s",
                input_path,
                exc,
            )
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                original_size=original_size,
                error=f"Failed to launch Ghostscript: {exc}",
            )

        try:
            cancelled = False
            timed_out = False
            stdout_text = ""
            stderr_text = ""

            if cancel_event is None:
                try:
                    stdout_text, stderr_text = process.communicate(
                        timeout=effective_timeout
                    )
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _terminate_and_reap(process)
            # Subprocess polling rationale:
            # Python's subprocess.Popen does not provide a cross-platform API to wait
            # simultaneously on a child process and a threading.Event. Polling with
            # communicate(timeout=0.2) delegates to kernel-level waits (select/WaitForSingleObject),
            # consuming virtually zero CPU while keeping cancellation latency under 200ms.
            # Avoid replacing this with background watcher threads or async subprocessing,
            # which introduce race conditions during pipe teardown across platforms.
            else:
                deadline = (
                    start + effective_timeout if effective_timeout is not None else None
                )

                while True:
                    try:
                        stdout_text, stderr_text = process.communicate(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        if cancel_event.is_set():
                            cancelled = True
                            _terminate_and_reap(process)
                            break

                        if deadline is not None and time.perf_counter() >= deadline:
                            timed_out = True
                            _terminate_and_reap(process)
                            break

        except BaseException:
            # Deliberate cleanup-only handler: cancellation, timeout, KeyboardInterrupt,
            # or unexpected failure must never leave a subprocess or partial output behind.
            _terminate_and_reap(process)
            _cleanup_partial(output_path)
            raise

        elapsed = time.perf_counter() - start

        if timed_out:
            _cleanup_partial(output_path)

            timeout_message = (
                "Ghostscript timed out."
                if effective_timeout is None
                else f"Ghostscript timed out after {effective_timeout:.0f}s."
            )
            logger.error("Ghostscript timed out for '%s'", input_path)

            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                original_size=original_size,
                elapsed_seconds=elapsed,
                error=timeout_message,
            )

        if cancelled:
            _cleanup_partial(output_path)
            logger.info("Compression cancelled by user: %s", input_path)

            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.CANCELLED,
                original_size=original_size,
                elapsed_seconds=elapsed,
                error="Cancelled by user.",
            )

        if process.returncode is None or process.returncode != 0:
            _cleanup_partial(output_path)

            message = (stderr_text or stdout_text or "").strip() or (
                f"Ghostscript exited with code {process.returncode}."
            )
            logger.error(
                "Ghostscript failed for '%s' (exit code %s): %s",
                input_path,
                process.returncode,
                message,
            )

            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                original_size=original_size,
                elapsed_seconds=elapsed,
                error=message,
            )

        if not output_path.exists():
            logger.error(
                "Ghostscript reported success but produced no output file: %s",
                output_path,
            )
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                original_size=original_size,
                elapsed_seconds=elapsed,
                error="Ghostscript reported success but produced no output file.",
            )

        output_validation = validate_pdf(output_path)
        if not output_validation.ok:
            _cleanup_partial(output_path)

            error = (
                output_validation.reason
                or "Ghostscript produced an invalid output PDF."
            )
            logger.error("Invalid output PDF for '%s': %s", input_path, error)

            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                original_size=original_size,
                elapsed_seconds=elapsed,
                error=error,
            )

        try:
            compressed_size = output_path.stat().st_size
        except OSError as exc:
            logger.error(
                "Failed to read output file size for '%s': %s",
                output_path,
                exc,
            )
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                original_size=original_size,
                elapsed_seconds=elapsed,
                error=f"Failed to read output file size: {exc}",
            )

        if compressed_size < original_size:
            status = CompressionStatus.SUCCESS
        elif compressed_size == original_size:
            status = CompressionStatus.UNCHANGED
        else:
            status = CompressionStatus.LARGER

        logger.info(
            "Compressed '%s': %d -> %d bytes (%s) in %.2fs",
            input_path,
            original_size,
            compressed_size,
            status.value,
            elapsed,
        )

        return CompressionResult(
            input_path=input_path,
            output_path=output_path,
            status=status,
            original_size=original_size,
            compressed_size=compressed_size,
            elapsed_seconds=elapsed,
        )
