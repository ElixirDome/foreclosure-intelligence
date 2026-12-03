import logging
import subprocess
import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from app.ingestion import scheduler
from app.ingestion.base import SourceAdapter
from app.ingestion.cancellation import check_ingestion_cancelled, ingestion_stop_event
from app.ingestion.pipeline import run_ingestion
from app.models import IngestionRun
from app.services import pdf
from app.services.extraction import extract_properties_from_pages


def test_running_poppler_child_is_terminated_and_reaped_on_cancellation(monkeypatch):
    stop = Event()
    real_popen = subprocess.Popen
    children = []

    def run_slow_child(*args, **kwargs):
        child = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
        children.append(child)
        stop.set()
        return child

    monkeypatch.setattr(pdf.shutil, "which", lambda *args, **kwargs: sys.executable)
    monkeypatch.setattr(pdf.subprocess, "Popen", run_slow_child)
    token = ingestion_stop_event.set(stop)
    try:
        with pytest.raises(CancelledError):
            pdf._render_page(Path("notice.pdf"), 1, 200, None, 10)
    finally:
        ingestion_stop_event.reset(token)

    assert len(children) == 1
    assert children[0].poll() is not None


def test_ocr_rendering_caps_pages_and_preserves_their_positions(monkeypatch):
    monkeypatch.setattr("pdf2image.pdfinfo_from_path", lambda *args, **kwargs: {"Pages": 8})
    monkeypatch.setattr(pdf, "OCR_MAX_PAGES", 2)
    attempted = []

    def timed_out(path, page, dpi, poppler, timeout):
        assert 0 < timeout <= pdf.PDF_PAGE_TIMEOUT
        attempted.append(page)
        raise subprocess.TimeoutExpired("pdftoppm", timeout)

    monkeypatch.setattr(pdf, "_render_page", timed_out)
    assert pdf.extract_pages_with_ocr("notice.pdf", selected_pages={2, 4, 7}) == [""] * 8
    assert attempted == [2, 4]


def test_worker_shutdown_cancels_queued_work_and_marks_running_ingestion(db, monkeypatch):
    pool = ThreadPoolExecutor(max_workers=1)
    stopped = Event()
    started = Event()
    worker_finished = Event()

    class Adapter(SourceAdapter):
        def fetch(self):
            started.set()
            assert stopped.wait(5)
            check_ingestion_cancelled()

        def extract(self, item):
            raise AssertionError("Cancelled ingestion should never reach extraction")

    def run():
        try:
            return run_ingestion(db, Adapter(), user_id=1)
        finally:
            worker_finished.set()

    monkeypatch.setattr(scheduler, "_pool", pool)
    monkeypatch.setattr(scheduler, "_stop_event", stopped)
    running = scheduler._submit(run)
    try:
        assert started.wait(5)
        queued = scheduler._submit(lambda: pytest.fail("Queued work ran during shutdown"))
        scheduler.stop_scheduler()
        assert queued.cancelled()
        assert worker_finished.wait(5)
        result = running.result(timeout=5)
        assert result["cancelled"] is True
        assert db.get(IngestionRun, result["ingestion_run_id"]).status == "cancelled"
    finally:
        stopped.set()
        pool.shutdown(wait=True, cancel_futures=True)


def test_bare_dots_and_malformed_prices_do_not_erase_other_lot_fields(caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.extraction"):
        result, = extract_properties_from_pages([
            "Lot No - Doc No 1/2\nStart Price in INR - .\n"
            "PRE BID EMD: 1,25,000\nMinimum Increment: 12..5\nPost Bid EMD % - 25%"
        ])

    assert result.property.opening_bid is None
    assert result.property.minimum_increment is None
    assert result.property.pre_bid_emd == 125_000
    assert result.property.post_bid_emd_percent == 25
    assert "Ignoring invalid opening bid for lot 1/2: '.'" in caplog.text

def test_mixed_pdf_keeps_native_text_and_recovers_missing_page(monkeypatch):
    original = "Readable bank auction terms. " * 8
    recovered = "Recovered reserve price and auction date. " * 8

    class Page:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    class Reader:
        def __init__(self, path):
            self.pages = [Page(original), Page("")]

    def run_ocr(path, *, selected_pages):
        assert selected_pages == {2}
        return ["", recovered]

    monkeypatch.setattr(pdf, "PdfReader", Reader)
    monkeypatch.setattr(pdf, "extract_pages_with_ocr", run_ocr)
    assert pdf.extract_pages_from_pdf("notice.pdf") == [original, recovered]
