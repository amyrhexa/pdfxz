from __future__ import annotations

from pathlib import Path

from pdfxz.models import BatchResult, CompressionResult, CompressionStatus


def test_batch_result_counters_separation():
    results = [
        CompressionResult(
            Path("a.pdf"), Path("out/a.pdf"), CompressionStatus.SUCCESS, 1000, 500
        ),
        CompressionResult(
            Path("b.pdf"), Path("out/b.pdf"), CompressionStatus.UNCHANGED, 1000, 1000
        ),
        CompressionResult(
            Path("c.pdf"), Path("out/c.pdf"), CompressionStatus.LARGER, 1000, 1200
        ),
        CompressionResult(Path("d.pdf"), None, CompressionStatus.FAILED, 1000, None),
        CompressionResult(Path("e.pdf"), None, CompressionStatus.SKIPPED, 0, None),
        CompressionResult(Path("f.pdf"), None, CompressionStatus.CANCELLED, 1000, None),
    ]
    batch = BatchResult(results=results)

    assert batch.total == 6
    assert batch.completed == 3
    assert batch.succeeded == 1
    assert batch.unchanged == 1
    assert batch.larger == 1
    assert batch.failed == 1
    assert batch.skipped == 1
    assert batch.cancelled_count == 1
    assert batch.successful == 3  # Deprecated alias check


def test_failed_files_do_not_produce_ghost_savings():
    results = [
        CompressionResult(
            Path("a.pdf"), Path("out/a.pdf"), CompressionStatus.SUCCESS, 1000, 500
        ),
        CompressionResult(
            Path("failed.pdf"), None, CompressionStatus.FAILED, 50000, None
        ),
    ]
    batch = BatchResult(results=results)

    # Failed file must not contribute 50000 to saved_bytes
    assert batch.saved_bytes == 500


def test_zero_byte_files_aggregation():
    results = [
        CompressionResult(
            Path("empty.pdf"), Path("out/empty.pdf"), CompressionStatus.SUCCESS, 0, 0
        ),
    ]
    batch = BatchResult(results=results)

    assert batch.original_size == 0
    assert batch.compressed_size == 0
    assert batch.saved_bytes == 0
    assert batch.reduction_percent == 0.0


def test_compression_result_ratio():
    ok = CompressionResult(
        Path("a.pdf"), Path("out.pdf"), CompressionStatus.SUCCESS, 1000, 500
    )
    assert ok.ratio == 2.0

    zero_comp = CompressionResult(
        Path("b.pdf"), Path("out.pdf"), CompressionStatus.SUCCESS, 1000, 0
    )
    assert zero_comp.ratio is None

    no_comp = CompressionResult(
        Path("c.pdf"), None, CompressionStatus.FAILED, 1000, None
    )
    assert no_comp.ratio is None
