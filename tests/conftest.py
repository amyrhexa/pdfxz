"""Shared fixtures: PDF factories and a fake Ghostscript executable."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

FAKE_GS = r"""#!__PYTHON__
import os, sys, time
out = None
for a in sys.argv[1:]:
    if a.startswith("-sOutputFile="):
        out = a[len("-sOutputFile="):]
src = sys.argv[-1]
mode = os.environ.get("FAKE_GS_MODE", "success")
if mode == "fail":
    sys.stderr.write("Error: /syntaxerror in pdfwrite\nsecond line\n"); sys.exit(1)
if mode == "password":
    sys.stderr.write("This file requires a password for access."); sys.exit(1)
if mode == "slow":
    time.sleep(30)
if mode == "no_output":
    sys.exit(0)
out = out.replace("%%", "%")
data = open(src, "rb").read()
if mode == "success":
    body = data[: max(len(data) // 2, 16)]
elif mode == "unchanged":
    body = data
elif mode == "larger":
    body = data + b"x" * 500
elif mode == "bad_header":
    body = b"not a pdf at all" * 4
else:
    body = data
open(out, "wb").write(body)
"""


def make_pdf(path: Path, size: int = 4096) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    head = b"%PDF-1.4\n"
    tail = b"\n%%EOF\n"
    path.write_bytes(head + b"0" * max(0, size - len(head) - len(tail)) + tail)
    return path


@pytest.fixture
def pdf_factory():
    return make_pdf


@pytest.fixture
def fake_gs(tmp_path, monkeypatch) -> Path:
    script = tmp_path / "bin" / "fake_gs"
    script.parent.mkdir()
    script.write_text(FAKE_GS.replace("__PYTHON__", sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PDFXZ_GS_PATH", str(script))
    monkeypatch.setenv("PDFXZ_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("FAKE_GS_MODE", "success")
    return script


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("PDFXZ_CONFIG_DIR", str(tmp_path_factory.mktemp("cfg")))


def has_real_gs() -> bool:
    import shutil

    return shutil.which("gs") is not None and not os.environ.get("PDFXZ_GS_PATH")
