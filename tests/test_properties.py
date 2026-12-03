from datetime import date, datetime, timedelta, timezone
import pytest

from app.dependencies import get_llm_provider
from app.main import app
from app.models import Property
from app.schemas import PropertyAIAnalysis
from app.services.properties import analyze_property_with_ai
from app.services.valuation import record_valuation


def _create_property(client, *, address="Test Property", **overrides):
    payload = {
        "address": address,
        "city": "Bengaluru",
        "locality": "Whitefield",
        "price": 100000,
        "bedrooms": 3,
        "bathrooms": 2,
        "area_sqft": 1500,
        "auction_date": (date.today() + timedelta(days=30)).isoformat(),
        "foreclosure_status": "active",
        "opening_bid": 60000,
        "property_type": "single_family",
    }
    payload.update(overrides)
    return client.post("/properties/", json=payload)


def _record_test_valuation(
    db,
    property_id: int,
    value: float = 90000,
    *,
    set_reserve_price: bool = True,
):
    """Seed a valuation through the same service used by automated valuation."""
    property_obj = db.query(Property).filter(Property.id == property_id).first()
    if set_reserve_price and property_obj.reserve_price is None:
        property_obj.reserve_price = property_obj.opening_bid
        db.commit()
    return record_valuation(
        db=db,
        property_id=property_id,
        estimated_value=value,
        valuation_method="residential_comparable_sales",
        source="market_comparables",
        confidence=None,
    )


def test_create_property(client):
    response = _create_property(
        client,
        address="123 Test Street",
        opening_bid=300000,
    )

    assert response.status_code == 201
    data = response.json()
    assert data["address"] == "123 Test Street"
    assert data["foreclosure_status"] == "active"
    assert data["opening_bid"] == 300000
    assert data["estimated_value"] is None


def test_dashboard_combined_filters_and_pagination(client, db, monkeypatch):
    monkeypatch.setattr("app.services.properties.get_current_ist_date", lambda: date(2026, 11, 20))
    recent = datetime(2026, 11, 19, 18, 30, tzinfo=timezone.utc)  # Midnight in India.
    before_today = recent - timedelta(seconds=1)

    def listing(address, *, city="Malda", locality="Pirojpur", area=750, added=recent, kind="Residential"):
        row = Property(
            user_id=1, address=address, city=city, locality=locality,
            area_sqft=area, property_type=kind, created_at=added,
        )
        db.add(row)
        db.flush()
        return row

    residential = listing("Dwijendra Residency")
    commercial = listing("Dwijendra Offices", area=800, kind="Commercial")
    boundary = listing("Dwijendra Yesterday", added=before_today)
    legacy = listing("Dwijendra Legacy")
    legacy.created_at = None
    listing("Dwijendra Far", city="Kolkata", locality="Salt Lake")
    listing("Dwijendra Downtown", locality="English Bazar")
    listing("Dwijendra Small", area=600)
    listing("Unrelated address")
    db.commit()

    assert client.get("/properties/locations").json() == {"cities": ["Kolkata", "Malda"]}
    assert client.get("/properties/locations", params={"city": "Malda"}).json() == {
        "localities": ["English Bazar", "Pirojpur"],
    }
    params = {
        "search": "Pirojpur Dwijendra", "inventory": "all", "city": "Malda",
        "locality": "Pirojpur", "min_area": 750, "max_area": 800, "date_added": "today", "limit": 1,
    }
    first = client.get("/properties/", params=params).json()
    second = client.get("/properties/", params={**params, "page": 2}).json()
    assert first["total"] == second["total"] == first["pages"] == 2
    assert [first["items"][0]["id"], second["items"][0]["id"]] == [residential.id, commercial.id]

    for window in ("7", "30", "90"):
        result = client.get("/properties/", params={**params, "limit": 20, "date_added": window}).json()
        assert [row["id"] for row in result["items"]] == [residential.id, commercial.id, boundary.id]

    del params["date_added"]
    unbounded = client.get("/properties/", params={**params, "limit": 20, "search": "Dwijendra Pirojpur"}).json()
    assert [row["id"] for row in unbounded["items"]] == [residential.id, commercial.id, boundary.id, legacy.id]
    assert client.get("/properties/", params={"min_area": 800, "max_area": 750}).status_code == 422


def test_new_listing_has_a_creation_timestamp(client, db):
    before = datetime.now(timezone.utc)
    response = _create_property(client)
    assert response.status_code == 201
    prop = db.get(Property, response.json()["id"])
    created = prop.created_at
    assert created is not None
    assert before <= created.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)


def test_create_property_invalid_foreclosure_status(client):
    response = _create_property(
        client,
        address="123 Invalid Street",
        foreclosure_status="banana",
    )
    assert response.status_code == 422


def test_property_analysis(client, db):
    response = _create_property(client, address="123 Analysis Street")
    assert response.status_code == 201
    property_id = response.json()["id"]
    _record_test_valuation(db, property_id)

    analysis_response = client.get(f"/properties/{property_id}/analysis")
    assert analysis_response.status_code == 200
    analysis = analysis_response.json()
    assert analysis["discount_amount"] == 30000
    assert analysis["discount_percentage"] == pytest.approx(33.333333333333336)
    assert analysis["deal_score"] == pytest.approx(23.333333333333336)


def test_property_analysis_rejects_missing_automated_estimate(client):
    response = _create_property(client, address="123 Unvalued Street")
    assert response.status_code == 201

    analysis_response = client.get(
        f"/properties/{response.json()['id']}/analysis"
    )
    assert analysis_response.status_code == 400
    assert analysis_response.json()["detail"] == (
        "Deal analysis requires an automated comparable-based valuation"
    )


def test_property_analysis_rejects_missing_reserve_price(client, db):
    response = _create_property(
        client,
        address="123 Missing Reserve Street",
        opening_bid=60000,
    )
    assert response.status_code == 201
    property_id = response.json()["id"]
    _record_test_valuation(db, property_id, set_reserve_price=False)

    analysis_response = client.get(f"/properties/{property_id}/analysis")
    assert analysis_response.status_code == 400
    assert analysis_response.json()["detail"] == (
        "Deal analysis requires reserve_price"
    )


def test_list_properties(client, db):
    response = _create_property(client, address="123 List Street")
    assert response.status_code == 201
    _record_test_valuation(db, response.json()["id"])

    response = client.get("/properties/")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["page"] == 1
    assert data["limit"] == 20
    assert data["pages"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["address"] == "123 List Street"
    assert data["items"][0]["discount_percentage"] == pytest.approx(33.333333333333336)
    assert data["items"][0]["deal_score"] == pytest.approx(23.333333333333336)


def test_list_properties_filters_by_foreclosure_status(client):
    _create_property(client, address="Active Property", foreclosure_status="active")
    _create_property(client, address="Scheduled Property", foreclosure_status="scheduled")

    response = client.get("/properties/", params={"foreclosure_status": "active"})
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["items"][0]["address"] == "Active Property"


def test_list_properties_filters_by_discount(client, db):
    good = _create_property(client, address="Good Deal", opening_bid=50000)
    small = _create_property(client, address="Small Deal", opening_bid=90000)
    assert good.status_code == 201
    assert small.status_code == 201

    for response in (good, small):
        _record_test_valuation(db, response.json()["id"], 100000)

    response = client.get("/properties/", params={"min_discount": 30})
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["items"][0]["address"] == "Good Deal"


def test_analyze_property_with_ai(client, fake_llm_provider, db):
    response = _create_property(client, address="123 Main Street")
    assert response.status_code == 201
    property_id = response.json()["id"]
    _record_test_valuation(db, property_id)
    property_obj = db.query(Property).filter(Property.id == property_id).first()

    result = analyze_property_with_ai(
        property=property_obj,
        provider=fake_llm_provider,
    )
    assert isinstance(result, PropertyAIAnalysis)
    assert result.summary == "Test property analysis."


def test_property_ai_analysis(client, fake_llm_provider):
    response = _create_property(client, address="123 Main Street")
    assert response.status_code == 201

    app.dependency_overrides[get_llm_provider] = lambda: fake_llm_provider
    try:
        response = client.get(
            f"/properties/{response.json()['id']}/analysis/ai"
        )
    finally:
        app.dependency_overrides.pop(get_llm_provider, None)

    assert response.status_code == 200
    data = response.json()
    assert data["summary"] == "Test property analysis."
    assert data["strengths"] == ["Good discount"]
    assert data["risks"] == ["Foreclosure risk"]
    assert data["due_diligence"] == ["Review foreclosure documents"]
    assert data["recommendation"] == "Investigate further."


def test_dashboard_inventory_filters_apply_before_pagination(client, db):
    from datetime import date
    from app.models import Property

    physical_open = Property(user_id=1, address="Open property", possession_type="Physical")
    no_photos = Property(user_id=1, address="Open without photos", property_images=[])
    old_sold = Property(
        user_id=1, address="Sold property", foreclosure_status="sold",
        auction_date=date(2020, 1, 1), property_images=["https://example.com/property.jpg"],
    )
    db.add_all([physical_open, no_photos, old_sold])
    db.commit()

    def fetch(**params):
        response = client.get("/properties/", params={"limit": 1, **params})
        assert response.status_code == 200
        return response.json()

    assert fetch(inventory="all")["total"] == 3
    assert fetch(inventory="open")["total"] == 2
    assert fetch(inventory="sold")["items"][0]["id"] == old_sold.id
    assert fetch(inventory="open", physical_only=True)["items"][0]["id"] == physical_open.id
    assert fetch(inventory="all", with_photos=True)["items"][0]["id"] == old_sold.id
    assert fetch(inventory="all", property_ids=str(old_sold.id))["items"][0]["id"] == old_sold.id
    assert fetch(inventory="all", property_ids="")["total"] == 0
