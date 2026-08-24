from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

FAKE_GS_SCRIPT = Path(__file__).parent / "fixtures" / "fake_gs.py"

VALID_PDF_BYTES = (
    b"%PDF-1.4\n"
    b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
    b"trailer\n<< /Root 1 0 R >>\n"
    b"%%EOF\n"
) * 20

INVALID_PDF_BYTES = b"This is not a real PDF file, just plain text.\n" * 5


@pytest.fixture(autouse=True)
def isolated_pdfxz_config(tmp_path: Path, monkeypatch):
    """Keep pdfxz config writes inside the test environment."""
    monkeypatch.setenv("PDFXZ_CONFIG_DIR", str(tmp_path / "pdfxz-config"))


@pytest.fixture()
def make_pdf(tmp_path: Path):
    """Factory fixture: make_pdf('name.pdf') -> Path, with a valid %PDF- header."""

    def _make(
        name: str = "input.pdf",
        content: bytes = VALID_PDF_BYTES,
        directory: Path | None = None,
    ) -> Path:
        target_dir = directory if directory is not None else tmp_path
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / name
        path.write_bytes(content)
        return path

    return _make


@pytest.fixture()
def mock_gs(monkeypatch, tmp_path: Path):
    """Point pdfxz's Ghostscript discovery at a platform-appropriate launcher.

    This avoids relying on direct execution of fake_gs.py, which is not
    portable across all platforms and filesystem configurations.
    """
    monkeypatch.setenv("FAKE_GS_MODE", "success")

    if os.name == "nt":
        shim = tmp_path / "gs.cmd"
        shim.write_text(f'@echo off\r\n"{sys.executable}" "{FAKE_GS_SCRIPT}" %*\r\n')
    else:
        shim = tmp_path / "gs"
        shim.write_text(
            f"#!/bin/sh\nexec '{sys.executable}' '{FAKE_GS_SCRIPT}' \"$@\"\n"
        )
        shim.chmod(0o755)

    monkeypatch.setattr(
        "pdfxz.compressor.locate_ghostscript",
        lambda explicit_path=None: str(shim),
    )

    return str(shim)


@pytest.fixture()
def no_gs(monkeypatch):
    """Simulate Ghostscript being entirely absent from PATH."""
    monkeypatch.setattr(
        "pdfxz.compressor.locate_ghostscript", lambda explicit_path=None: None
    )
