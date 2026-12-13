from __future__ import annotations

import threading

import pytest
from conftest import has_real_gs

from pdfxz.cli import main
from pdfxz.compressor import PDFCompressor
from pdfxz.models import CompressionStatus as S
from pdfxz.profiles import get_profile
from pdfxz.workers import BatchPlanError, BatchRunner, build_batch_jobs

P = get_profile("balanced")


# ------------------------------------------------------------------ planning
def test_single_file_defaults_and_folder_output(tmp_path, pdf_factory):
    src = pdf_factory(tmp_path / "paper.pdf")
    assert (
        build_batch_jobs(src, None, recursive=False)[0].output_path.name
        == "paper_compressed.pdf"
    )
    job = build_batch_jobs(src, tmp_path / "newdir", recursive=False)[0]
    assert job.output_path == tmp_path / "newdir" / "paper_compressed.pdf"


def test_tui_style_single_file_output_is_a_folder(tmp_path, pdf_factory):
    src = pdf_factory(tmp_path / "paper.pdf")
    job = build_batch_jobs(
        src, tmp_path / "x.pdf", recursive=True, uniquify=True, output_is_directory=True
    )[0]
    assert job.output_path.parent == tmp_path / "x.pdf"


def test_directory_mirrors_structure(tmp_path, pdf_factory):
    root = tmp_path / "in"
    pdf_factory(root / "a" / "r.pdf")
    pdf_factory(root / "b" / "r.pdf")
    jobs = build_batch_jobs(root, tmp_path / "out", recursive=True)
    assert {j.output_path.relative_to(tmp_path / "out").as_posix() for j in jobs} == {
        "a/r_compressed.pdf",
        "b/r_compressed.pdf",
    }


def test_planning_errors(tmp_path, pdf_factory):
    root = tmp_path / "in"
    pdf_factory(root / "a.pdf")
    with pytest.raises(BatchPlanError):
        build_batch_jobs(tmp_path / "missing", None, recursive=False)
    with pytest.raises(BatchPlanError):
        build_batch_jobs(root, root / "sub", recursive=True)
    with pytest.raises(BatchPlanError):
        build_batch_jobs(tmp_path, None, recursive=False)  # no PDFs at top level
    (tmp_path / "n.txt").write_text("x")
    with pytest.raises(BatchPlanError):
        build_batch_jobs(tmp_path / "n.txt", None, recursive=False)


def test_colliding_outputs(tmp_path, pdf_factory):
    root = tmp_path / "in"
    pdf_factory(root / "r.pdf")
    pdf_factory(root / "r.PDF")
    jobs = build_batch_jobs(root, tmp_path / "out", recursive=False, uniquify=True)
    assert (
        len({str(j.output_path).casefold() for j in jobs})
        == len(jobs)
        == len(set(j.output_path for j in jobs))
    )


# -------------------------------------------------------------------- runner
def _jobs(tmp_path, pdf_factory, n=3):
    root = tmp_path / "in"
    for i in range(n):
        pdf_factory(root / f"f{i}.pdf", 6000)
    return build_batch_jobs(root, tmp_path / "out", recursive=False)


def test_sequential_and_parallel_report_job_index(tmp_path, fake_gs, pdf_factory):
    jobs = _jobs(tmp_path, pdf_factory, 4)
    for workers in (1, 3):
        seen = []
        batch = BatchRunner(PDFCompressor()).run(
            jobs,
            P,
            overwrite=True,
            create_parents=True,
            max_workers=workers,
            on_progress=lambda e: seen.append(e),
        )
        assert batch.succeeded == 4
        assert sorted(e.job_index for e in seen) == [0, 1, 2, 3]
        assert [e.done for e in seen] == [1, 2, 3, 4]
        assert all(jobs[e.job_index].input_path == e.result.input_path for e in seen)
        assert [r.input_path for r in batch.results] == [j.input_path for j in jobs]


def test_fake_pdf_is_skipped_not_run(tmp_path, fake_gs, pdf_factory):
    jobs = _jobs(tmp_path, pdf_factory, 2)
    jobs[0].input_path.write_text("nope")
    batch = BatchRunner(PDFCompressor()).run(jobs, P, create_parents=True)
    assert [r.status for r in batch.results] == [S.SKIPPED, S.SUCCESS]
    assert batch.original_size - batch.compressed_size == batch.saved_bytes


def test_cancel_marks_remaining(tmp_path, fake_gs, pdf_factory):
    jobs = _jobs(tmp_path, pdf_factory, 3)
    ev = threading.Event()
    ev.set()
    batch = BatchRunner(PDFCompressor()).run(jobs, P, cancel_event=ev)
    assert batch.cancelled and batch.cancelled_count == 3


# ----------------------------------------------------------------------- CLI
def test_cli_folder_without_parents_flag_works(tmp_path, fake_gs, pdf_factory, capsys):
    """Regression: README examples failed every file without -p."""
    root = tmp_path / "papers"
    pdf_factory(root / "a.pdf", 6000)
    pdf_factory(root / "b.pdf", 6000)
    assert main([str(root), "-o", str(tmp_path / "new" / "deeper")]) == 0
    assert len(list((tmp_path / "new" / "deeper").glob("*.pdf"))) == 2
    assert main([str(root)]) == 0  # default <name>_compressed folder
    assert (tmp_path / "papers_compressed" / "a_compressed.pdf").exists()
    assert "Reduction" in capsys.readouterr().out


def test_cli_single_file_to_new_folder(tmp_path, fake_gs, pdf_factory):
    src = pdf_factory(tmp_path / "p.pdf", 6000)
    assert main([str(src), "-o", str(tmp_path / "small")]) == 0
    assert (tmp_path / "small" / "p_compressed.pdf").exists()
    assert main([str(src), str(tmp_path / "exact.pdf")]) == 0
    assert (tmp_path / "exact.pdf").exists()


def test_cli_existing_output_fails_then_overwrite(tmp_path, fake_gs, pdf_factory):
    src = pdf_factory(tmp_path / "p.pdf", 6000)
    assert main([str(src)]) == 0
    assert main([str(src)]) == 1
    assert main([str(src), "--overwrite"]) == 0


def test_cli_exit_codes_and_args(tmp_path, fake_gs, pdf_factory, capsys, monkeypatch):
    assert main([str(tmp_path / "missing.pdf")]) == 1
    with pytest.raises(SystemExit):
        main(["--no-tui"])
    with pytest.raises(SystemExit):
        main(["a.pdf", "b.pdf", "-o", "c.pdf"])
    src = pdf_factory(tmp_path / "p.pdf")
    monkeypatch.setenv("FAKE_GS_MODE", "slow")
    assert main([str(src), "--timeout", "0.5"]) == 1
    assert "longer than" in capsys.readouterr().out


def test_cli_larger_is_labelled(tmp_path, fake_gs, pdf_factory, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_GS_MODE", "larger")
    assert main([str(pdf_factory(tmp_path / "p.pdf"))]) == 0
    assert "LARGER" in capsys.readouterr().out


# ----------------------------------------------------------------- real gs
@pytest.mark.skipif(not has_real_gs(), reason="Ghostscript not installed")
def test_real_ghostscript_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("PDFXZ_GS_PATH", raising=False)
    src = tmp_path / "in 50%.pdf"
    import subprocess

    subprocess.run(
        [
            "gs",
            "-q",
            "-dNOPAUSE",
            "-dBATCH",
            "-sDEVICE=pdfwrite",
            f"-sOutputFile={str(src).replace('%', '%%')}",
            "-c",
            "/Helvetica findfont 20 scalefont setfont 50 700 moveto (hello) show showpage",
        ],
        check=True,
    )
    out = tmp_path / "100%" / "out.pdf"
    r = PDFCompressor().compress(src, out, P, create_parents=True)
    assert r.status in (S.SUCCESS, S.UNCHANGED, S.LARGER), r.error
    assert out.read_bytes().startswith(b"%PDF")
    assert list(out.parent.glob(".pdfxz*")) == []
