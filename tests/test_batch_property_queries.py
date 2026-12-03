import pytest
from datetime import date
from fastapi.testclient import TestClient

from app.main import app
from app.models import Property, User
from app.services.analyst import process_analyst_turn
from app.services.query_understanding import (
    QueryIntent,
    classify_query,
    extract_referenced_lots,
)
from app.services.multi_retriever import ContextItem, MultiSourceContext
from app.services.rag import _structured_from_context


@pytest.fixture(autouse=True)
def seed_batch_properties(db):
    """Seed test properties 1004, 1005, 1006 for batch query testing."""
    user = db.query(User).filter(User.id == 1).first()
    if not user:
        user = User(id=1, email="batch_test@example.com", password_hash="hash", role="user")
        db.add(user)
        db.commit()

    props = [
        Property(
            id=1004,
            user_id=1,
            bank_name="Punjab & Sind Bank",
            address="Plot No. 12, Balongi, Mohali, Punjab",
            city="Mohali",
            locality="Balongi",
            state="Punjab",
            property_type="Residential",
            property_sub_type="Plot",
            area_sqft=900,
            reserve_price=2000000.0,
            emd=200000.0,
            possession_type="Symbolic",
            auction_date=date(2026, 11, 28),
            survey_number="HB-44/12",
        ),
        Property(
            id=1005,
            user_id=1,
            bank_name="Punjab & Sind Bank",
            address="House No. 45, Behlolpur, Mohali, Punjab",
            city="Mohali",
            locality="Behlolpur",
            state="Punjab",
            property_type="Residential",
            property_sub_type="Independent House",
            area_sqft=1100,
            reserve_price=2200000.0,
            emd=220000.0,
            possession_type="Symbolic",
            auction_date=date(2026, 11, 28),
            survey_number="HB-45/8",
        ),
        Property(
            id=1006,
            user_id=1,
            bank_name="State Bank of India",
            address="Ganesh Nagar, Ainthapali, Sambalpur, Odisha",
            city="Sambalpur",
            locality="Ainthapali",
            state="Odisha",
            property_type="Residential",
            property_sub_type="13 BHK House",
            area_sqft=4200,
            reserve_price=38600000.0,
            emd=3860000.0,
            possession_type="Symbolic",
            auction_date=date(2026, 11, 30),
            survey_number="Khasra 204/9",
        ),
    ]

    for p in props:
        existing = db.query(Property).filter(Property.id == p.id).first()
        if not existing:
            db.add(p)
    db.commit()


# ==============================================================================
# Unit Tests: Lot and Range Extraction
# ==============================================================================
def test_extract_referenced_lots_range():
    # User's exact prompts
    assert extract_referenced_lots("list properties from 1004 through to 1006") == [1004, 1005, 1006]
    assert extract_referenced_lots("list details lot number 1004 through to 1006") == [1004, 1005, 1006]
    assert extract_referenced_lots("properties from 1004 to 1006") == [1004, 1005, 1006]
    assert extract_referenced_lots("between lot 1004 and 1006") == [1004, 1005, 1006]

    # Variations of range expressions
    assert extract_referenced_lots("lots 1004 to 1006") == [1004, 1005, 1006]
    assert extract_referenced_lots("check lots 1004-1006") == [1004, 1005, 1006]
    assert extract_referenced_lots("lot 1004 through 1006") == [1004, 1005, 1006]
    assert extract_referenced_lots("properties 1004 to 1007") == [1004, 1005, 1006, 1007]


def test_extract_referenced_lots_list():
    assert extract_referenced_lots("lots 1004, 1005, and 1006") == [1004, 1005, 1006]
    assert extract_referenced_lots("show me lot 806, 807, 808") == [806, 807, 808]
    assert extract_referenced_lots("lot #1004 and lot #1006") == [1004, 1006]


def test_extract_referenced_lots_single():
    assert extract_referenced_lots("tell me about lot 1005") == [1005]
    assert extract_referenced_lots("is lot #806 a good deal?") == [806]
    assert extract_referenced_lots("what is the sarfaesi process?") == []


# ==============================================================================
# Intent Classification & Drawer Scope Overriding
# ==============================================================================
def test_classify_query_overrides_drawer_scope_on_multi_lot(db):
    # Chatbot drawer had property_id=1005 active, but user asked about range 1004-1006
    result = classify_query(
        "list details lot number 1004 through to 1006",
        property_id=1005,
        db=db,
    )
    assert result.intent == QueryIntent.BATCH_PROPERTY_INQUIRY
    assert result.property_ids == [1004, 1005, 1006]
    assert result.property_id is None  # Descoped single property


def test_classify_query_overrides_drawer_scope_on_single_lot(db):
    # Chatbot drawer had property_id=1005 active, but user asked about lot 1004
    result = classify_query(
        "what is the reserve price for lot 1004?",
        property_id=1005,
        db=db,
    )
    assert result.property_id == 1004  # Explicit 1004 overrides drawer 1005


# ==============================================================================
# Batch Inquiry Processing & Comparative Table Output
# ==============================================================================
def test_batch_property_inquiry_returns_comparative_table(db):
    resp = process_analyst_turn(
        db=db,
        question="list details lot number 1004 through to 1006",
        property_id=1005,  # Passed from drawer
    )

    assert resp.intent == "batch_property_inquiry"
    # Must contain markdown comparative table
    assert "| Lot # | Bank Name | Location | Property Type | Reserve Price | EMD | Possession | Auction Date |" in resp.answer
    assert "| **1004** | Punjab & Sind Bank" in resp.answer
    assert "| **1005** | Punjab & Sind Bank" in resp.answer
    assert "| **1006** | State Bank of India" in resp.answer

    # Must contain action links for all 3 properties
    action_titles = [act["title"] for act in resp.action_links]
    assert any("1004" in t for t in action_titles)
    assert any("1005" in t for t in action_titles)
    assert any("1006" in t for t in action_titles)

    # Citations emitted for all 3 properties
    citation_props = [c.property_id for c in resp.citations if c.property_id]
    assert 1004 in citation_props
    assert 1005 in citation_props
    assert 1006 in citation_props


# ==============================================================================
# Purged Mock Valuation Red Flags
# ==============================================================================
def test_structured_analysis_does_not_contain_mock_valuation_red_flags():
    """Verify that fake AVM / missing comparables red flags are completely purged."""
    fake_flags = [
        "Independent market valuation is currently unavailable",
        "No market comparables retrieved for this property",
        "Auction reserve is recorded without an independent market valuation",
        "No auction-notice document chunks retrieved",
    ]

    ctx = MultiSourceContext(
        question="What are the risks?",
        items=[
            ContextItem(
                kind="property",
                source_id="property:1005",
                title="Property #1005",
                text="Property #1005: Symbolic possession under SARFAESI Sec 13(4).",
                score=1.0,
                metadata={"possession_type": "Symbolic", "foreclosure_status": "scheduled"},
            )
        ],
        property_ids=[1005],
    )

    structured = _structured_from_context(ctx)

    for flag in fake_flags:
        assert flag not in structured.risks, f"Legacy mock flag '{flag}' must be purged"

    # Genuine statutory risk should be present
    assert any("Symbolic possession" in r for r in structured.risks)


# ==============================================================================
# HTTP Route Integration
# ==============================================================================
def test_http_documents_chat_batch_query():
    client = TestClient(app)
    resp = client.post(
        "/documents/rag",
        json={
            "question": "list details lot number 1004 through to 1006",
            "property_id": 1005,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["method"] == "batch_property_inquiry"
    assert 1004 in data["property_ids"]
    assert 1005 in data["property_ids"]
    assert 1006 in data["property_ids"]
    assert "| Lot # | Bank Name | Location |" in data["answer"]

    # Verify risks do not contain fake valuation errors
    if data.get("structured") and data["structured"].get("risks"):
        for r in data["structured"]["risks"]:
            assert "market comparables" not in r.lower()
            assert "independent market valuation" not in r.lower()
