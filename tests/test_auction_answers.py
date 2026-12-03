from datetime import datetime
import pytest

from app.models import Property
from app.services import rag
from app.services.circuit_breaker import CircuitBreaker
from app.services.multi_retriever import ContextItem, MultiSourceContext


def test_auction_answers_match_list_and_detail(client, db):
    property_record = Property(
        user_id=1,
        address="Auction test property",
        reserve_price=120_000,
        opening_bid=110_000,
        emd=9_000,
        area_sqft=100,
        emd_deadline=datetime(2030, 5, 1, 15, 30),
    )
    db.add(property_record)
    db.commit()
    property_id = property_record.id

    listing = client.get("/properties/", params={"include_expired": True}).json()["items"][0]
    detail = client.get(f"/properties/{property_id}").json()
    for key, value in {
        "reserve_price": 120_000,
        "opening_bid": 110_000,
        "emd": 9_000,
        "emd_percentage": 7.5,
        "reserve_price_per_sqft": 1_200,
        "emd_deadline": "2030-05-01T15:30:00",
    }.items():
        assert listing[key] == detail[key] == value

    result = client.post("/documents/rag", json={
        "question": "What are the opening bid, EMD deadline and EMD percentage?",
        "property_id": property_id,
    })
    assert result.status_code == 200
    answer = result.json()
    assert answer["method"] == "status_inquiry"
    assert "Opening bid: ₹110,000.00" in answer["answer"]
    assert "EMD deadline: 2030-05-01 15:30" in answer["answer"]
    assert "EMD percentage: 7.5%" in answer["answer"]
    assert "Reserve price" not in answer["answer"]
    assert answer["citations"][0]["property_id"] == property_id
    assert answer["chunks_used"] == 0


def test_missing_emd_is_not_inferred_for_batch(client, db):
    props = [
        Property(user_id=1, address="First property", reserve_price=200_000),
        Property(user_id=1, address="Second property", reserve_price=300_000, emd=18_000),
    ]
    db.add_all(props)
    db.commit()
    first, second = [record.id for record in props]
    answer = client.post("/documents/rag", json={
        "question": f"What is the EMD for Lots #{first} and #{second}?",
    }).json()

    assert answer["method"] == "batch_property_inquiry"
    assert "Not recorded" in answer["answer"]
    assert "₹18,000.00" in answer["answer"]
    assert "₹20,000" not in answer["answer"]


def test_model_failure_preserves_fallback_and_citation_order(db, monkeypatch):
    context = MultiSourceContext(question="What does the notice say?", items=[
        ContextItem(
            kind="document",
            source_id=f"chunk:{chunk_id}",
            title="Auction notice",
            text=f"Excerpt {chunk_id}",
            score=0.5,
            metadata={"document_id": 1, "page_number": 1, "chunk_id": chunk_id},
        )
        for chunk_id in (11, 12)
    ])
    monkeypatch.setattr(rag, "build_multi_source_context", lambda *args, **kwargs: context)
    breaker = CircuitBreaker()
    monkeypatch.setattr("app.services.circuit_breaker.llm_circuit_breaker", breaker)

    class Provider:
        def generate_raw(self, prompt):
            assert "[2] Auction notice" in prompt
            return "The second excerpt says so [2]."

    result = rag.answer_question(db, context.question, multi_source=True, provider=Provider())
    assert result.method == "llm_multi_source"
    assert result.citations[1].chunk_id == 12

    class FailingProvider:
        def generate_raw(self, prompt):
            raise RuntimeError("Model is unavailable")

    result = rag.answer_question(db, context.question, multi_source=True, provider=FailingProvider())
    assert result.method == "structured_multi_source_fallback"
    assert "Excerpt 11" in result.answer
    assert breaker.get_metrics()["failure_count"] == 1

def test_shared_terms_cannot_replace_portal_fields_and_views_agree(client, db):
    from datetime import timezone
    from app.models import Document, PropertyDocument
    from app.services.notice_extraction import apply_notice_extraction_to_db

    prop = Property(
        user_id=1,
        address="Portal property",
        reserve_price=9_900_000,
        emd=990_000,
        area_sqft=21_780,
        extra_data={"propertyDetailId": 294596, "auction_terms_source": "banknet_api"},
    )
    notice = Document(
        source_name="Bank",
        document_type="tender_terms",
        extracted_text=(
            "Lot No. 1\nReserve price: Rs. 14,00,000\nArea 1000 sq ft\n"
            "Lot No. 2\nReserve price: Rs. 99,00,000"
        ),
        source_url="https://cdn.baanknet.com/terms.pdf",
        first_seen_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    db.add_all([prop, notice])
    db.flush()
    db.add(PropertyDocument(property_id=prop.id, document_id=notice.id, relationship_type="tender_terms"))
    db.flush()
    apply_notice_extraction_to_db(db, notice, property_ids=[prop.id])
    db.commit()

    detail = client.get(f"/properties/{prop.id}").json()
    row = client.get("/properties/", params={"property_ids": str(prop.id)}).json()["items"][0]
    for result in (detail, row):
        assert result["reserve_price"] == 9_900_000
        assert result["emd"] == 990_000
        assert result["emd_percentage"] == 10
        assert result["reserve_price_per_sqft"] == 454.55
        assert result["opening_bid"] is None
        assert result["source_listing_url"] is None
        assert result["source_search_url"] == "https://baanknet.com/property-listing"
        assert result["source_notice_url"] is None

    reply = client.post("/documents/rag", json={
        "question": f"What is the EMD percentage and price per square feet for lot #{prop.id}?",
    }).json()
    assert reply["method"] == "status_inquiry"
    assert "454.55" in reply["answer"]
    assert "10.0%" in reply["answer"]


@pytest.mark.parametrize(
    ("saved", "extra", "expected"),
    [
        (
            "https://baanknet.com/property-detail/294480/old",
            {"propertyDetailId": 294480, "verifiedListingUrl": "https://baanknet.com/property-detail/294480/checked"},
            ("https://baanknet.com/property-detail/294480/checked", None, None),
        ),
        (
            "https://baanknet.com/property-detail/294480/old",
            {"propertyDetailId": 294480, "noticeUrl": "https://cdn.baanknet.com/501193.pdf"},
            (None, "https://cdn.baanknet.com/501193.pdf", "https://baanknet.com/property-listing"),
        ),
        (
            "https://baanknet.com/property-detail/294480/old",
            {"propertyDetailId": 294480, "verifiedListingUrl": "https://baanknet.com/property-detail/77/wrong"},
            (None, None, "https://baanknet.com/property-listing"),
        ),
        (None, {}, (None, None, None)),
        (
            "https://www.pnb.bank.in/ViewTenderEauction.aspx?fileid=+abc==",
            {"auctionPlatform": "BaankNet"},
            (None, "https://www.pnb.bank.in/ViewTenderEauction.aspx?fileid=%2Babc%3D%3D",
             "https://baanknet.com/property-listing"),
        ),
        ("/documents/41/file", {}, (None, None, None)),
    ],
)
def test_property_views_agree_on_source_destination(client, db, saved, extra, expected):
    prop = Property(user_id=1, address="Original address", listing_url=saved, extra_data=extra)
    db.add(prop)
    db.commit()
    detail = client.get(f"/properties/{prop.id}").json()
    row = client.get("/properties/", params={"property_ids": str(prop.id)}).json()["items"][0]
    for result in (detail, row):
        assert tuple(result[field] for field in ("source_listing_url", "source_notice_url", "source_search_url")) == expected
        assert result["listing_url"] == expected[0]


def test_auction_participation_intent_and_source_actions(client, db):
    portal = "https://baanknet.com/property-listing"
    notice = "https://cdn.baanknet.com/501193.pdf"
    exact = "https://baanknet.com/property-detail/294480/verified"
    prop = Property(id=1662, user_id=1, address="Commercial Space", property_unique_id="CNRB108468179A",
                    auction_end=datetime(2020, 11, 18, 13, 30),
                    listing_url="https://baanknet.com/property-detail/294480/blocked",
                    extra_data={"propertyDetailId": 294480, "noticeUrl": notice})
    db.add(prop)
    db.commit()

    def ask(question, **context):
        response = client.post("/documents/rag", json={"question": question, **context})
        response.raise_for_status()
        result = response.json()
        actions = {row["title"]: row["source_id"] for row in result["citations"] if row["kind"] == "action"}
        return result, actions

    result, actions = ask("im intrested in buying the lot 1662")
    assert result["method"] == "auction_participation"
    assert result["property_ids"] == [1662]
    assert "Bidding has ended" in result["answer"]
    assert actions == {"View notice PDF": notice, "Search auction portal": portal}
    search_action = next(row for row in result["citations"] if row["source_id"] == portal)
    assert (search_action["reference_label"], search_action["reference_value"]) == ("Bank Property ID", "CNRB108468179A")

    prop.extra_data = {**prop.extra_data, "verifiedListingUrl": exact}
    db.commit()
    for question, context in (
        ("How do I bid on this?", {"property_id": 1662}),
        ("Send me the official auction link", {
            "conversation_history": [{"role": "assistant", "content": "Lot 1662", "property_id": 1662}],
        }),
    ):
        result, actions = ask(question, **context)
        assert result["method"] == "auction_participation"
        assert result["property_ids"] == [1662]
        assert actions == {"View original listing": exact, "View notice PDF": notice}

    result, _ = ask("Is this lot worth buying?", property_id=1662)
    assert result["method"] == "property_deal_inquiry"


def test_structured_extraction_keeps_opening_bid_and_reserve_separate():
    from app.services.structured_extraction import extract_from_text

    extracted = extract_from_text("Reserve price: Rs. 99,00,000\nOpening Bid: Rs. 1.05 crore")
    assert extracted.property.reserve_price == 9_900_000
    assert extracted.property.opening_bid == 10_500_000
    assert {row.field for row in extracted.evidence} == {"reserve_price", "opening_bid"}

    opening = extract_from_text("Start price: Rs. 500")
    assert opening.property.reserve_price is None
    assert opening.property.opening_bid == 500

def test_notice_extension_answer_is_short_and_cites_page(client, db):
    from datetime import timezone
    from app.models import Document, DocumentChunk, PropertyDocument

    prop = Property(user_id=1, address="Test lot")
    notice = Document(
        source_name="Bank",
        document_type="tender_terms",
        title="Official terms",
        source_url="https://cdn.baanknet.com/extension-terms.pdf",
        first_seen_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    db.add_all([prop, notice])
    db.flush()
    db.add(PropertyDocument(property_id=prop.id, document_id=notice.id, relationship_type="tender_terms"))
    db.add(DocumentChunk(
        document_id=notice.id,
        chunk_index=0,
        page_number=3,
        text="Bidding closes at 4 PM with unlimited exten-\nsions of 10 minutes each.",
    ))
    db.commit()

    response = client.post("/documents/rag", json={
        "question": f"What does the notice say about bidding extensions for lot #{prop.id}?",
    })
    result = response.json()
    assert response.status_code == 200
    assert "unlimited 10-minute increments" in result["answer"]
    assert result["model_version"] == "deterministic"
    assert result["citations"][0]["page_number"] == 3

def test_bare_lot_resolves_the_pending_question_without_a_hash(client, db):
    prop = Property(id=2231, user_id=1, address="Test property", reserve_price=13_875_000)
    db.add(prop)
    db.commit()

    result = client.post("/documents/rag", json={
        "question": "2231",
        "conversation_history": [
            {"role": "user", "text": "What is the reserve price?"},
            {"role": "assistant", "text": "Enter a lot number, such as 2231, or choose a listing on the dashboard."},
        ],
    }).json()
    assert result["property_ids"] == [2231]
    assert result["method"] == "status_inquiry"
    assert result["model_version"] == "deterministic"
    assert "Lot 2231" in result["answer"]
    assert "#" not in result["answer"]
    assert "Reserve price" in result["answer"]
    assert "Auction date" not in result["answer"]

    direct = client.post("/documents/rag", json={"question": "2231"}).json()
    assert direct["property_ids"] == [2231]
    assert direct["method"] == "status_inquiry"

def test_replaced_listing_and_bundled_price_are_consistent(client, db):
    correct = Property(
        id=2236, user_id=1, address="Flat and garage", reserve_price=3_142_000,
        emd=314_200, area_sqft=835, extra_data={"bundled_assets": True},
    )
    duplicate = Property(
        id=2237, user_id=1, address="Boundary reference",
        foreclosure_status="archived", extra_data={"listing_replaced_by": 2236},
    )
    db.add_all([correct, duplicate])
    db.commit()

    items = client.get("/properties/", params={"inventory": "all"}).json()["items"]
    assert [item["id"] for item in items] == [2236]
    assert items[0]["reserve_price_per_sqft"] is None
    assert client.get("/properties/2236").json()["reserve_price_per_sqft"] is None
    reply = client.post("/documents/rag", json={"question": "2237"}).json()
    assert reply["property_ids"] == [2236]
    assert "corrected auction" in reply["answer"]
