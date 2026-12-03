"""Production-readiness tests covering health checks, external LLM providers,
PDF/OCR guards, upload validation, and worker/scheduler recovery & locking.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io

import pytest

from sqlalchemy.orm import sessionmaker

from app import dependencies
from app.database import get_db
from app.main import app
from app.ingestion import scheduler
from app.models import ConnectedSource, IngestionRun
from app.services import pdf
from app.services.llm import GeminiProvider, LocalLLMProvider, OpenAICompatibleProvider


def test_healthz_and_readyz_endpoints(client):
    live = client.get("/healthz")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"

    ready = client.get("/readyz")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["storage"] == "ok"


def test_readyz_returns_503_when_database_fails(client):
    class BrokenSession:
        def execute(self, *_args, **_kwargs):
            raise RuntimeError("db connection refused")

        def close(self):
            pass

    previous_override = app.dependency_overrides.get(get_db)

    def _broken_db():
        yield BrokenSession()

    app.dependency_overrides[get_db] = _broken_db
    try:
        ready = client.get("/readyz")
        assert ready.status_code == 503
        assert ready.json()["status"] == "not_ready"
        assert ready.json()["checks"]["database"].startswith("error")
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)


def test_llm_provider_selection_supports_external_providers(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test-key")
    assert isinstance(dependencies.get_llm_provider(), GeminiProvider)

    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    provider = dependencies.get_llm_provider()
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.is_available() is True

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_HOST", "https://ollama.example.com")
    ollama_provider = dependencies.get_llm_provider()
    assert isinstance(ollama_provider, LocalLLMProvider)


def test_openai_compatible_provider_parses_structured_json(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"summary":"Valid summary","strengths":["S1"],'
                                '"risks":["R1"],"due_diligence":["D1"],'
                                '"recommendation":"Proceed with EC check"}'
                            )
                        }
                    }
                ]
            }

    monkeypatch.setattr("app.services.llm.requests.post", lambda *a, **kw: FakeResponse())
    provider = OpenAICompatibleProvider(api_key="sk-test", base_url="https://llm.example.com/v1", model="test-model")
    parsed = provider.generate("Analyze Lot 1")
    assert parsed.summary == "Valid summary"
    assert parsed.recommendation == "Proceed with EC check"


def test_get_poppler_path_prefers_env_and_system_path(monkeypatch, tmp_path):
    monkeypatch.delenv("POPPLER_PATH", raising=False)
    monkeypatch.setattr(pdf.shutil, "which", lambda name: "/usr/bin/pdftoppm" if name == "pdftoppm" else None)
    assert pdf.get_poppler_path() is None

    custom_dir = tmp_path / "poppler"
    custom_dir.mkdir()
    monkeypatch.setenv("POPPLER_PATH", str(custom_dir))
    assert pdf.get_poppler_path() == str(custom_dir)


def test_ocr_respects_max_pdf_bytes_limit(monkeypatch, tmp_path):
    oversized = tmp_path / "big.pdf"
    oversized.write_bytes(b"%PDF-1.4\n" + b"0" * 512)
    monkeypatch.setattr(pdf, "OCR_MAX_PDF_BYTES", 100)
    assert pdf.extract_pages_with_ocr(oversized) == []


def test_import_rejects_oversized_and_invalid_pdfs(client, monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_MB", "1")
    too_big = b"%PDF-1.4\n" + (b"x" * (1024 * 1024 + 64))
    res_big = client.post(
        "/properties/import",
        files={"file": ("notice.pdf", io.BytesIO(too_big), "application/pdf")},
    )
    assert res_big.status_code == 413

    res_bad_magic = client.post(
        "/properties/import",
        files={"file": ("notice.pdf", io.BytesIO(b"not a real pdf"), "application/pdf")},
    )
    assert res_bad_magic.status_code == 400


def test_worker_stale_run_recovery_and_overlap_lock(db, monkeypatch):
    stale_run = IngestionRun(
        source_name="PNBSourceAdapter",
        started_at=datetime.now(timezone.utc) - timedelta(hours=3),
        status="running",
        items_found=0,
        items_created=0,
        items_skipped=0,
    )
    fresh_run = IngestionRun(
        source_name="BankNetSourceAdapter",
        started_at=datetime.now(timezone.utc) - timedelta(minutes=2),
        status="running",
        items_found=0,
        items_created=0,
        items_skipped=0,
    )
    stuck_source = ConnectedSource(
        name="Stuck Source",
        base_url="https://example.com/stuck",
        adapter_key="custom_html",
        enabled=True,
        last_status="running",
        last_run_at=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    queued_source = ConnectedSource(
        name="Queued Source",
        base_url="https://example.com/queued",
        adapter_key="custom_html",
        enabled=True,
        last_status="queued",
    )
    db.add_all([stale_run, fresh_run, stuck_source, queued_source])
    db.commit()

    monkeypatch.setattr(scheduler, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(scheduler, "engine", db.get_bind())

    recovered = scheduler.recover_stale_ingestion_runs(stale_minutes=60)
    assert recovered == 1

    db.expire_all()
    assert db.get(IngestionRun, stale_run.id).status == "failed"
    assert db.get(IngestionRun, fresh_run.id).status == "running"
    assert db.get(ConnectedSource, stuck_source.id).last_status == "error"
    assert db.get(ConnectedSource, queued_source.id).last_status == "queued"

    # Non-blocking distributed lock prevents overlapping runs on same lock key
    with scheduler._distributed_job_lock(999111) as first:
        assert first is True
        with scheduler._distributed_job_lock(999111) as second:
            assert second is False

    # Conflicting run_incremental_ingestion calls skip cleanly when lock is held
    called = []
    monkeypatch.setattr(scheduler, "adapters_to_run", lambda _db: called.append(True) or [])
    with scheduler._distributed_job_lock(scheduler._INCREMENTAL_LOCK_KEY) as locked:
        assert locked is True
        assert scheduler.run_incremental_ingestion() == []
    assert called == []


def test_restore_document_chunk_composite_index_migration_verifies_definition_and_preserves_downgrade(monkeypatch):
    import importlib.util
    from pathlib import Path
    import sqlalchemy as sa

    spec = importlib.util.spec_from_file_location(
        "mig_66c1710f4924",
        Path("alembic/versions/66c1710f4924_restore_document_chunk_composite_index.py"),
    )
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    eng = sa.create_engine("sqlite:///:memory:")
    with eng.begin() as conn:
        conn.execute(sa.text("CREATE TABLE document_chunks (id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL, chunk_index INTEGER NOT NULL)"))
        conn.execute(sa.text("CREATE UNIQUE INDEX ix_document_chunks_document_id_chunk_index ON document_chunks (document_id, chunk_index)"))

    created, dropped = [], []
    monkeypatch.setattr(mig.op, "get_bind", lambda: eng.connect())
    monkeypatch.setattr(mig.op, "create_index", lambda *a, **kw: created.append((a, kw)))
    monkeypatch.setattr(mig.op, "drop_index", lambda *a, **kw: dropped.append((a, kw)))

    # 1. Exact existing unique composite index -> no-op (no duplicate create, no drop)
    mig.upgrade()
    assert created == []
    assert dropped == []

    # 2. Downgrade preserves earlier migration's index
    mig.downgrade()
    assert dropped == []

    # 3. Mismatched (non-unique) index -> dropped and recreated as unique composite
    with eng.begin() as conn:
        conn.execute(sa.text("DROP INDEX ix_document_chunks_document_id_chunk_index"))
        conn.execute(sa.text("CREATE INDEX ix_document_chunks_document_id_chunk_index ON document_chunks (document_id)"))

    mig.upgrade()
    assert len(dropped) == 1
    assert len(created) == 1
    assert created[0][0] == ("ix_document_chunks_document_id_chunk_index", "document_chunks", ["document_id", "chunk_index"])
    assert created[0][1]["unique"] is True
    eng.dispose()
