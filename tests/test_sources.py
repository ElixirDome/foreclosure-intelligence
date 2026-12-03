import pytest
from datetime import datetime, timedelta, timezone
from pydantic import ValidationError
from requests import Response

from app.ingestion.custom_source import CustomHtmlSourceAdapter
from app.routes.sources import ConnectSourceRequest
from app.services.listing_sources import listing_source_links, separate_saved_listing, verify_original_listing


def test_notice_url_is_never_a_listing_and_uses_named_bidding_portal():
    notice = "https://www.pnb.bank.in/ViewTenderEauction.aspx?fileid=123"
    extra = {"auctionPlatform": "BaankNet", "verifiedListingUrl": notice}
    listing, pdf, search = listing_source_links(notice, extra)
    assert (listing, pdf, search) == (None, notice, "https://baanknet.com/property-listing")
    assert separate_saved_listing(notice, extra) is None
    assert extra["noticeUrl"] == notice
    assert separate_saved_listing("/documents/41/file", extra) is None
    assert extra["legacyDocumentUrl"] == "/documents/41/file"
    assert listing_source_links(None, {"auctionPlatform": "MSTC"}).search.endswith("/property_search.jsp")


def test_noncurrent_exact_listing_falls_back_to_portal_without_losing_notice():
    exact = "https://baanknet.com/property-detail/294480/old"
    notice = "https://cdn.baanknet.com/501193.pdf"
    extra = {"propertyDetailId": 294480, "verifiedListingUrl": exact, "noticeUrl": notice}
    for status in (
        {"listingVerificationStatus": "blocked"},
        {"listingVerifiedAt": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()},
    ):
        assert listing_source_links(exact, {**extra, **status}) == (None, notice, "https://baanknet.com/property-listing")


def test_connected_listing_verification_checks_final_destination_and_reference(monkeypatch):
    portal = "https://www.bankeauctions.com/search"
    exact = "https://www.bankeauctions.com/property/CBI-401"
    response = Response()
    response.status_code = 200
    response.url = exact
    response.headers["Content-Type"] = "text/html"
    response._content = b"<title>Property</title><p>Bank Property ID: CBI-401</p>"
    response._content_consumed = True
    monkeypatch.setattr("app.services.listing_sources.safe_get", lambda *args, **kwargs: response)
    adapter = CustomHtmlSourceAdapter("Bank portal", portal)
    item = {"url": exact, "text": "Bank Property ID: CBI-401"}
    assert adapter.extract(item)["listing_url"] == exact
    response.url = portal
    assert verify_original_listing(exact, portal, "CBI-401") is None
    response.url = exact
    response.headers["Content-Type"] = "application/pdf"
    assert verify_original_listing(exact, portal, "CBI-401") is None


def test_source_management_requires_admin(client):
    response = client.get("/sources/")
    assert response.status_code == 403
    assert response.json()["detail"] == "Insufficient permissions"


def test_connect_source_rejects_private_url():
    with pytest.raises(ValidationError):
        ConnectSourceRequest(
            name="Local test source",
            base_url="http://127.0.0.1:8000/internal",
        )


def test_custom_source_regex_requires_amount_capture_group():
    with pytest.raises(ValidationError):
        ConnectSourceRequest(
            name="Test source",
            base_url="https://example.com/auctions",
            rules={"reserve": r"Reserve Price:\s*\d+"},
        )


def test_custom_source_accepts_distinct_financial_extraction_rules():
    request = ConnectSourceRequest(
        name="Test source",
        base_url="https://example.com/auctions",
        rules={
            "opening_bid": r"Opening Bid:\s*₹?([\d,]+)",
            "reserve": r"Reserve Price:\s*₹?([\d,]+)",
            "emd": r"EMD:\s*₹?([\d,]+)",
        },
    )
    adapter = CustomHtmlSourceAdapter(
        name=request.name,
        listing_url=request.base_url,
        rules=request.rules,
    )

    result = adapter.extract({
        "text": "Opening Bid: ₹450,000 Reserve Price: ₹500,000 EMD: ₹50,000",
        "title": "Test property",
        "url": request.base_url,
    })

    assert result["opening_bid"] == 450000
    assert result["reserve_price"] == 500000
    assert result["emd"] == 50000
    assert result["price"] == 450000


def test_custom_source_does_not_guess_opening_bid_from_reserve():
    adapter = CustomHtmlSourceAdapter(
        name="Test source",
        listing_url="https://example.com/auctions",
        rules={"reserve": r"Reserve Price:\s*₹?([\d,]+)"},
    )

    result = adapter.extract({
        "text": "Reserve Price: ₹500,000",
        "title": "Test property",
        "url": adapter.listing_url,
    })

    assert result["reserve_price"] == 500000
    assert result["opening_bid"] is None
    assert result["price"] is None
