"""Ingestion scheduling, bounded worker pool, and overlap-safe job locking."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import logging
import os
from threading import Event, Lock
import zlib

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import text

from app.database import SessionLocal, engine
from app.ingestion.cancellation import check_ingestion_cancelled, ingestion_stop_event
from app.ingestion.pipeline import run_ingestion
from app.ingestion.registry import adapter_for_connected, adapters_to_run
from app.models import ConnectedSource, IngestionRun, User
from app.services.live_events import broker

logger = logging.getLogger(__name__)

_INCREMENTAL_LOCK_KEY = 74001001
_CONNECTED_LOCK_BASE = 74002000

scheduler = BackgroundScheduler()
_pool: ThreadPoolExecutor | None = ThreadPoolExecutor(
    max_workers=int(os.getenv("INGESTION_MAX_WORKERS", "3")),
    thread_name_prefix="ingest",
)
_stop_event = Event()
_pool_lock = Lock()
_local_locks_guard = Lock()
_local_locks: dict[int, Lock] = {}


def _get_local_lock(lock_key: int) -> Lock:
    with _local_locks_guard:
        lock = _local_locks.get(lock_key)
        if lock is None:
            lock = Lock()
            _local_locks[lock_key] = lock
        return lock


@contextmanager
def _distributed_job_lock(lock_key: int):
    """
    Acquire a non-blocking cross-process advisory lock on PostgreSQL (or a
    non-blocking threading.Lock on SQLite/local tests) to prevent overlapping runs.
    """
    local_lock = _get_local_lock(lock_key)
    if not local_lock.acquire(blocking=False):
        yield False
        return

    pg_conn = None
    pg_acquired = False
    try:
        if engine.dialect.name == "postgresql":
            pg_conn = engine.connect()
            pg_acquired = bool(
                pg_conn.execute(
                    text("SELECT pg_try_advisory_lock(:key)"),
                    {"key": lock_key},
                ).scalar()
            )
            if not pg_acquired:
                yield False
                return
        yield True
    finally:
        if pg_conn is not None:
            try:
                if pg_acquired:
                    pg_conn.execute(
                        text("SELECT pg_advisory_unlock(:key)"),
                        {"key": lock_key},
                    )
            except Exception:
                logger.warning("Failed to release advisory lock %s", lock_key, exc_info=True)
            finally:
                pg_conn.close()
        local_lock.release()


def _adapter_lock_key(name: str) -> int:
    # Keep positive 31-bit signed integer for PostgreSQL advisory lock compatibility
    return 74100000 + (zlib.crc32(name.encode("utf-8")) & 0x0FFFFFFF)


def _run_with_cancellation(stop_event: Event, function, *args):
    token = ingestion_stop_event.set(stop_event)
    try:
        check_ingestion_cancelled()
        return function(*args)
    finally:
        ingestion_stop_event.reset(token)


def _submit(function, *args) -> Future:
    with _pool_lock:
        if _pool is None:
            raise RuntimeError("Ingestion worker pool is stopped")
        return _pool.submit(_run_with_cancellation, _stop_event, function, *args)


def _run_adapter(name: str):
    with _distributed_job_lock(_adapter_lock_key(name)) as acquired:
        if not acquired:
            logger.info("Skipping adapter %s: previous run still active", name)
            return

        db = SessionLocal()
        try:
            pairs = adapters_to_run(db)
            match = next((adapter for label, adapter in pairs if label == name), None)
            if match is None:
                return

            owner = (
                db.query(User)
                .filter(User.role == "admin")
                .order_by(User.id)
                .first()
            )
            if owner is None:
                owner = db.query(User).order_by(User.id).first()
            if owner is None:
                logger.warning("Skipping source %s: no user exists to own ingested properties", name)
                return

            broker.publish("ingestion_status", {"source": name, "stage": "started"})
            result = run_ingestion(db=db, adapter=match, user_id=owner.id)
            if result.get("cancelled"):
                broker.publish("ingestion_status", {"source": name, "stage": "cancelled"})
                return
            logger.info(
                "INGEST %s: saved=%s skipped=%s",
                name,
                len(result.get("saved") or []),
                len(result.get("skipped") or []),
            )
            broker.publish(
                "ingestion_status",
                {
                    "source": name,
                    "stage": "completed",
                    "saved": len(result.get("saved") or []),
                    "skipped": len(result.get("skipped") or []),
                },
            )
        except Exception:
            logger.exception("Scheduled ingestion failed (source=%s)", name)
            broker.publish("ingestion_status", {"source": name, "stage": "failed"})
        finally:
            db.close()


def _run_connected_source(source_id: int, user_id: int | None = None) -> None:
    """Run one admin-connected source using the shared bounded worker pool."""
    with _distributed_job_lock(_CONNECTED_LOCK_BASE + source_id) as acquired:
        if not acquired:
            logger.info("Skipping connected source %s: run already in progress", source_id)
            return

        db = SessionLocal()
        try:
            source = (
                db.query(ConnectedSource)
                .filter(ConnectedSource.id == source_id)
                .first()
            )
            if source is None or not source.enabled:
                return

            source.last_status = "running"
            db.commit()
            broker.publish("ingestion_status", {"source_id": source_id, "source": source.name, "stage": "started"})

            if user_id is None:
                owner = (
                    db.query(User)
                    .filter(User.role == "admin")
                    .order_by(User.id)
                    .first()
                )
                if owner is None:
                    owner = db.query(User).order_by(User.id).first()
                if owner is None:
                    logger.warning(
                        "Skipping connected source %s: no user exists to own ingested properties",
                        source_id,
                    )
                    source.last_status = "error"
                    db.commit()
                    return
                user_id = owner.id

            result = run_ingestion(
                db=db,
                adapter=adapter_for_connected(source),
                user_id=user_id,
            )
            source.last_run_at = datetime.now(timezone.utc)
            source.last_status = "cancelled" if result.get("cancelled") else ("error" if result.get("error") else "ok")
            db.commit()
            broker.publish(
                "ingestion_status",
                {
                    "source_id": source_id,
                    "source": source.name,
                    "stage": "completed",
                    "status": source.last_status,
                },
            )
        except Exception:
            db.rollback()
            logger.exception("Connected source sync failed (source_id=%s)", source_id)
            source = (
                db.query(ConnectedSource)
                .filter(ConnectedSource.id == source_id)
                .first()
            )
            if source is not None:
                source.last_run_at = datetime.now(timezone.utc)
                source.last_status = "error"
                db.commit()
            broker.publish("ingestion_status", {"source_id": source_id, "stage": "failed"})
        finally:
            db.close()


def enqueue_connected_source(source_id: int, user_id: int) -> Future:
    """Queue a connected source on the local worker pool."""
    return _submit(_run_connected_source, source_id, user_id)


def process_queued_sources() -> int:
    """Claim admin-queued ConnectedSource rows and dispatch them on the worker pool."""
    db = SessionLocal()
    queued_ids: list[int] = []
    try:
        rows = (
            db.query(ConnectedSource)
            .filter(
                ConnectedSource.enabled.is_(True),
                ConnectedSource.last_status == "queued",
            )
            .order_by(ConnectedSource.id.asc())
            .all()
        )
        for row in rows:
            row.last_status = "running"
            queued_ids.append(row.id)
        if queued_ids:
            db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to poll queued sources")
        return 0
    finally:
        db.close()

    dispatched = 0
    for source_id in queued_ids:
        try:
            _submit(_run_connected_source, source_id, None)
            dispatched += 1
        except RuntimeError:
            if _stop_event.is_set():
                return dispatched
            raise
    return dispatched


def recover_stale_ingestion_runs(stale_minutes: int | None = None) -> int:
    """
    Recover orphaned IngestionRun and ConnectedSource rows left in 'running'
    state after a container crash or SIGKILL.
    """
    minutes = stale_minutes if stale_minutes is not None else int(os.getenv("INGESTION_STALE_MINUTES", "60"))
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, minutes))
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        stale_runs = (
            db.query(IngestionRun)
            .filter(
                IngestionRun.status == "running",
                IngestionRun.started_at < cutoff,
            )
            .all()
        )
        for run in stale_runs:
            run.status = "failed"
            run.finished_at = now
            run.error_message = "Recovered orphaned running ingestion job after timeout/restart"

        stuck_sources = (
            db.query(ConnectedSource)
            .filter(ConnectedSource.last_status == "running")
            .all()
        )
        for source in stuck_sources:
            if not source.last_run_at or source.last_run_at.replace(tzinfo=timezone.utc) < cutoff:
                source.last_status = "error"

        db.commit()
        if stale_runs:
            logger.warning("Recovered %d stale ingestion runs older than %d minutes", len(stale_runs), minutes)
        return len(stale_runs)
    except Exception:
        db.rollback()
        logger.exception("Failed recovering stale ingestion runs")
        return 0
    finally:
        db.close()


def run_incremental_ingestion(*, wait: bool = False):
    """Queue built-in and connected sources on the shared bounded worker pool."""
    with _distributed_job_lock(_INCREMENTAL_LOCK_KEY) as acquired:
        if not acquired:
            logger.info("Skipping incremental ingestion: an ingestion cycle is already running")
            return []

        db = SessionLocal()
        try:
            source_jobs = adapters_to_run(db)
        finally:
            db.close()

        futures: list[Future] = []
        for label, _adapter in source_jobs:
            if _stop_event.is_set():
                break
            if label.startswith("connected:"):
                try:
                    source_id = int(label.split(":", 2)[1])
                except (IndexError, ValueError):
                    logger.error("Skipping malformed connected-source label: %s", label)
                    continue
                function, argument = _run_connected_source, (source_id, None)
            else:
                function, argument = _run_adapter, (label,)
            try:
                futures.append(_submit(function, *argument))
            except RuntimeError:
                if _stop_event.is_set():
                    return futures
                raise

        if wait and futures:
            wait_futures(futures)
        return futures


def _scheduled_incremental_tick():
    run_incremental_ingestion(wait=True)


def start_scheduler(*, run_initial: bool = False):
    global _pool, _stop_event

    if scheduler.running:
        return
    with _pool_lock:
        if _pool is None:
            _stop_event = Event()
            _pool = ThreadPoolExecutor(
                max_workers=int(os.getenv("INGESTION_MAX_WORKERS", "3")),
                thread_name_prefix="ingest",
            )
    interval_minutes = max(1, int(os.getenv("INGESTION_INTERVAL_MINUTES", "20")))
    next_run = datetime.now(timezone.utc) if run_initial else None
    scheduler.add_job(
        _scheduled_incremental_tick,
        "interval",
        minutes=interval_minutes,
        id="incremental_ingestion",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        next_run_time=next_run,
    )
    scheduler.start()
    logger.info("Scheduler started: incremental multi-source ingestion every %d minutes", interval_minutes)


def stop_scheduler():
    global _pool

    with _pool_lock:
        pool, _pool = _pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        _stop_event.set()
    if scheduler.running:
        scheduler.shutdown(wait=False)
