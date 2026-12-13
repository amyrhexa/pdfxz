from __future__ import annotations

import asyncio
from pathlib import Path

from textual.widgets import Button, DataTable, Input, Static

from pdfxz.app import (
    ConfigScreen,
    PDFXZApp,
    ProcessingScreen,
    QualitySlider,
    ReportScreen,
)
from pdfxz.config import load_theme
from pdfxz.themes import PDFXZ_THEMES
from pdfxz.workers import BatchJob


async def _wait_for(pilot, predicate, timeout=10.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if predicate():
            return True
        await pilot.pause(0.1)
    return False


async def test_boots_with_default_theme_and_many_themes(fake_gs):
    app = PDFXZApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
        assert app.theme == "pdfxz-aurora"
        assert len(PDFXZ_THEMES) >= 8
        names = app.theme_names()
        assert all(t.name in names for t in PDFXZ_THEMES) and "nord" in names
        for _ in range(len(names)):  # cycling through every theme must never crash
            await pilot.press("ctrl+t")
            await pilot.pause()
    assert load_theme() == app.theme


async def test_saved_theme_restored(fake_gs):
    async with PDFXZApp().run_test() as pilot:
        await pilot.pause()
        pilot.app.theme = "pdfxz-paper"
        await pilot.pause()
    app2 = PDFXZApp()
    async with app2.run_test() as pilot:
        await pilot.pause()
        assert app2.theme == "pdfxz-paper"


async def test_validation_and_friendly_messages(fake_gs, tmp_path, pdf_factory):
    app = PDFXZApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        screen = app.screen
        field = screen.query_one("#input-field", Input)
        button = screen.query_one("#compress-button", Button)
        msg = screen.query_one("#validation-message", Static)
        assert button.disabled

        field.value = str(tmp_path / "nope.pdf")
        await pilot.pause(0.5)
        assert button.disabled and "can't find" in str(msg.render())

        (tmp_path / "a.txt").write_text("x")
        field.value = str(tmp_path / "a.txt")
        await pilot.pause(0.5)
        assert button.disabled and "isn't a PDF" in str(msg.render())

        field.value = str(pdf_factory(tmp_path / "ok.pdf"))
        await pilot.pause(0.5)
        assert not button.disabled and "Ready" in str(msg.render())


async def test_slider_updates_description(fake_gs):
    app = PDFXZApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        slider = app.screen.query_one(QualitySlider)
        slider.focus()
        before = str(app.screen.query_one("#quality-description", Static).render())
        await pilot.press("right")
        await pilot.pause()
        after = str(app.screen.query_one("#quality-description", Static).render())
        assert slider.value == "strong" and before != after
        await pilot.press("home")
        assert slider.value == "maximum"


async def test_full_flow_single_file_to_new_folder(fake_gs, tmp_path, pdf_factory):
    """Regression: a typed, non-existent destination folder must stay a folder."""
    src = pdf_factory(tmp_path / "doc.pdf", 9000)
    dest = tmp_path / "shrunk"
    app = PDFXZApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        screen = app.screen
        screen.query_one("#input-field", Input).value = str(src)
        screen.query_one("#output-field", Input).value = str(dest)
        await pilot.pause(0.5)
        await pilot.click("#compress-button")
        assert await _wait_for(pilot, lambda: isinstance(app.screen, ReportScreen))
        table = app.screen.query_one("#report-table", DataTable)
        assert table.row_count == 1
        assert "All done" in str(
            app.screen.query_one("#report-headline", Static).render()
        )
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
    assert (dest / "doc_compressed.pdf").is_file()
    assert src.exists()


async def test_stop_marks_rest_and_cleans_up(
    fake_gs, tmp_path, pdf_factory, monkeypatch
):
    monkeypatch.setenv("FAKE_GS_MODE", "slow")
    jobs = []
    for i in range(3):
        s = pdf_factory(tmp_path / f"f{i}.pdf")
        jobs.append(BatchJob(s, tmp_path / "out" / f"f{i}_c.pdf"))
    app = PDFXZApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        app.push_screen(ProcessingScreen(jobs, "balanced"))
        await pilot.pause(0.8)
        await pilot.press("escape")
        assert await _wait_for(pilot, lambda: isinstance(app.screen, ReportScreen), 8)
        batch = app.screen.batch_result
        assert batch.cancelled and batch.cancelled_count == 3
    assert (
        not list((tmp_path / "out").glob("*")) if (tmp_path / "out").exists() else True
    )


async def test_leaving_processing_screen_cancels_work(
    fake_gs, tmp_path, pdf_factory, monkeypatch
):
    monkeypatch.setenv("FAKE_GS_MODE", "slow")
    job = BatchJob(pdf_factory(tmp_path / "a.pdf"), tmp_path / "o.pdf")
    app = PDFXZApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = ProcessingScreen([job], "balanced")
        app.push_screen(screen)
        await pilot.pause(0.5)
        app.pop_screen()
        await pilot.pause()
        assert screen.cancel_event.is_set()


async def test_gs_missing_disables_button(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFXZ_GS_PATH", str(tmp_path / "nope"))
    monkeypatch.setenv("PATH", str(tmp_path))
    app = PDFXZApp()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.pause()
        assert app.screen.query_one("#compress-button", Button).disabled
        assert "Ghostscript" in str(
            app.screen.query_one("#validation-message", Static).render()
        )
