from contextlib import asynccontextmanager
import logging
import os
import sys
import time
import uuid

from fastapi import Depends, FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import (
    configure_logging,
    get_app_env,
    get_cors_origins,
    get_document_storage_dir,
    is_production,
    request_id_ctx,
)
from app.database import Base, engine, get_db
from app.routes.auth import router as auth_router
from app.routes.properties import router as properties_router
from app.routes.documents import router as documents_router
from app.routes.intelligence import router as intelligence_router
from app.routes.sources import router as sources_router
from app.ingestion.scheduler import start_scheduler, stop_scheduler
from app.services.live_events import pg_listener

configure_logging()
logger = logging.getLogger("foreclosure.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    running_under_pytest = "pytest" in sys.modules
    run_inprocess_scheduler = (
        os.getenv("RUN_INPROCESS_SCHEDULER", "false").strip().lower() in {"1", "true", "yes"}
    )

    if not running_under_pytest:
        pg_listener.start()
        if run_inprocess_scheduler:
            start_scheduler()

    try:
        yield
    finally:
        if not running_under_pytest:
            if run_inprocess_scheduler:
                stop_scheduler()
            pg_listener.stop()


# Alembic is the authoritative schema migration mechanism.
# Local throwaway test scripts can opt into AUTO_CREATE_TABLES=true explicitly.
if os.getenv("AUTO_CREATE_TABLES", "").strip().lower() in {"1", "true", "yes"}:
    Base.metadata.create_all(engine)

app = FastAPI(
    title="Foreclosure Intelligence API",
    lifespan=lifespan,
    docs_url=None if is_production() else "/docs",
    redoc_url=None if is_production() else "/redoc",
    openapi_url=None if is_production() else "/openapi.json",
)

cors_origins = get_cors_origins()
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"
    token = request_id_ctx.set(request_id)
    start = time.perf_counter()
    try:
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["x-request-id"] = request_id
        if request.url.path != "/healthz":
            logger.info(
                "%s %s -> %s (%.2fms)",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
            )
        return response
    finally:
        request_id_ctx.reset(token)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    req_id = request_id_ctx.get() or f"req_{uuid.uuid4().hex[:12]}"
    logger.exception(
        "Unhandled exception during %s %s (request_id=%s)",
        request.method,
        request.url.path,
        req_id,
    )
    detail = (
        "Internal server error"
        if is_production()
        else f"Internal server error: {type(exc).__name__}: {exc}"
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": detail, "request_id": req_id},
        headers={"x-request-id": req_id},
    )


app.include_router(properties_router)
app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(intelligence_router)
app.include_router(sources_router)


@app.get("/healthz")
def liveness():
    return {
        "status": "ok",
        "service": "foreclosure-intelligence-api",
        "env": get_app_env(),
    }


@app.get("/readyz")
def readiness(db: Session = Depends(get_db)):
    checks: dict[str, str] = {}
    ready = True

    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        ready = False
        checks["database"] = "error" if is_production() else f"error: {exc}"

    try:
        storage_dir = get_document_storage_dir()
        probe = storage_dir / ".readyz_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        checks["storage"] = "ok"
    except Exception as exc:
        ready = False
        checks["storage"] = "error" if is_production() else f"error: {exc}"

    status_code = status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if ready else "not_ready",
            "checks": checks,
        },
    )


@app.get("/")
def root():
    return {
        "message": "Foreclosure Intelligence API",
        "architecture": "document-centric RAG",
        "endpoints": {
            "health": "/healthz",
            "ready": "/readyz",
            "documents": "/documents",
            "retrieve": "/documents/retrieve",
            "rag": "/documents/rag",
            "extract": "/documents/{id}/extract",
            "deal": "/properties/{id}/deal",
            "evidence": "/properties/{id}/evidence",
        },
    }
