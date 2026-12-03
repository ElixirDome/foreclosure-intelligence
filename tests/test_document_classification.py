from datetime import datetime, timezone
import io
import pypdf
from fastapi.testclient import TestClient

from app.main import app
from app.services.document_classification import (
    classify_auction_document,
    select_primary_sale_notice,
)


def test_classify_auxiliary_documents_correctly():
    # Lot 1006 documents
    photo_res = classify_auction_document("photo", "TRADEX ENTERPRISES_0001 photo.pdf")
    assert photo_res["document_type"] == "photographs"
    assert photo_res["is_sale_notice"] is False

    ror_res = classify_auction_document("ROR TRADEX", "TRADEX ENTERPRISES_0001  ROR.pdf")
    assert ror_res["document_type"] == "record_of_rights"
    assert ror_res["is_sale_notice"] is False
    assert ror_res["language"] == "vernacular"
    assert ror_res["is_upside_down"] is True


def test_classify_legal_notice_hierarchy():
    # Demand Notice (SARFAESI 13(2))
    demand = classify_auction_document("Demand Notice", "demand.pdf")
    assert demand["document_type"] == "demand_notice"
    assert demand["is_sale_notice"] is False

    # Possession Notice (Rule 8(1))
    possession = classify_auction_document("Possession Notice", "possession.pdf")
    assert possession["document_type"] == "possession_notice"
    assert possession["is_sale_notice"] is False

    # Terms and Conditions
    terms = classify_auction_document("Terms and Conditions", "terms.pdf")
    assert terms["document_type"] == "tender_terms"
    assert terms["is_sale_notice"] is False

    # Genuine Sale Notice (English)
    sn_eng = classify_auction_document("Sale Notice English paper pub", "Sale Notice English Paper.pdf")
    assert sn_eng["document_type"] == "sale_notice"
    assert sn_eng["is_sale_notice"] is True
    assert sn_eng["language"] == "english"

    # Genuine Sale Notice (Telugu)
    sn_tel = classify_auction_document("Sale notice Telugu paper pub", "Sale Notice Telugu paper.pdf")
    assert sn_tel["document_type"] == "sale_notice"
    assert sn_tel["is_sale_notice"] is True
    assert sn_tel["language"] == "vernacular"


def test_select_primary_sale_notice_excludes_photos_and_ror():
    # For Lot 1006 where SBI only uploaded photos and ROR
    lot1006_docs = [
        {"filepath": "auction/493141.pdf", "description": "photo", "filename": "photo.pdf"},
        {"filepath": "auction/493142.pdf", "description": "ROR TRADEX", "filename": "ROR.pdf"},
    ]
    url, classification = select_primary_sale_notice(lot1006_docs)
    # Must NOT select photo or ROR as the sale notice!
    assert url is None
    assert classification is None


def test_select_primary_sale_notice_prefers_english_sale_notice():
    # For properties with multiple legal files (e.g. Prop 917)
    multi_docs = [
        {"filepath": "auction/demand.pdf", "description": "Demand Notice", "filename": "demand.pdf"},
        {"filepath": "auction/possession.pdf", "description": "Possession Notice", "filename": "possession.pdf"},
        {"filepath": "auction/sale_telugu.pdf", "description": "Sale Notice Telugu Paper", "filename": "sale_telugu.pdf"},
        {"filepath": "auction/sale_eng.pdf", "description": "Sale Notice English Paper", "filename": "sale_eng.pdf"},
        {"filepath": "auction/terms.pdf", "description": "Terms and Conditions", "filename": "terms.pdf"},
    ]
    url, classification = select_primary_sale_notice(multi_docs)
    assert url == "https://cdn.baanknet.com/auction/sale_eng.pdf"
    assert classification["document_type"] == "sale_notice"
    assert classification["language"] == "english"


def test_auto_rotate_endpoint_serves_upright_pdf(client, db, monkeypatch):
    from types import SimpleNamespace
    from app.models import Document

    pdf = io.BytesIO()
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(pdf)

    source_url = "https://cdn.baanknet.com/auction/ror.pdf"

    def fetch_pdf(url, timeout):
        assert url == source_url
        return SimpleNamespace(status_code=200, content=pdf.getvalue())

    monkeypatch.setattr("requests.get", fetch_pdf)
    now = datetime.now(timezone.utc)
    doc = Document(
        source_name="BankNet",
        source_url=source_url,
        title="ROR TRADEX",
        filename="TRADEX ENTERPRISES_0001 ROR.pdf",
        document_type="record_of_rights",
        first_seen_at=now,
        last_seen_at=now,
    )
    db.add(doc)
    db.commit()

    res = client.get(f"/documents/{doc.id}/file")
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/pdf"
    reader = pypdf.PdfReader(io.BytesIO(res.content))
    assert len(reader.pages) == 1
    assert reader.pages[0].rotation == 180
