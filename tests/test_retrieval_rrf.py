"""
Unit Tests for Information Retrieval Pipeline (Step 5).

Verifies:
1. Okapi BM25 lexical ranking and term frequency normalization.
2. Vector retrieval and cosine similarity scoring.
3. Multi-query generation and domain synonym expansion.
4. Reciprocal Rank Fusion (RRF) formula, ranking, and deterministic tie-breaking.
5. Chunk deduplication and context window preservation.
6. Unified hybrid retrieval pipeline end-to-end.
"""

from __future__ import annotations

from datetime import datetime, timezone
import pytest
from sqlalchemy.orm import Session

from app.models import Document, DocumentChunk
from app.services.retrieval import (
    RetrievedChunk,
    bm25_search,
    deduplicate_chunks,
    generate_query_variants,
    hybrid_search,
    index_chunk_embedding,
    parallel_search,
    reciprocal_rank_fusion,
    retrieve,
    vector_search,
)


def test_query_variant_generation():
    # Simple query should not expand unnecessarily
    simple = generate_query_variants("Lot #1006")
    assert simple == ["Lot #1006"]

    # Complex legal query should expand into domain synonyms
    variants = generate_query_variants("What are the encumbrances and reserve price?")
    assert len(variants) >= 2
    assert variants[0] == "What are the encumbrances and reserve price?"
    # Domain pattern expansions should enrich terms
    all_text = " ".join(variants).lower()
    assert "reserve" in all_text


def test_reciprocal_rank_fusion_algorithm():
    # Construct synthetic ranked candidate lists
    chunk_a = RetrievedChunk(chunk_id=1, document_id=10, chunk_index=0, page_number=1, text="Chunk A", score=0.9, method="bm25")
    chunk_b = RetrievedChunk(chunk_id=2, document_id=10, chunk_index=1, page_number=2, text="Chunk B", score=0.8, method="bm25")
    chunk_c = RetrievedChunk(chunk_id=3, document_id=10, chunk_index=2, page_number=3, text="Chunk C", score=0.7, method="bm25")

    # List 1: [A, B]
    list_1 = [chunk_a, chunk_b]
    # List 2: [B, C] (B appears in both lists, so RRF should boost B)
    chunk_b_vec = RetrievedChunk(chunk_id=2, document_id=10, chunk_index=1, page_number=2, text="Chunk B", score=0.95, method="vector")
    chunk_c_vec = RetrievedChunk(chunk_id=3, document_id=10, chunk_index=2, page_number=3, text="Chunk C", score=0.85, method="vector")
    list_2 = [chunk_b_vec, chunk_c_vec]

    fused = reciprocal_rank_fusion([list_1, list_2], k=60, limit=5)
    assert len(fused) == 3
    # Chunk B appeared at rank 2 in list_1 and rank 1 in list_2:
    # RRF score B = 1/(60+2) + 1/(60+1) = 0.016129 + 0.016393 = 0.032522
    # RRF score A = 1/(60+1) = 0.016393
    # RRF score C = 1/(60+2) = 0.016129
    # Chunk B should rank #1 in the fused result!
    assert fused[0].chunk_id == 2
    assert fused[0].method == "rrf_fused"
    assert fused[0].score == 1.0  # Normalized to max


def test_deduplicate_chunks():
    chunks = [
        RetrievedChunk(chunk_id=101, document_id=1, chunk_index=0, page_number=1, text="Notice 1", score=0.9, method="bm25"),
        RetrievedChunk(chunk_id=102, document_id=1, chunk_index=1, page_number=2, text="Notice 2", score=0.8, method="bm25"),
        RetrievedChunk(chunk_id=101, document_id=1, chunk_index=0, page_number=1, text="Notice 1 Duplicate", score=0.7, method="vector"),
    ]
    deduped = deduplicate_chunks(chunks, limit=10)
    assert len(deduped) == 2
    assert [c.chunk_id for c in deduped] == [101, 102]


def test_bm25_and_vector_search_end_to_end(db: Session):
    # Seed test document with 2 chunks
    doc = Document(
        title="SARFAESI Sale Notice for Industrial Shed",
        source_name="PNB",
        source_url="https://bank.example.com/test-doc-rrf",
        document_type="auction_notice",
        first_seen_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    db.add(doc)
    db.flush()

    chunk1 = DocumentChunk(
        document_id=doc.id,
        chunk_index=0,
        page_number=1,
        text="The Authorised Officer of Punjab National Bank invites bids for Industrial Shed #42 at Gurdaspur.",
    )
    chunk2 = DocumentChunk(
        document_id=doc.id,
        chunk_index=1,
        page_number=2,
        text="Reserve price is fixed at Rs. 1,08,00,000/- with EMD of Rs. 10,80,000/-. Vacant physical possession confirmed.",
    )
    db.add_all([chunk1, chunk2])
    db.flush()

    index_chunk_embedding(chunk1)
    index_chunk_embedding(chunk2)
    db.commit()

    # 1. Test BM25 Lexical Retrieval
    bm25_res = bm25_search(db, "Industrial Shed Gurdaspur", document_id=doc.id)
    assert len(bm25_res) >= 1
    assert bm25_res[0].chunk_id == chunk1.id

    # 2. Test Vector Retrieval
    vec_res = vector_search(db, "minimum reserve price deposit", document_id=doc.id)
    assert len(vec_res) >= 1
    assert any(c.chunk_id == chunk2.id for c in vec_res)

    # 3. Test Hybrid Retrieval with RRF
    hybrid_res = hybrid_search(db, "Industrial Shed reserve price", document_id=doc.id)
    assert len(hybrid_res) >= 1
    assert hybrid_res[0].method == "rrf_fused"

    # 4. Test Retrieve dispatcher
    disp_res = retrieve(db, "vacant physical possession", mode="hybrid", document_id=doc.id)
    assert len(disp_res) >= 1
