from datetime import date, datetime

from app.ingestion.banknet_source import BankNetSourceAdapter
from app.ingestion.save import save_ingested_properties
from app.models import IngestionRun, Property, PropertyDocument
from app.services.auction_date import IST_TIMEZONE


def test_round_filters_and_cutoff(client, db, monkeypatch):
    now = datetime(2026, 11, 20, 13, 29, 59, 999999, tzinfo=IST_TIMEZONE)
    for module in ("properties", "auction_status", "analyst"):
        monkeypatch.setattr(f"app.services.{module}.get_current_ist_datetime", lambda: now)
    rows = [
        Property(id=1662, auction_start=datetime(2026, 11, 20, 6), auction_end=datetime(2026, 11, 20, 8),
                 extra_data={"propertyDetailId": 294480}),
        Property(id=1700, auction_start=datetime(2026, 11, 20, 15), auction_end=datetime(2026, 11, 20, 17),
                 extra_data={"verifiedRegistrationStart": "2026-11-20T10:00:00", "verifiedRegistrationEnd": "2026-11-20T12:00:00"}),
        Property(id=1701, auction_start=datetime(2026, 11, 20, 15), auction_end=datetime(2026, 11, 20, 17),
                 extra_data={"verifiedRegistrationStart": "2026-11-20T10:00:00", "verifiedRegistrationEnd": "2026-11-20T14:00:00"}),
        Property(id=1702, bank_name="Punjab National Bank"),
        Property(id=1703, raw_status="cancelled", bank_name="Punjab National Bank"),
        Property(id=1704, raw_status="completed", foreclosure_status="sold", extra_data={"propertyDetailId": 98}),
        Property(id=1705, raw_status="sold", extra_data={"propertyDetailId": 99}),
        Property(id=1706, raw_status="unsold", extra_data={"propertyDetailId": 100}),
    ]
    for row in rows:
        row.user_id = 1
        row.address = f"Auction property {row.id}"
        row.auction_date = date(2026, 11, 20)
        row.city = "Malda"
        row.locality = "English Bazar"
        row.area_sqft = 900
        row.created_at = datetime(2026, 11, 20, 7, tzinfo=IST_TIMEZONE)
    db.add_all(rows)
    db.commit()

    def listing(inventory, **filters):
        result = client.get("/properties/", params={"inventory": inventory, **filters})
        result.raise_for_status()
        return result.json()

    def ids(result):
        return [row["id"] for row in result["items"]]

    assert ids(listing("open", round_filter="live")) == [1662]
    assert ids(listing("open", round_filter="upcoming")) == [1700, 1701]
    assert ids(listing("open", round_filter="registration_open")) == [1701]
    day_only = client.get("/properties/1702").json()["auction_round_status"]
    assert day_only["status"] == "scheduled" and not day_only["closing_time_confirmed"]
    assert day_only["auction_close_at"] is None
    assert ids(listing("sold")) == [1705]
    assert ids(listing("past", round_filter="unsold")) == [1706]
    assert ids(listing("past", round_filter="cancelled")) == [1703]

    now = datetime(2026, 11, 20, 13, 30, tzinfo=IST_TIMEZONE)
    assert not ids(listing("open", round_filter="live"))
    filters = {"round_filter": "outcome_unknown", "city": "Malda", "locality": "English Bazar",
               "min_area": 850, "max_area": 950, "date_added": "today",
               "auction_date_from": "2026-11-20", "auction_date_to": "2026-11-20", "limit": 1}
    monkeypatch.setattr("app.services.properties.get_current_ist_date", lambda: now.date())
    first = listing("past", **filters)
    second = listing("past", page=2, **filters)
    assert first["total"] == second["total"] == first["pages"] == 2
    assert ids(first) == [1662] and ids(second) == [1704]
    status = first["items"][0]["auction_round_status"]
    assert status == client.get("/properties/1662").json()["auction_round_status"]
    assert status["label"] == "Bidding closed · Outcome unknown"
    assert ids(listing("open", search="Lot #1662")) == [1662]
    chat = client.post("/documents/rag", json={"question": "i want to buy this", "property_id": 1662}).json()
    assert status["label"] in chat["answer"]
    summary = client.get("/properties/summary").json()
    assert summary["upcoming_auctions"] == listing("open")["total"]
    assert summary["past_auctions"] == listing("past")["total"]


def test_verified_revision_keeps_round_and_reauction_keeps_notice(client, db, monkeypatch):
    now = datetime(2026, 11, 20, 14, tzinfo=IST_TIMEZONE)
    for module in ("properties", "auction_status", "analyst"):
        monkeypatch.setattr(f"app.services.{module}.get_current_ist_datetime", lambda: now)
    run = IngestionRun(source_name="BankNetSourceAdapter", started_at=now, status="running")
    db.add(run)
    db.commit()
    adapter = BankNetSourceAdapter()
    item = {
        "propertyDetailId": 294480, "auctionId": 380007, "propertyUniqueId": "CNRB108468179A",
        "propertyBankName": "Canara Bank", "address": "Commercial Space, English Bazar",
        "auctionFrom": "2026-11-20T11:30:00+05:30", "auctionTo": "2026-11-20T13:30:00+05:30",
        "auctionStatus": "completed",
    }
    notice = {"source_name": "BaankNet", "source_url": "https://cdn.baanknet.com/501193.pdf",
              "document_type": "sale_notice", "content": "Official sale notice for round 380007."}

    def ingest(source, documents=()):
        prop = adapter.extract(source)
        assert prop is not None
        save_ingested_properties(db, [{"property": prop, "documents": list(documents)}], 1, run.id)

    ingest(item, [notice])
    previous = db.query(Property).one()
    assert previous.foreclosure_status == "closed"
    previous_id = previous.id
    revised = {**item, "auctionTo": "2026-11-20T14:30:00+05:30", "auctionStatus": "live"}
    ingest(revised)
    assert db.query(Property).count() == 1
    assert client.get(f"/properties/{previous_id}").json()["auction_round_status"]["status"] == "live"

    now = datetime(2026, 11, 20, 14, 30, tzinfo=IST_TIMEZONE)
    new = {**item, "auctionId": 381110, "auctionFrom": "2026-12-03T10:00:00+05:30",
           "auctionTo": "2026-12-03T16:00:00+05:30", "auctionStatus": "upcoming"}
    ingest(new)
    ingest(new)
    assert db.query(Property).count() == 2
    current = db.query(Property).filter_by(auction_id="381110").one()
    current.extra_data = {**current.extra_data, "verifiedListingUrl": "https://baanknet.com/property-detail/294480/verified",
                          "listingVerificationStatus": "verified"}
    db.commit()
    assert db.query(PropertyDocument).filter_by(property_id=previous_id).count() == 1
    past = client.get(f"/properties/{previous_id}").json()
    assert past["auction_round_status"]["status"] == "closed" and past["source_notice_url"] == notice["source_url"]
    opened = client.get("/properties/", params={"inventory": "open"}).json()["items"][0]
    assert opened["id"] == current.id and opened["auction_round_status"]["previous_round_id"] == previous_id
    chat = client.post("/documents/rag", json={"question": "I want to buy this", "property_id": previous_id}).json()
    actions = {row["title"]: row["source_id"] for row in chat["citations"] if row["kind"] == "action"}
    assert actions["View original listing for new round"] == current.extra_data["verifiedListingUrl"]
    assert actions["View notice PDF"] == notice["source_url"]
