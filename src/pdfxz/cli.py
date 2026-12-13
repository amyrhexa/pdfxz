"""Command-line interface.

Running ``pdfxz`` with no INPUT opens the friendly interactive TUI. Giving
an INPUT (and optionally an OUTPUT) runs entirely non-interactively, which is
what scripts should use. ``--no-tui`` makes a missing INPUT an error instead
of opening the TUI.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

from . import __version__
from .compressor import GS_MISSING_MESSAGE, PDFCompressor
from .formatting import format_bytes, format_duration, format_size_change
from .models import BatchResult, CompressionResult, CompressionStatus
from .profiles import DEFAULT_QUALITY, QUALITY_ORDER, get_profile
from .utils import configure_logging
from .workers import BatchPlanError, BatchRunner, ProgressEvent, build_batch_jobs

logger = logging.getLogger("pdfxz.cli")


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected an integer") from exc

    if parsed < 1:
        raise argparse.ArgumentTypeError("must be 1 or greater")

    return parsed


def _non_negative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a number") from exc

    if parsed < 0:
        raise argparse.ArgumentTypeError("must be 0 or greater")

    return parsed


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI's argument parser."""
    parser = argparse.ArgumentParser(
        prog="pdfxz",
        description=(
            "Shrink PDF files with Ghostscript, interactively or from the command line."
        ),
        epilog=(
            "Examples:\n\n"
            "  pdfxz                                   open the interactive TUI\n"
            "  pdfxz paper.pdf                         save paper_compressed.pdf\n"
            "  pdfxz input.pdf output.pdf              save to a specific file\n"
            "  pdfxz input.pdf -o ~/small              save into a folder\n"
            "  pdfxz ~/papers -o ~/small -r            shrink a whole folder tree\n"
            "  pdfxz ~/papers -o ~/small -q strong -r --jobs 4"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "input",
        nargs="?",
        type=Path,
        metavar="INPUT",
        help="A PDF file or a folder containing PDFs.",
    )
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        metavar="OUTPUT",
        help="Output PDF file or folder (positional form).",
    )
    parser.add_argument(
        "-o",
        "--output",
        dest="output_opt",
        type=Path,
        metavar="PATH",
        help=(
            "Output PDF file or folder. A path that doesn't exist yet and "
            "doesn't end in .pdf is treated as a folder and created."
        ),
    )
    parser.add_argument(
        "-p",
        "--parents",
        action="store_true",
        help=argparse.SUPPRESS,  # kept for backwards compatibility; now the default
    )
    parser.add_argument(
        "-q",
        "--quality",
        choices=list(QUALITY_ORDER),
        default=DEFAULT_QUALITY,
        metavar="LEVEL",
        help=(
            "Compression level, lightest to strongest: "
            + ", ".join(QUALITY_ORDER)
            + f" (default: {DEFAULT_QUALITY})."
        ),
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Include sub-folders when INPUT is a folder (default: top level only).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing output files instead of reporting an error.",
    )
    parser.add_argument(
        "--jobs",
        type=_positive_int,
        default=1,
        metavar="N",
        help="Number of Ghostscript jobs to run in parallel (default: 1).",
    )
    parser.add_argument(
        "--timeout",
        type=_non_negative_float,
        default=None,
        metavar="SECONDS",
        help="Per-file time limit in seconds (default: 1800; 0 means no limit).",
    )
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="Never open the TUI; exit with an error if INPUT is missing.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Verbose logging (to stderr; to pdfxz.log in the config folder in the TUI).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"pdfxz {__version__}",
    )

    return parser


def _resolve_output_arg(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
) -> Path | None:
    """Reconcile the positional OUTPUT and -o/--output forms."""
    if args.output_opt is not None and args.output is not None:
        parser.error(
            "specify OUTPUT either positionally or with -o/--output, not both."
        )

    return args.output_opt if args.output_opt is not None else args.output


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``pdfxz`` command."""
    parser = build_parser()
    args = parser.parse_args(argv)

    launching_tui = args.input is None and not args.no_tui
    configure_logging(args.debug, tui=launching_tui)
    logger.debug("Parsed CLI arguments: %s", vars(args))

    output_arg = _resolve_output_arg(args, parser)

    if args.input is None:
        if args.no_tui:
            parser.error("INPUT is required when --no-tui is set.")
        return _launch_tui()

    return _run_cli(args.input, output_arg, args)


def _launch_tui() -> int:
    try:
        from .app import PDFXZApp
    except ImportError as exc:  # pragma: no cover - textual is a hard dependency
        print(f"Could not start the interactive interface: {exc}", file=sys.stderr)
        return 1

    PDFXZApp().run()
    return 0


def _run_cli(
    input_path: Path,
    output_arg: Path | None,
    args: argparse.Namespace,
) -> int:
    input_path = input_path.expanduser()
    profile = get_profile(args.quality)
    compressor = PDFCompressor()

    if not input_path.exists():
        print(f"Input path does not exist: {input_path}", file=sys.stderr)
        return 1

    if not compressor.is_available():
        print(GS_MISSING_MESSAGE, file=sys.stderr)
        return 1

    try:
        jobs = build_batch_jobs(
            input_path,
            output_arg,
            recursive=args.recursive,
            uniquify=False,
        )
    except BatchPlanError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"Found {len(jobs)} PDF file(s) in {input_path}")

    runner = BatchRunner(compressor)
    cancel_event = threading.Event()

    def on_progress(event: ProgressEvent) -> None:
        _print_result_line(event.result, event.done, event.total)

    try:
        batch = runner.run(
            jobs,
            profile,
            overwrite=args.overwrite,
            create_parents=True,
            on_progress=on_progress,
            cancel_event=cancel_event,
            max_workers=args.jobs,
            timeout=args.timeout,
        )
    except KeyboardInterrupt:
        cancel_event.set()
        print("\nStopped. No partial files were left behind.", file=sys.stderr)
        return 130

    _print_summary(batch)

    return 0 if (batch.problems == 0 and batch.cancelled_count == 0) else 1


_LINE_TAGS = {
    CompressionStatus.SUCCESS: "OK",
    CompressionStatus.UNCHANGED: "SAME",
    CompressionStatus.LARGER: "LARGER",
    CompressionStatus.SKIPPED: "SKIP",
    CompressionStatus.FAILED: "FAIL",
    CompressionStatus.CANCELLED: "STOP",
}


def _print_result_line(result: CompressionResult, index: int, total: int) -> None:
    prefix = f"[{index}/{total}]"
    name = result.input_path.name
    tag = f"{_LINE_TAGS[result.status]:<7}"

    if result.status in (CompressionStatus.SKIPPED, CompressionStatus.FAILED):
        print(f"{prefix} {tag}{name}: {result.error}")
    elif result.status == CompressionStatus.CANCELLED:
        print(f"{prefix} {tag}{name}")
    else:
        original = result.original_size or 0
        compressed = result.compressed_size or 0
        change = format_size_change(original, compressed)
        print(
            f"{prefix} {tag}{name}: "
            f"{format_bytes(original)} -> {format_bytes(compressed)} ({change})"
        )


def _print_summary(batch: BatchResult) -> None:
    print()
    print("=" * 60)
    print("PDFXZ REPORT")
    print("=" * 60)
    print(f"Files found        {batch.total}")
    print(f"Completed          {batch.completed}")

    if batch.unchanged:
        print(f"Same size          {batch.unchanged}")

    if batch.larger:
        print(f"Got bigger         {batch.larger}")

    print(f"Failed             {batch.failed}")

    if batch.skipped:
        print(f"Skipped (not PDF)  {batch.skipped}")

    if batch.cancelled_count:
        print(f"Stopped            {batch.cancelled_count}")

    print()
    print(f"Original size      {format_bytes(batch.original_size)}")
    print(f"Compressed size    {format_bytes(batch.compressed_size)}")
    print(f"Total saved        {format_bytes(batch.saved_bytes)}")
    print(f"Reduction          {batch.reduction_percent:.2f}%")
    print(f"Elapsed time       {format_duration(batch.elapsed_seconds)}")

    largest = batch.largest_saving
    if largest and largest.saved_bytes > 0:
        print()
        print(
            f"Biggest saving: {largest.input_path.name}  "
            f"-{format_bytes(largest.saved_bytes)}"
        )

    print("=" * 60)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
