from concurrent.futures import CancelledError
from contextvars import ContextVar
from threading import Event


ingestion_stop_event: ContextVar[Event | None] = ContextVar("ingestion_stop_event", default=None)


def check_ingestion_cancelled() -> None:
    stop_event = ingestion_stop_event.get()
    if stop_event is not None and stop_event.is_set():
        raise CancelledError("Ingestion worker stopped")
