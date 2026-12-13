from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from pdfxz.compressor import PDFCompressor
from pdfxz.formatting import (
    format_bytes,
    format_duration,
    format_mb,
    format_size_change,
    status_label,
    truncate_filename,
)
from pdfxz.models import BatchResult, CompressionResult, CompressionStatus
from pdfxz.profiles import QUALITY_ORDER, QUALITY_PROFILES, get_profile
from pdfxz.scanner import discover_pdfs, validate_pdf
from pdfxz.utils import (
    default_output_name,
    plan_single_output,
    unique_output_path,
)

S = CompressionStatus


# ---------------------------------------------------------------- formatting
def test_formatting_basics():
    assert format_bytes(0) == "0 B"
    assert format_bytes(1536) == "1.50 KB"
    assert format_duration(75) == "01:15"
    assert format_duration(3725) == "01:02:05"
    assert format_mb(1024 * 1024) == "1.00 MB"
    assert truncate_filename("abcdefghij", 5) == "abcd\u2026"
    assert format_size_change(100, 50).startswith("-")
    assert format_size_change(100, 150).startswith("+")
    assert {status_label(s) for s in S} == {
        "Shrunk",
        "Same size",
        "Got bigger",
        "Skipped",
        "Problem",
        "Stopped",
    }


# -------------------------------------------------------------------- models
def test_batch_totals_only_cover_measured_files():
    ok = CompressionResult(Path("a.pdf"), Path("o"), S.SUCCESS, 1000, 400)
    failed = CompressionResult(Path("b.pdf"), None, S.FAILED, 5000, None)
    cancelled = CompressionResult(Path("c.pdf"), None, S.CANCELLED)
    batch = BatchResult([ok, failed, cancelled])
    assert batch.original_size == 1000
    assert batch.compressed_size == 400
    assert batch.saved_bytes == batch.original_size - batch.compressed_size == 600
    assert batch.reduction_percent == pytest.approx(60.0)
    assert batch.problems == 1 and batch.cancelled_count == 1


def test_unmeasured_result_has_no_sizes():
    result = CompressionResult(Path("a.pdf"), None, S.SKIPPED)
    assert result.original_size is None and result.saved_bytes == 0


# ------------------------------------------------------------------- scanner
def test_validate_pdf_accepts_junk_before_header(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(b"\xef\xbb\xbf  \n%PDF-1.7\n")
    assert validate_pdf(p).ok


def test_validate_pdf_rejects_fake(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_text("hello")
    assert not validate_pdf(p).ok
    assert not validate_pdf(tmp_path / "missing.pdf").ok


def test_discover_sorted_and_recursive(tmp_path, pdf_factory):
    pdf_factory(tmp_path / "b.pdf")
    pdf_factory(tmp_path / "sub" / "a.PDF")
    assert [p.name for p in discover_pdfs(tmp_path)] == ["b.pdf"]
    assert len(discover_pdfs(tmp_path, recursive=True)) == 2


# ------------------------------------------------------------------ profiles
def test_profiles_ordered_and_complete():
    assert set(QUALITY_ORDER) == set(QUALITY_PROFILES)
    res = [QUALITY_PROFILES[k].color_image_resolution for k in QUALITY_ORDER]
    assert res == sorted(res, reverse=True)
    with pytest.raises(KeyError):
        get_profile("nope")


# --------------------------------------------------------------------- utils
def test_plan_single_output_rules(tmp_path):
    src = tmp_path / "paper.pdf"
    assert plan_single_output(src, None) == tmp_path / "paper_compressed.pdf"
    # non-existent path without .pdf is a FOLDER (previously created a bare file)
    assert (
        plan_single_output(src, tmp_path / "small")
        == tmp_path / "small" / "paper_compressed.pdf"
    )
    assert plan_single_output(src, tmp_path / "out.pdf") == tmp_path / "out.pdf"
    assert (
        plan_single_output(src, tmp_path / "x.pdf", output_is_directory=True)
        == tmp_path / "x.pdf" / "paper_compressed.pdf"
    )
    assert default_output_name(Path("a.PDF")) == "a_compressed.PDF"


def test_unique_output_path_tracks_batch_and_case(tmp_path):
    taken: set[str] = set()
    a = unique_output_path(tmp_path / "a.pdf", taken)
    b = unique_output_path(tmp_path / "a.pdf", taken)
    c = unique_output_path(tmp_path / "A.pdf", taken)
    assert (
        a.name == "a.pdf"
        and b.name == "a (2).pdf"
        and c.name == "A (2).pdf"
        or c.name == "A (3).pdf"
    )
    (tmp_path / "z.pdf").write_text("x")
    assert unique_output_path(tmp_path / "z.pdf").name == "z (2).pdf"


# ---------------------------------------------------------------- compressor
P = get_profile("balanced")


def test_success_and_no_temp_left(tmp_path, fake_gs, pdf_factory):
    src = pdf_factory(tmp_path / "in.pdf", 8000)
    out = tmp_path / "out.pdf"
    r = PDFCompressor().compress(src, out, P)
    assert r.status == S.SUCCESS and out.exists()
    assert r.compressed_size < r.original_size
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".pdfxz")] == []
    assert src.exists()


@pytest.mark.parametrize(
    "mode,status", [("unchanged", S.UNCHANGED), ("larger", S.LARGER)]
)
def test_size_outcomes(tmp_path, fake_gs, pdf_factory, monkeypatch, mode, status):
    monkeypatch.setenv("FAKE_GS_MODE", mode)
    src = pdf_factory(tmp_path / "in.pdf")
    assert PDFCompressor().compress(src, tmp_path / "o.pdf", P).status == status


@pytest.mark.parametrize("mode", ["fail", "no_output", "bad_header", "password"])
def test_failures_leave_nothing(tmp_path, fake_gs, pdf_factory, monkeypatch, mode):
    monkeypatch.setenv("FAKE_GS_MODE", mode)
    src = pdf_factory(tmp_path / "in.pdf")
    out = tmp_path / "o.pdf"
    r = PDFCompressor().compress(src, out, P)
    assert r.status == S.FAILED and r.error and not out.exists()
    assert list(tmp_path.glob(".pdfxz*")) == []
    if mode == "password":
        assert "password" in r.error.lower()


def test_failed_overwrite_keeps_existing_output(
    tmp_path, fake_gs, pdf_factory, monkeypatch
):
    """Regression: --overwrite + failure used to delete the old output."""
    monkeypatch.setenv("FAKE_GS_MODE", "fail")
    src = pdf_factory(tmp_path / "in.pdf")
    out = pdf_factory(tmp_path / "o.pdf", 123)
    r = PDFCompressor().compress(src, out, P, overwrite=True)
    assert r.status == S.FAILED
    assert out.read_bytes().startswith(b"%PDF") and out.stat().st_size == 123


def test_overwrite_replaces(tmp_path, fake_gs, pdf_factory):
    src = pdf_factory(tmp_path / "in.pdf", 8000)
    out = pdf_factory(tmp_path / "o.pdf", 123)
    assert PDFCompressor().compress(src, out, P, overwrite=True).status == S.SUCCESS
    assert out.stat().st_size != 123


def test_refuses_existing_and_same_path(tmp_path, fake_gs, pdf_factory):
    src = pdf_factory(tmp_path / "in.pdf")
    out = pdf_factory(tmp_path / "o.pdf", 99)
    assert "already exists" in PDFCompressor().compress(src, out, P).error
    assert out.stat().st_size == 99
    assert "same" in PDFCompressor().compress(src, src, P, overwrite=True).error


def test_parent_dirs(tmp_path, fake_gs, pdf_factory):
    src = pdf_factory(tmp_path / "in.pdf")
    out = tmp_path / "a" / "b" / "o.pdf"
    assert PDFCompressor().compress(src, out, P).status == S.FAILED
    assert (
        PDFCompressor().compress(src, out, P, create_parents=True).status == S.SUCCESS
    )


def test_percent_in_path(tmp_path, fake_gs, pdf_factory):
    src = pdf_factory(tmp_path / "50% done.pdf")
    out = tmp_path / "100%" / "50% done_compressed.pdf"
    cmd = PDFCompressor().build_command(src, out, P)
    assert any(a.startswith("-sOutputFile=") and "100%%" in a for a in cmd)
    assert (
        PDFCompressor().compress(src, out, P, create_parents=True).status == S.SUCCESS
    )
    assert out.exists()


def test_cancel_and_timeout(tmp_path, fake_gs, pdf_factory, monkeypatch):
    monkeypatch.setenv("FAKE_GS_MODE", "slow")
    src = pdf_factory(tmp_path / "in.pdf")
    ev = threading.Event()
    threading.Timer(0.4, ev.set).start()
    t = time.perf_counter()
    r = PDFCompressor().compress(src, tmp_path / "o.pdf", P, cancel_event=ev)
    assert r.status == S.CANCELLED and time.perf_counter() - t < 5
    r = PDFCompressor().compress(src, tmp_path / "o2.pdf", P, timeout=0.5)
    assert r.status == S.FAILED and "longer than" in r.error
    assert list(tmp_path.glob(".pdfxz*")) == []


def test_missing_gs(tmp_path, monkeypatch, pdf_factory):
    monkeypatch.setenv("PDFXZ_GS_PATH", str(tmp_path / "nope"))
    monkeypatch.setenv("PATH", str(tmp_path))
    r = PDFCompressor().compress(pdf_factory(tmp_path / "i.pdf"), tmp_path / "o.pdf", P)
    assert r.status == S.FAILED and "Ghostscript" in r.error
    assert not (tmp_path / "o.pdf").exists()
