from app.models import Property
from app.schemas import AuctionResultRow
from fastapi.responses import FileResponse, RedirectResponse
from pathlib import Path
"""
Document, retrieval, extraction, and RAG API routes.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_llm_provider, get_optional_user
from app.services.llm import GeminiProvider, LLMProvider, LocalLLMProvider, OpenAICompatibleProvider
from app.models import Document, DocumentChunk, User
from app.schemas import (
    DocumentResponse,
    DocumentChunkResponse,
    RAGRequest,
    RAGResponse,
    CitationResponse,
    RetrieveRequest,
    RetrievedChunkResponse,
    StructuredExtractionResponse,
    StructuredFieldEvidence,
    StructuredAnalysisResponse,
    InvestmentAnalysisRequest,
)
from app.services.rag import answer_question, analyze_investment
from app.services.analyst import process_analyst_turn
from app.services.retrieval import index_document_embeddings, retrieve
from app.services.structured_extraction import extract_from_document

router = APIRouter(prefix="/documents", tags=["documents"])


@router.get("/", response_model=list[DocumentResponse])
def list_documents(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return (
        db.query(Document)
        .order_by(Document.id.desc())
        .limit(limit)
        .all()
    )


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(document_id: int, db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == document_id).first()
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc



@router.get("/{document_id}/file")
def download_document_file(document_id: int, rotate: int = 0, db: Session = Depends(get_db)):
    """Serve stored PDF when available; otherwise fetch/stream with optional page rotation."""
    doc = db.query(Document).filter(Document.id == document_id).first()
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")

    # Auto-detect upside-down documents (e.g. Tradex ROR in Lot 1006) if rotate is not explicitly set
    if rotate == 0:
        comb = f"{doc.title or ''} {doc.filename or ''}".lower()
        if "ror" in comb and "tradex" in comb:
            rotate = 180

    # If rotation is needed, rotate pages with pypdf and stream directly as application/pdf
    if rotate in (90, 180, 270):
        try:
            import io
            import pypdf
            import requests

            pdf_bytes = None
            if doc.storage_path and Path(doc.storage_path).is_file():
                pdf_bytes = Path(doc.storage_path).read_bytes()
            elif doc.source_url:
                r = requests.get(doc.source_url, timeout=15)
                if r.status_code == 200:
                    pdf_bytes = r.content

            if pdf_bytes:
                reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
                writer = pypdf.PdfWriter()
                for page in reader.pages:
                    page.rotate(rotate)
                    writer.add_page(page)
                out_io = io.BytesIO()
                writer.write(out_io)
                rotated_bytes = out_io.getvalue()
                return Response(
                    content=rotated_bytes,
                    media_type="application/pdf",
                    headers={
                        "Content-Disposition": f"inline; filename=\"{doc.filename or 'document.pdf'}\"",
                    },
                )
        except Exception as exc:
            pass

    if doc.storage_path:
        path = Path(doc.storage_path)
        if path.is_file():
            return FileResponse(
                path,
                media_type=doc.mime_type or "application/pdf",
                filename=doc.filename or path.name,
            )
    if doc.source_url:
        return RedirectResponse(url=doc.source_url, status_code=302)
    raise HTTPException(status_code=404, detail="No file or source URL")


@router.get("/{document_id}/photo-preview")
def get_photo_preview(document_id: int, db: Session = Depends(get_db)):
    """Return a thumbnail from a source attachment classified as property photographs."""
    from io import BytesIO
    from urllib.parse import urlsplit

    import requests
    from PIL import Image
    from pypdf import PdfReader

    doc = db.get(Document, document_id)
    if doc is None or doc.document_type != "photographs":
        raise HTTPException(status_code=404, detail="Property photographs unavailable")

    max_bytes = 20 * 1024 * 1024
    local_file = Path(doc.storage_path) if doc.storage_path else None
    try:
        if local_file and local_file.is_file() and local_file.stat().st_size <= max_bytes:
            data = local_file.read_bytes()
        else:
            url = urlsplit(doc.source_url or "")
            if url.netloc.lower() != "cdn.baanknet.com" or url.scheme != "https":
                raise HTTPException(status_code=404, detail="Photo preview unavailable")
            stream = BytesIO()
            with requests.get(doc.source_url, timeout=(3, 6), stream=True, allow_redirects=False) as remote:
                if remote.status_code != 200:
                    raise HTTPException(status_code=404, detail="Photo preview unavailable")
                for part in remote.iter_content(chunk_size=64 * 1024):
                    if stream.tell() + len(part) > max_bytes:
                        raise HTTPException(status_code=404, detail="Photo attachment too large for a preview")
                    stream.write(part)
            data = stream.getvalue()

        if data.startswith(b"%PDF"):
            reader = PdfReader(BytesIO(data))
            image = max(
                (item.image for page in reader.pages[:3] for item in page.images if item.image is not None),
                key=lambda item: item.width * item.height,
                default=None,
            )
            if image is None:
                raise HTTPException(status_code=404, detail="No previewable image in photo attachment")
        else:
            image = Image.open(BytesIO(data))

        image.thumbnail((800, 600))
        output = BytesIO()
        image.convert("RGB").save(output, format="JPEG", quality=85)
        return Response(output.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=404, detail="Photo preview unavailable")


@router.get(
    "/{document_id}/chunks",
    response_model=list[DocumentChunkResponse],
)
def list_chunks(document_id: int, db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == document_id).first()
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return (
        db.query(DocumentChunk)
        .filter(DocumentChunk.document_id == document_id)
        .order_by(DocumentChunk.chunk_index)
        .all()
    )


@router.post("/{document_id}/index-embeddings")
def index_embeddings(document_id: int, db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == document_id).first()
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    count = index_document_embeddings(db, document_id)
    db.commit()
    return {"document_id": document_id, "chunks_indexed": count}


@router.post("/{document_id}/extract", response_model=list[StructuredExtractionResponse])
def extract_document(document_id: int, db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == document_id).first()
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")

    results = extract_from_document(db, document_id)
    payload = []
    for r in results:
        payload.append(
            StructuredExtractionResponse(
                property=r.property,
                evidence=[
                    StructuredFieldEvidence(
                        field=e.field,
                        value=e.value,
                        page_number=e.page_number,
                        source_text=e.source_text,
                        document_id=e.document_id,
                        document_chunk_id=e.document_chunk_id,
                        extraction_method=e.extraction_method,
                        confidence=e.confidence,
                    )
                    for e in r.evidence
                ],
                validation_errors=r.validation_errors,
                valid=r.valid,
                method=r.method,
            )
        )
    return payload


@router.post("/retrieve", response_model=list[RetrievedChunkResponse])
def retrieve_chunks(body: RetrieveRequest, db: Session = Depends(get_db)):
    results = retrieve(
        db,
        body.query,
        mode=body.mode,
        document_id=body.document_id,
        limit=body.limit,
    )
    return [
        RetrievedChunkResponse(
            chunk_id=r.chunk_id,
            document_id=r.document_id,
            chunk_index=r.chunk_index,
            page_number=r.page_number,
            text=r.text,
            score=r.score,
            method=r.method,
            document_title=r.document_title,
            source_name=r.source_name,
            filename=r.filename,
        )
        for r in results
    ]


def _rag_to_response(result) -> RAGResponse:
    structured = None
    if result.structured is not None:
        structured = StructuredAnalysisResponse(
            summary=result.structured.summary,
            strengths=result.structured.strengths,
            risks=result.structured.risks,
            due_diligence=result.structured.due_diligence,
            recommendation=result.structured.recommendation,
            deal_score=result.structured.deal_score,
            deal_rating=result.structured.deal_rating,
        )
    return RAGResponse(
        question=result.question,
        answer=result.answer,
        citations=[
            CitationResponse(
                kind=c.kind,
                source_id=c.source_id,
                title=c.title,
                excerpt=c.excerpt,
                score=c.score,
                document_id=c.document_id,
                chunk_id=c.chunk_id,
                page_number=c.page_number,
                property_id=c.property_id,
                filename=c.filename,
                source_name=c.source_name,
            )
            for c in result.citations
        ],
        structured=structured,
        context_kinds=result.context_kinds,
        property_ids=result.property_ids,
        document_ids=result.document_ids,
        chunks_used=result.chunks_used,
        method=result.method,
        mode=result.mode,
    )


@router.post("/rag", response_model=RAGResponse)
def rag_answer(
    body: RAGRequest,
    response: Response,
    db: Session = Depends(get_db),
    provider: LLMProvider = Depends(get_llm_provider),
    current_user: User | None = Depends(get_optional_user),
):
    """
    Unified Research Analyst & Multi-source RAG.
    Handles valuation explanation, status inquiries, discovery, onboarding, and multi-source RAG.
    """
    provider_name = getattr(provider, "model", type(provider).__name__)
    backend = "gemini" if isinstance(provider, GeminiProvider) else ("openai_compatible" if isinstance(provider, OpenAICompatibleProvider) else "ollama")
    response.headers["x-llm-provider"] = str(provider_name)
    response.headers["x-llm-backend"] = backend

    user_id = current_user.id if current_user else None

    analyst_res = process_analyst_turn(
        db=db,
        question=body.question,
        property_id=body.property_id,
        user_id=user_id,
        provider=provider,
        conversation_history=body.conversation_history,
        mode=body.mode,
        document_id=body.document_id,
        limit=body.limit,
        multi_source=body.multi_source,
    )

    if analyst_res.trace_id:
        response.headers["x-trace-id"] = analyst_res.trace_id
    response.headers["x-latency-ms"] = f"{analyst_res.total_latency_ms:.2f}"
    structured = None
    if analyst_res.structured is not None:
        structured = StructuredAnalysisResponse(
            summary=analyst_res.structured.summary,
            strengths=analyst_res.structured.strengths,
            risks=analyst_res.structured.risks,
            due_diligence=analyst_res.structured.due_diligence,
            recommendation=analyst_res.structured.recommendation,
            deal_score=analyst_res.structured.deal_score,
            deal_rating=analyst_res.structured.deal_rating,
        )

    citations: list[CitationResponse] = []
    seen_c_keys: set[tuple] = set()
    for c in analyst_res.citations:
        c_key = (c.kind, c.document_id, c.page_number, c.source_id)
        if c_key not in seen_c_keys:
            seen_c_keys.add(c_key)
            citations.append(
                CitationResponse(
                    kind=c.kind,
                    source_id=c.source_id,
                    title=c.title,
                    excerpt=c.excerpt,
                    score=c.score,
                    document_id=c.document_id,
                    chunk_id=c.chunk_id,
                    page_number=c.page_number,
                    property_id=c.property_id,
                    filename=c.filename,
                    source_name=c.source_name,
                )
            )

    seen_action_urls: set[tuple[str, str | None]] = set()
    for act in analyst_res.action_links:
        action_key = act["url"], act.get("reference_value")
        if action_key not in seen_action_urls:
            seen_action_urls.add(action_key)
            citations.append(
                CitationResponse(
                    kind="action",
                    source_id=act["url"],
                    title=act["title"],
                    excerpt=act["url"],
                    score=1.0,
                    property_id=analyst_res.property_id,
                    reference_label=act.get("reference_label"),
                    reference_value=act.get("reference_value"),
                )
            )

    prop_ids = []
    if analyst_res.property_id:
        prop_ids.append(analyst_res.property_id)
    for c in analyst_res.citations:
        if c.property_id and c.property_id not in prop_ids:
            prop_ids.append(c.property_id)

    property_rows = []
    if analyst_res.listed_property_ids:
        records = {
            prop.id: prop for prop in db.query(Property).filter(Property.id.in_(analyst_res.listed_property_ids))
        }
        for property_id in analyst_res.listed_property_ids:
            prop = records.get(property_id)
            if prop:
                property_rows.append(AuctionResultRow(
                    property_id=prop.id, address=prop.address, auction_date=prop.auction_date,
                    reserve_price=prop.reserve_price, area_sqft=prop.area_sqft,
                    area_label=(prop.extra_data or {}).get("source_area_label"),
                ))

    return RAGResponse(
        question=analyst_res.question,
        answer=analyst_res.answer,
        citations=citations,
        structured=structured,
        context_kinds=["analyst", analyst_res.intent],
        property_ids=prop_ids,
        property_rows=property_rows,
        document_ids=[c.document_id for c in analyst_res.citations if c.document_id],
        chunks_used=analyst_res.chunks_used,
        method=analyst_res.intent,
        mode=body.mode,
        llm_provider=str(provider_name),
        trace_id=analyst_res.trace_id,
        latency_ms=analyst_res.total_latency_ms,
        timing_breakdown=analyst_res.timing_breakdown,
        tokens_used=analyst_res.tokens_used,
        model_version=analyst_res.model_version or str(provider_name),
    )


@router.post("/rag/investment", response_model=RAGResponse)
def rag_investment(body: InvestmentAnalysisRequest, db: Session = Depends(get_db)):
    """
    'Is this property a good investment?'

    Anchors retrieval on a property and synthesizes multi-source context.
    """
    result = analyze_investment(
        db,
        property_id=body.property_id,
        question=body.question,
        mode=body.mode,
        provider=None,
    )
    return _rag_to_response(result)
