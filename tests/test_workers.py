from __future__ import annotations

import pytest

from pdfxz.workers import BatchPlanError, build_batch_jobs


def test_non_recursive_directory_collision_same_path_rejected(tmp_path, make_pdf):
    make_pdf("a.pdf", directory=tmp_path / "papers")
    papers_dir = tmp_path / "papers"

    with pytest.raises(BatchPlanError, match="same as or inside"):
        build_batch_jobs(papers_dir, papers_dir, recursive=False)


def test_non_recursive_directory_collision_nested_path_rejected(tmp_path, make_pdf):
    make_pdf("a.pdf", directory=tmp_path / "papers")
    papers_dir = tmp_path / "papers"
    nested_out = papers_dir / "out"

    with pytest.raises(BatchPlanError, match="same as or inside"):
        build_batch_jobs(papers_dir, nested_out, recursive=False)


def test_single_file_same_path_rejected_at_planning(make_pdf):
    pdf = make_pdf("solo.pdf")

    with pytest.raises(BatchPlanError, match="same as the input path"):
        build_batch_jobs(pdf, pdf, recursive=False)
