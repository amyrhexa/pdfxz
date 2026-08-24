"""Input discovery and validation.

The scanner has no knowledge of Ghostscript or compression - it only
answers two questions:

1. Which files look like PDF candidates?
2. Is this particular file actually a valid, readable PDF?
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PDF_MAGIC = b"%PDF-"
_HEADER_SCAN_LIMIT = 1024
_BOM_AND_WHITESPACE = b"\xef\xbb\xbf \t\r\n"


@dataclass(slots=True)
class ValidationResult:
    """Outcome of validating a single candidate file as a real PDF."""

    ok: bool
    reason: str | None = None


def validate_pdf(path: Path) -> ValidationResult:
    """Validate that `path` exists, is a readable regular file, and begins
    with the PDF signature.

    A UTF-8 BOM and leading whitespace are tolerated before the signature.
    Extension is not trusted on its own - the magic header is always checked.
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

    cleaned_header = header.lstrip(_BOM_AND_WHITESPACE)

    if not cleaned_header.startswith(PDF_MAGIC):
        return ValidationResult(
            False,
            f"'{path.name}' is not a valid PDF file (missing %PDF- signature).",
        )

    return ValidationResult(True)


def discover_pdfs(root: Path, recursive: bool = False) -> list[Path]:
    """Discover candidate PDF files under `root`.

    Discovery is extension-based only; full signature validation happens
    separately via `validate_pdf`, so invalid files are reported per-file
    downstream rather than silently dropped during discovery.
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
