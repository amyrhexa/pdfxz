"""Input discovery and validation.

The scanner has no knowledge of Ghostscript or compression. It answers two
questions: which files look like PDF candidates, and is this particular
file really a readable PDF?
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PDF_MAGIC = b"%PDF-"
_HEADER_SCAN_LIMIT = 1024


@dataclass(slots=True)
class ValidationResult:
    """Outcome of validating a single candidate file as a real PDF."""

    ok: bool
    reason: str | None = None


def validate_pdf(path: Path) -> ValidationResult:
    """Check that ``path`` is a readable regular file containing a PDF header.

    Like most PDF readers, the ``%PDF-`` marker may appear anywhere in the
    first 1024 bytes (some producers prepend a BOM, whitespace or junk).
    The extension is never trusted on its own.
    """
    if not path.exists():
        return ValidationResult(False, f"File does not exist: {path}")

    if not path.is_file():
        return ValidationResult(False, f"Not a regular file: {path}")

    try:
        readable = os.access(path, os.R_OK)
    except OSError:
        readable = False

    if not readable:
        return ValidationResult(False, f"File is not readable: {path}")

    try:
        with path.open("rb") as pdf_file:
            header = pdf_file.read(_HEADER_SCAN_LIMIT)
    except OSError as exc:
        return ValidationResult(False, f"Could not read file: {exc}")

    if PDF_MAGIC not in header:
        return ValidationResult(
            False,
            f"'{path.name}' doesn't look like a real PDF (missing %PDF- header).",
        )

    return ValidationResult(True)


def discover_pdfs(root: Path, recursive: bool = False) -> list[Path]:
    """Discover candidate PDF files under ``root`` (extension-based, sorted).

    Signature validation happens later via `validate_pdf`, so fake PDFs are
    reported per file instead of being silently dropped.
    """
    if root.is_file():
        return [root] if root.suffix.lower() == ".pdf" else []

    if not root.is_dir():
        return []

    entries = root.rglob("*") if recursive else root.iterdir()

    found = [
        entry for entry in entries if entry.is_file() and entry.suffix.lower() == ".pdf"
    ]

    return sorted(found)
