"""Dedicated ingestion & OCR worker process entrypoint.

Runs APScheduler and processes admin-queued connected-source syncs independently
from the FastAPI web server process so heavy OCR/network scraping never starves API traffic.
"""

from __future__ import annotations

import logging
import os
import signal
from threading import Event

from app.config import configure_logging
from app.ingestion.scheduler import (
    process_queued_sources,
    recover_stale_ingestion_runs,
    start_scheduler,
    stop_scheduler,
)

logger = logging.getLogger("foreclosure.worker")
_shutdown_event = Event()


def _handle_signal(signum, _frame) -> None:
    logger.info("Worker received signal %s; initiating graceful shutdown", signum)
    _shutdown_event.set()


def main() -> None:
    configure_logging()
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    poll_seconds = max(1.0, float(os.getenv("WORKER_POLL_INTERVAL_SECONDS", "5")))
    run_initial = os.getenv("RUN_INGESTION_ON_STARTUP", "false").strip().lower() in {"1", "true", "yes"}

    logger.info("Starting Foreclosure Intelligence ingestion worker")
    recover_stale_ingestion_runs()
    start_scheduler(run_initial=run_initial)

    try:
        while not _shutdown_event.is_set():
            try:
                dispatched = process_queued_sources()
                if dispatched:
                    logger.info("Dispatched %d queued connected source(s)", dispatched)
            except Exception:
                logger.exception("Error while polling queued sources")
            _shutdown_event.wait(poll_seconds)
    finally:
        logger.info("Stopping ingestion scheduler and worker pool")
        stop_scheduler()
        logger.info("Worker shutdown complete")


if __name__ == "__main__":
    main()
