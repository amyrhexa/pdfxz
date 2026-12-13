"""Ghostscript-backed PDF compression engine.

`PDFCompressor` is the only module that knows Ghostscript exists. Given an
input path, an output path and a profile it returns a structured
`CompressionResult`; it never raises for ordinary failures.

Safety model: Ghostscript writes to a hidden temporary file next to the
final output. Only after the result is validated is it moved into place, so
a crash, cancellation or timeout can never leave a half-written output and
can never destroy a pre-existing output file.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from .models import CompressionResult, CompressionStatus
from .profiles import CompressionProfile
from .scanner import validate_pdf
from .utils import ensure_parent_dir, is_same_path, locate_ghostscript

logger = logging.getLogger("pdfxz.compressor")

# Per-file safety net (30 minutes). Pass ``timeout=0`` to disable it.
DEFAULT_GS_TIMEOUT = 1800.0

_UNRESOLVED_GS_PATH = object()

GS_MISSING_MESSAGE = (
    "Ghostscript is not installed (or is not on your PATH).\n"
    "Install Ghostscript and make sure 'gs' (or 'gswin64c' on Windows) works "
    "in a terminal."
)


class GhostscriptNotFoundError(RuntimeError):
    """Raised internally when a command needs Ghostscript and it's absent."""


def _terminate_and_reap(process: subprocess.Popen) -> None:
    """Terminate (then kill) a Ghostscript subprocess and reap it.

    SIGTERM first for a clean exit, draining the pipes while waiting so the
    child can't block on a full pipe buffer; escalate to SIGKILL after 3 s.
    """
    with contextlib.suppress(OSError):
        process.terminate()

    try:
        process.communicate(timeout=3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            process.kill()

        with contextlib.suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=3)


def _remove_quietly(path: Path) -> None:
    """Remove a temporary file; never touches anything but the given path."""
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("Failed to remove temporary file: %s", path)


def _escape_percent(path: Path) -> str:
    """Escape ``%`` so Ghostscript doesn't read it as a page-number format."""
    return str(path).replace("%", "%%")


def _friendly_error(raw: str, returncode: int | None) -> str:
    """Turn Ghostscript's raw output into a short, readable message."""
    text = raw.strip()
    lowered = text.lower()

    if "password" in lowered or "encrypted" in lowered:
        return "This PDF is password-protected, so it can't be compressed."

    if not text:
        return f"Ghostscript stopped unexpectedly (exit code {returncode})."

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    summary = " ".join(lines[:3])
    return summary if len(summary) <= 400 else summary[:397] + "..."


@dataclass(slots=True)
class _GsOutcome:
    cancelled: bool
    timed_out: bool
    returncode: int | None
    stdout: str
    stderr: str
    elapsed: float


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

        Uses an argument list (never a shell), ``-dSAFER``, and absolute
        paths (so nothing can be mistaken for an option). ``%`` in the output
        path is escaped as ``%%``.
        """
        gs_path = self.gs_path
        if gs_path is None:
            raise GhostscriptNotFoundError(GS_MISSING_MESSAGE)

        command = [gs_path, "-dSAFER"]
        command.extend(profile.gs_args())
        command.append(f"-sOutputFile={_escape_percent(output_path.absolute())}")
        command.append(str(input_path.absolute()))

        return command

    def _run(
        self,
        command: list[str],
        cancel_event: threading.Event | None,
        timeout: float | None,
    ) -> _GsOutcome:
        """Run Ghostscript, polling for cancellation and timeout."""
        start = time.perf_counter()
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        cancelled = False
        timed_out = False
        stdout_text = ""
        stderr_text = ""

        try:
            if cancel_event is None:
                try:
                    stdout_text, stderr_text = process.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _terminate_and_reap(process)
            else:
                # Popen can't wait on a process and a threading.Event at the
                # same time, so poll communicate() in 0.2 s slices: this costs
                # almost no CPU and keeps cancellation latency under ~200 ms.
                deadline = start + timeout if timeout is not None else None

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
            # Interrupts and unexpected errors must never leave a child behind.
            _terminate_and_reap(process)
            raise

        return _GsOutcome(
            cancelled=cancelled,
            timed_out=timed_out,
            returncode=process.returncode,
            stdout=stdout_text or "",
            stderr=stderr_text or "",
            elapsed=time.perf_counter() - start,
        )

    @staticmethod
    def _commit(temp_path: Path, output_path: Path, overwrite: bool) -> None:
        """Move the finished temp file into place.

        Without ``overwrite`` the move never replaces an existing file, even
        if one appeared after the earlier existence check (FileExistsError).
        """
        if overwrite:
            os.replace(temp_path, output_path)
            return

        try:
            os.link(temp_path, output_path)
        except FileExistsError:
            raise
        except OSError:
            # Hard links unavailable (some file systems): best-effort fallback.
            if output_path.exists():
                raise FileExistsError(str(output_path)) from None
            os.replace(temp_path, output_path)
            return

        _remove_quietly(temp_path)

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

        Guarantees:

        - refuses to run if input and output are the same file
        - refuses to overwrite an existing output unless ``overwrite=True``
        - writes to a temp file and only then moves it into place, so a
          failure, cancel or timeout never leaves a partial output and never
          deletes an existing one
        - never modifies or deletes the input file
        - validates the output PDF header before reporting success
        """
        input_path = Path(input_path)
        output_path = Path(output_path)

        def failed(message: str, **extra: object) -> CompressionResult:
            logger.error("%s: %s", input_path, message)
            return CompressionResult(
                input_path=input_path,
                output_path=None,
                status=CompressionStatus.FAILED,
                error=message,
                **extra,  # type: ignore[arg-type]
            )

        if is_same_path(input_path, output_path):
            return failed("The output path is the same as the input path.")

        if output_path.exists() and not overwrite:
            return failed(
                f"The output file already exists: {output_path} "
                "(use --overwrite to replace it)."
            )

        if self.gs_path is None:
            return failed(GS_MISSING_MESSAGE)

        try:
            ensure_parent_dir(output_path, create_parents)
        except OSError as exc:
            return failed(str(exc))

        try:
            original_size = input_path.stat().st_size
        except OSError as exc:
            return failed(f"Could not read '{input_path.name}': {exc}")

        temp_path = output_path.absolute().parent / f".pdfxz-{uuid.uuid4().hex}.tmp"
        command = self.build_command(input_path, temp_path, profile)

        logger.debug("Running: %s", " ".join(command))
        logger.info(
            "Compressing '%s' -> '%s' (profile: %s)",
            input_path,
            output_path,
            profile.key,
        )

        effective_timeout: float | None = (
            DEFAULT_GS_TIMEOUT if timeout is None else float(timeout)
        )
        if effective_timeout is not None and effective_timeout <= 0:
            effective_timeout = None

        try:
            try:
                outcome = self._run(command, cancel_event, effective_timeout)
            except OSError as exc:
                return failed(
                    f"Could not start Ghostscript: {exc}",
                    original_size=original_size,
                )

            if outcome.timed_out:
                seconds = cast("float", effective_timeout)
                return failed(
                    f"Ghostscript took longer than {seconds:.0f}s and was stopped.",
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                )

            if outcome.cancelled:
                logger.info("Compression cancelled by user: %s", input_path)
                return CompressionResult(
                    input_path=input_path,
                    output_path=None,
                    status=CompressionStatus.CANCELLED,
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                    error="Stopped by you.",
                )

            if outcome.returncode != 0:
                return failed(
                    _friendly_error(
                        outcome.stderr or outcome.stdout, outcome.returncode
                    ),
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                )

            if not temp_path.exists():
                return failed(
                    "Ghostscript finished but produced no output file.",
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                )

            validation = validate_pdf(temp_path)
            if not validation.ok:
                return failed(
                    validation.reason or "Ghostscript produced an invalid PDF.",
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                )

            try:
                compressed_size = temp_path.stat().st_size
            except OSError as exc:
                return failed(
                    f"Could not read the output size: {exc}",
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                )

            try:
                self._commit(temp_path, output_path, overwrite)
            except FileExistsError:
                return failed(
                    f"The output file already exists: {output_path} "
                    "(use --overwrite to replace it).",
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                )
            except OSError as exc:
                return failed(
                    f"Could not save the result to '{output_path}': {exc}",
                    original_size=original_size,
                    elapsed_seconds=outcome.elapsed,
                )
        finally:
            # No-op after a successful commit; removes the temp file otherwise.
            _remove_quietly(temp_path)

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
            outcome.elapsed,
        )

        return CompressionResult(
            input_path=input_path,
            output_path=output_path,
            status=status,
            original_size=original_size,
            compressed_size=compressed_size,
            elapsed_seconds=outcome.elapsed,
        )
