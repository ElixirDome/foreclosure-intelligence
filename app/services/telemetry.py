"""
Distributed Tracing, Latency Profiling, and Observability Telemetry Engine.

Tracks execution spans across query routing, retrieval, reconciliation,
and synthesis with sub-millisecond precision. Provides structured audit logging
for enterprise compliance, token usage tracking, and auditability.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Generator

logger = logging.getLogger("foreclosure.telemetry")


@dataclass
class TraceSpan:
    name: str
    start_time: float
    end_time: float | None = None
    duration_ms: float = 0.0
    status: str = "OK"
    metadata: dict[str, Any] = field(default_factory=dict)

    def finish(self, status: str = "OK", **extra_meta):
        self.end_time = time.perf_counter()
        self.duration_ms = round((self.end_time - self.start_time) * 1000, 2)
        self.status = status
        if extra_meta:
            self.metadata.update(extra_meta)


class TraceContext:
    """
    Carries trace state across synchronous and asynchronous operations.
    Thread-safe and lightweight.
    """

    def __init__(
        self,
        trace_id: str | None = None,
        user_id: int | None = None,
        property_id: int | None = None,
        session_id: str | None = None,
    ):
        self.trace_id = trace_id or f"trc_{uuid.uuid4().hex[:12]}"
        self.user_id = user_id
        self.property_id = property_id
        self.session_id = session_id
        self.start_wall_time = datetime.now(timezone.utc)
        self.start_perf = time.perf_counter()
        self.spans: list[TraceSpan] = []
        self.tokens_used: int = 0
        self.model_version: str = "unknown"
        self.metadata: dict[str, Any] = {}

    @contextmanager
    def span(self, name: str, **metadata) -> Generator[TraceSpan, None, None]:
        """Context manager to measure and record execution time of a pipeline stage."""
        span_obj = TraceSpan(
            name=name,
            start_time=time.perf_counter(),
            metadata=metadata,
        )
        self.spans.append(span_obj)
        try:
            yield span_obj
            span_obj.finish(status="OK")
        except Exception as e:
            span_obj.finish(status="ERROR", error=str(e))
            raise

    @property
    def total_latency_ms(self) -> float:
        return round((time.perf_counter() - self.start_perf) * 1000, 2)

    @property
    def timing_breakdown(self) -> dict[str, float]:
        """Returns map of span_name -> duration_ms."""
        return {s.name: s.duration_ms for s in self.spans}

    def record_token_usage(self, prompt_tokens: int, completion_tokens: int = 0):
        self.tokens_used += (prompt_tokens + completion_tokens)

    def estimate_tokens(self, text: str) -> int:
        """Approximates token count based on byte/word heuristics (~4 chars/token)."""
        if not text:
            return 0
        return max(1, len(text) // 4)

    def emit_audit_log(
        self,
        question: str,
        intent: str,
        status: str = "SUCCESS",
        chunks_used: int = 0,
        violations: list[str] | None = None,
    ):
        """
        Emits an enterprise structured JSON audit log event for compliance and analysis.
        """
        # Redact raw query for sensitive PII if needed; store query snippet
        clean_snippet = question[:200] if question else ""
        audit_event = {
            "timestamp": self.start_wall_time.isoformat(),
            "trace_id": self.trace_id,
            "user_id": self.user_id,
            "property_id": self.property_id,
            "intent": intent,
            "query_snippet": clean_snippet,
            "total_latency_ms": self.total_latency_ms,
            "timing_breakdown": self.timing_breakdown,
            "tokens_used": self.tokens_used,
            "model_version": self.model_version,
            "chunks_used": chunks_used,
            "status": status,
            "violations": violations or [],
        }
        logger.info("[AUDIT] %s", json.dumps(audit_event))
        return audit_event

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "user_id": self.user_id,
            "property_id": self.property_id,
            "total_latency_ms": self.total_latency_ms,
            "timing_breakdown": self.timing_breakdown,
            "tokens_used": self.tokens_used,
            "model_version": self.model_version,
            "spans": [
                {
                    "name": s.name,
                    "duration_ms": s.duration_ms,
                    "status": s.status,
                    "metadata": s.metadata,
                }
                for s in self.spans
            ],
        }


def create_trace(
    trace_id: str | None = None,
    user_id: int | None = None,
    property_id: int | None = None,
) -> TraceContext:
    """Instantiates a fresh trace context."""
    return TraceContext(trace_id=trace_id, user_id=user_id, property_id=property_id)


def record_audit_event(
    db: Session,
    user_id: int | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
):
    """
    Persist an enterprise audit record to the database and emit a structured log event.
    """
    from app.models import AuditLog

    entry = AuditLog(
        user_id=user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        details=details or {},
        created_at=datetime.now(timezone.utc),
    )
    db.add(entry)
    db.flush()

    audit_payload = {
        "timestamp": entry.created_at.isoformat(),
        "audit_id": entry.id,
        "user_id": user_id,
        "action": action,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "details": details or {},
    }
    logger.info("[AUDIT] %s", json.dumps(audit_payload))
    return entry

