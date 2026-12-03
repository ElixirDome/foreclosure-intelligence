"""
Live Event Broker for Near-Real-Time Updates via Server-Sent Events (SSE).

Thread-safe publication engine supporting background tasks (APScheduler,
ThreadPoolExecutor) and asynchronous streaming HTTP consumers.
Features:
- Thread-safe subscriber registration and connection limiting per worker
- EventSource-compatible message structure (id, event, retry, data)
- Disconnect and cancellation cleanup with strict connection counter tracking
- Reconnection replay using Last-Event-ID headers
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
from typing import Any

from sqlalchemy import text

from app.database import DATABASE_URL, SessionLocal, is_postgres_url

logger = logging.getLogger(__name__)

DEFAULT_MAX_CONNECTIONS = 100
DEFAULT_RETRY_MS = 3000


class LiveEventBroker:
    """Thread-safe publisher and async subscriber manager for SSE."""

    def __init__(self, max_connections: int = DEFAULT_MAX_CONNECTIONS) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._recent_events: list[dict[str, Any]] = []
        self._max_recent: int = 50
        self._last_event_time: float = 0.0
        self._seq_counter: int = 0
        self.max_connections = max_connections

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def can_subscribe(self) -> bool:
        """Check whether worker has connection headroom."""
        with self._lock:
            return len(self._subscribers) < self.max_connections

    def subscribe(self) -> asyncio.Queue:
        """Register a new consumer queue thread-safely."""
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        """Remove a disconnected consumer queue thread-safely."""
        with self._lock:
            self._subscribers.discard(q)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    @property
    def last_event_time(self) -> float:
        return self._last_event_time

    def get_recent_events(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._recent_events[-limit:])

    def get_events_after(self, last_event_id: str) -> list[dict[str, Any]]:
        """Return events that occurred after the given event ID for seamless reconnection."""
        with self._lock:
            missed = []
            found = False
            for evt in self._recent_events:
                if found:
                    missed.append(evt)
                elif evt.get("id") == last_event_id:
                    found = True
            return missed

    def _publish_local_payload(self, payload: dict[str, Any]) -> None:
        now = float(payload.get("timestamp") or time.time())
        with self._lock:
            self._recent_events.append(payload)
            if len(self._recent_events) > self._max_recent:
                self._recent_events = self._recent_events[-self._max_recent:]
            self._last_event_time = now
            subscribers_snapshot = list(self._subscribers)

        if not subscribers_snapshot:
            return

        def _deliver():
            for q in subscribers_snapshot:
                try:
                    q.put_nowait(payload)
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                    try:
                        q.put_nowait(payload)
                    except Exception:
                        pass

        # If an event loop has been registered and is running, deliver via threadsafe callback
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(_deliver)
        else:
            try:
                loop = asyncio.get_running_loop()
                loop.call_soon_threadsafe(_deliver)
            except RuntimeError:
                # No running event loop in caller thread (e.g. sync test or worker thread)
                _deliver()

    def publish_local(
        self,
        event_type: str,
        data: dict[str, Any],
        *,
        event_id: str | None = None,
        timestamp: float | None = None,
    ) -> dict[str, Any]:
        """Deliver an event to local in-process SSE subscribers only."""
        now = timestamp if timestamp is not None else time.time()
        with self._lock:
            self._seq_counter += 1
            resolved_id = event_id or f"evt_{int(now * 1000)}_{self._seq_counter}"
        payload = {
            "id": resolved_id,
            "event": event_type,
            "data": data,
            "timestamp": now,
        }
        self._publish_local_payload(payload)
        return payload

    def _notify_postgres(self, payload: dict[str, Any]) -> None:
        if "pytest" in sys.modules or not is_postgres_url():
            return
        if os.getenv("LIVE_EVENTS_PG_NOTIFY", "true").strip().lower() not in {"1", "true", "yes"}:
            return
        raw = json.dumps(payload, default=str)
        # PostgreSQL NOTIFY enforces an 8000-byte payload limit
        if len(raw.encode("utf-8")) > 7500:
            compact = {
                "id": payload.get("id"),
                "event": payload.get("event"),
                "data": {
                    k: v
                    for k, v in (payload.get("data") or {}).items()
                    if k in {"property_id", "action", "stage", "timestamp", "ingestion_run_id"}
                },
                "timestamp": payload.get("timestamp"),
            }
            raw = json.dumps(compact, default=str)
        db = SessionLocal()
        try:
            db.execute(text("SELECT pg_notify('foreclosure_events', :payload)"), {"payload": raw})
            db.commit()
        except Exception as exc:
            logger.debug("PostgreSQL NOTIFY skipped/failed: %s", exc)
            db.rollback()
        finally:
            db.close()

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        """
        Thread-safe publication. Delivers locally and broadcasts across processes
        via PostgreSQL NOTIFY when connected to PostgreSQL.
        """
        payload = self.publish_local(event_type, data)
        self._notify_postgres(payload)


broker = LiveEventBroker()


class PgEventListener:
    """Background PostgreSQL LISTEN loop bridging worker NOTIFY events to local SSE clients."""

    def __init__(self, target_broker: LiveEventBroker | None = None) -> None:
        self._broker = target_broker or broker
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if "pytest" in sys.modules or not is_postgres_url():
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._listen_loop,
            name="pg-event-listener",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _listen_loop(self) -> None:
        import psycopg
        from app.services.cache import cache

        conn_url = DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)
        backoff = 1.0
        while not self._stop.is_set():
            try:
                with psycopg.connect(conn_url, autocommit=True) as conn:
                    conn.execute("LISTEN foreclosure_events;")
                    logger.info("PostgreSQL event listener connected (channel=foreclosure_events)")
                    backoff = 1.0
                    while not self._stop.is_set():
                        for notify in conn.notifies(timeout=2.0):
                            if self._stop.is_set():
                                break
                            try:
                                payload = json.loads(notify.payload)
                                evt_type = payload.get("event")
                                if evt_type in {"property_created", "property_updated", "property_deleted"}:
                                    cache.invalidate_prefix("property:")
                                if evt_type:
                                    self._broker.publish_local(
                                        evt_type,
                                        payload.get("data") or {},
                                        event_id=payload.get("id"),
                                        timestamp=payload.get("timestamp"),
                                    )
                            except Exception:
                                logger.warning("Malformed PG NOTIFY payload ignored", exc_info=True)
            except Exception as exc:
                if self._stop.is_set():
                    break
                logger.warning("PostgreSQL event listener reconnecting in %.1fs: %s", backoff, exc)
                self._stop.wait(backoff)
                backoff = min(15.0, backoff * 2.0)


pg_listener = PgEventListener()


def format_sse(
    event_type: str,
    data: dict[str, Any],
    event_id: str | None = None,
    retry_ms: int = DEFAULT_RETRY_MS,
) -> str:
    """Format payload according to the W3C Server-Sent Events specification."""
    payload_json = json.dumps(data)
    lines = [f"event: {event_type}"]
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"retry: {retry_ms}")
    lines.append(f"data: {payload_json}")
    return "\n".join(lines) + "\n\n"
