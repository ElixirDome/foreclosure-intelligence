from datetime import datetime, timezone
from app.models import Document, DocumentChunk, Evidence, Property, PropertyDocument, User
from app.services.documents import get_or_create_document
from app.ingestion.document_ingest import ingest_document
from app.services.notice_extraction import apply_notice_extraction_to_db


def test_identical_document_content_is_deduplicated_across_sources(client, db):
    first, first_created = get_or_create_document(
        db,
        source_name="Bank A",
        source_url="https://bank-a.example/notice.pdf",
        document_type="auction_notice",
        content=b"identical auction notice",
        mime_type="application/pdf",
    )
    second, second_created = get_or_create_document(
        db,
        source_name="Bank B",
        source_url="https://bank-b.example/notice.pdf",
        document_type="auction_notice",
        content=b"identical auction notice",
        mime_type="application/pdf",
    )
    db.commit()

    assert first_created is True
    assert second_created is False
    assert first.id == second.id
    assert db.query(Document).count() == 1


def test_changed_notice_at_same_url_updates_existing_document(client, db):
    first, first_created = get_or_create_document(
        db,
        source_name="Bank A",
        source_url="https://bank-a.example/notice.pdf",
        document_type="auction_notice",
        content=b"reserve price: 40 lakh",
        mime_type="application/pdf",
        extracted_text="reserve price: 40 lakh",
    )
    db.commit()
    first_id = first.id
    first_hash = first.content_hash

    second, second_created = get_or_create_document(
        db,
        source_name="Bank A",
        source_url="https://bank-a.example/notice.pdf",
        document_type="auction_notice",
        content=b"revised reserve price: 35 lakh",
        mime_type="application/pdf",
        extracted_text="revised reserve price: 35 lakh",
    )
    db.commit()

    assert first_created is True
    assert second_created is False
    assert second.id == first_id
    assert db.query(Document).count() == 1
    assert second.content_hash != first_hash
    assert second._ingested_content_changed is True
    assert second.extracted_text == "revised reserve price: 35 lakh"


def test_revised_notice_at_unchanged_url_rebuilds_chunks_embeddings_and_evidence(client, db):
    user = db.query(User).first()
    user_id = user.id if user else 1

    prop = Property(
        user_id=user_id,
        address="Commercial Office 101, Test Plaza, Connaught Place, New Delhi",
        city="New Delhi",
        state="Delhi",
        reserve_price=4000000.0,
        price=4000000.0,
        property_key="bank_a:commercial_office_101",
    )
    db.add(prop)
    db.flush()

    url = "https://bank-a.example/notices/office-101.pdf"
    first_result = ingest_document(
        db,
        {
            "source_name": "Bank A",
            "source_url": url,
            "document_type": "auction_notice",
            "content": b"Commercial Office 101 reserve price: 40 lakh",
            "mime_type": "application/pdf",
        },
    )
    doc = first_result["document"]
    assert first_result["created"] is True
    assert first_result["chunk_count"] >= 1

    # Link document to property
    db.add(PropertyDocument(property_id=prop.id, document_id=doc.id, relationship_type="auction_notice"))
    db.flush()

    # Generate initial evidence
    ext_init = apply_notice_extraction_to_db(db, doc, property_ids=[prop.id])
    assert ext_init["evidence_rows"] >= 1

    # Verify initial chunk embeddings & evidence
    initial_chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).all()
    initial_chunk_ids = {c.id for c in initial_chunks}
    assert len(initial_chunks) >= 1
    assert any(c.metadata_json and "embedding" in c.metadata_json for c in initial_chunks)

    initial_evidence = db.query(Evidence).filter(
        Evidence.property_id == prop.id,
        Evidence.document_id == doc.id,
    ).all()
    assert len(initial_evidence) >= 1
    assert any(e.field == "reserve_price" and "4000000" in e.value for e in initial_evidence)

    # Now Bank A publishes a REVISED notice at the exact same URL
    revised_result = ingest_document(
        db,
        {
            "source_name": "Bank A",
            "source_url": url,
            "document_type": "auction_notice",
            "content": b"Commercial Office 101 revised reserve price: 35 lakh",
            "mime_type": "application/pdf",
        },
    )
    revised_doc = revised_result["document"]
    db.flush()

    assert revised_result["created"] is False
    assert revised_result["content_changed"] is True
    assert revised_doc.id == doc.id
    assert db.query(Document).filter(Document.source_url == url).count() == 1
    assert "revised reserve price: 35 lakh" in revised_doc.extracted_text

    # Verify chunks were rebuilt with new text and fresh embeddings
    new_chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).all()
    assert len(new_chunks) >= 1
    new_chunk_texts = [c.text for c in new_chunks]
    assert any("35 lakh" in t for t in new_chunk_texts)
    assert not any("40 lakh" in t for t in new_chunk_texts)
    assert all(c.metadata_json and "embedding" in c.metadata_json for c in new_chunks)

    # Verify evidence was regenerated atomically
    new_evidence = db.query(Evidence).filter(
        Evidence.property_id == prop.id,
        Evidence.document_id == doc.id,
    ).all()
    assert len(new_evidence) >= 1
    # Old 40 lakh evidence must be gone
    assert not any("4000000" in e.value for e in new_evidence)
    # New 35 lakh evidence must be present
    assert any(e.field == "reserve_price" and "3500000" in e.value for e in new_evidence)
    # Evidence must point to one of the current chunk IDs
    current_chunk_ids = {c.id for c in new_chunks}
    assert any(e.document_chunk_id in current_chunk_ids for e in new_evidence)

    # Verify property reserve_price was updated
    assert prop.reserve_price == 3500000.0


def test_revised_sarfaesi_tabular_notice_rebuilds_all_deadlines_and_evidence(client, db):
    user = db.query(User).first()
    user_id = user.id if user else 1

    prop = Property(
        user_id=user_id,
        address="Commercial office space no. DSM 537, 5th Floor, DLF Tower, 15 Shivaji Marg, Najafgarh Road, Moti Nagar, New Delhi - 110015",
        city="New Delhi",
        state="Delhi",
        reserve_price=26600000.0,
        price=26600000.0,
        property_key="pnb:dsm_537",
    )
    db.add(prop)
    db.flush()

    initial_notice_text = """
    PUNJAB NATIONAL BANK SAM Branch
    E-AUCTION SALE NOTICE UNDER SARFAESI ACT 2002
    SCHEDULE OF THE SECURED ASSETS
    Commercial office space no. DSM 537, 5th Floor, DLF Tower, 15 Shivaji Marg, Moti Nagar, New Delhi
    Super Area 115.040 Sq Mtrs
    Plinth Area 116.382 Sq Mtrs
    A) Rs. 2.66 Crore B) Rs. 0.266 Crore C) 03.12.2026 and 03:50 PM D) Rs. 0.01 Crore E) 30.11.2026
    Date and Time of E-Auction: 04.12.2026 11:00 AM to 04:00 PM
    TERMS AND CONDITIONS OF E-AUCTION
    Contact: sam_delhi@pnb.co.in
    """

    url = "https://pnb.example/notices/dlf_tower_sale.pdf"
    res1 = ingest_document(
        db,
        {
            "source_name": "Punjab National Bank",
            "source_url": url,
            "document_type": "auction_notice",
            "content": initial_notice_text.encode("utf-8"),
            "mime_type": "application/pdf",
        },
    )
    doc = res1["document"]
    db.add(PropertyDocument(property_id=prop.id, document_id=doc.id, relationship_type="auction_notice"))
    db.flush()
    apply_notice_extraction_to_db(db, doc, property_ids=[prop.id])

    assert prop.reserve_price == 26600000.0
    assert prop.emd == 2660000.0

    # Bank publishes REVISED notice at same URL with lower reserve price and later auction date
    revised_notice_text = """
    PUNJAB NATIONAL BANK SAM Branch
    REVISED E-AUCTION SALE NOTICE UNDER SARFAESI ACT 2002
    SCHEDULE OF THE SECURED ASSETS
    Commercial office space no. DSM 537, 5th Floor, DLF Tower, 15 Shivaji Marg, Moti Nagar, New Delhi
    Super Area 115.040 Sq Mtrs
    Plinth Area 116.382 Sq Mtrs
    A) Rs. 2.40 Crore B) Rs. 0.240 Crore C) 10.12.2026 and 03:50 PM D) Rs. 0.01 Crore E) 08.12.2026
    Date and Time of E-Auction: 12.12.2026 11:00 AM to 04:00 PM
    TERMS AND CONDITIONS OF E-AUCTION
    Contact: sam_delhi@pnb.co.in
    """

    res2 = ingest_document(
        db,
        {
            "source_name": "Punjab National Bank",
            "source_url": url,
            "document_type": "auction_notice",
            "content": revised_notice_text.encode("utf-8"),
            "mime_type": "application/pdf",
        },
    )
    db.flush()

    assert res2["content_changed"] is True
    assert res2["document"].id == doc.id
    assert db.query(Document).filter(Document.source_url == url).count() == 1

    # Verify Property fields updated in place
    assert prop.reserve_price == 24000000.0
    assert prop.emd == 2400000.0
    assert prop.emd_deadline.strftime("%Y-%m-%d %H:%M") == "2026-12-10 15:50"
    assert prop.auction_start.strftime("%Y-%m-%d %H:%M") == "2026-12-12 11:00"

    # Verify Evidence rows are fresh
    ev_rows = db.query(Evidence).filter(
        Evidence.property_id == prop.id,
        Evidence.document_id == doc.id,
    ).all()
    ev_dict = {e.field: e.value for e in ev_rows}
    assert "24,000,000" in ev_dict["reserve_price"]
    assert "2,400,000" in ev_dict["emd"]
    assert "10-Dec-2026" in ev_dict["emd_deadline"]
    assert "12-Dec-2026" in ev_dict["auction_window"]
