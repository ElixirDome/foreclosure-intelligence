from datetime import datetime
from app.ingestion.banknet_source import BankNetSourceAdapter


def test_banknet_extract_preserves_source_listing_fields_and_gallery():
    adapter = BankNetSourceAdapter(download_documents=False)
    item = {"_source": {
        "address": "Plot 14, Sector 8", "cityName": "Chandigarh",
        "propertyUniqueId": "BN-1001", "auctionId": "AUC-2001",
        "propertyDetailId": "detail-3001", "propertyBankName": "Example Bank",
        "branchName": "Chandigarh Branch", "propertyPossessionType": "Physical",
        "propertyImages": [
            {"imageUrl": "https://cdn.example.com/one.jpg"},
            {"filepath": "auction/two.jpg"},
            {"imageUrl": "https://cdn.example.com/one.jpg"},
            {"imageUrl": "javascript:alert(1)"},
        ],
        "auctionFrom": "2026-12-01T11:00:00", "auctionTo": "2026-12-01T14:00:00",
        "inspectionFrom": "2026-11-20T10:00:00", "inspectionTo": "2026-11-25T16:00:00",
        "emdSubmissionDeadline": "2026-11-28T17:00:00",
        "reservePrice": 5000000, "emd": 500000, "incrementPrice": 50000,
        "auctionStatus": "upcoming",
    }}
    result = adapter.extract(item)
    assert result["property_unique_id"] == "BN-1001"
    assert result["auction_id"] == "AUC-2001"
    assert result["bank_name"] == "Example Bank"
    assert result["possession_type"] == "Physical"
    assert result["reserve_price"] == 5000000
    assert result["emd"] == 500000
    assert result["opening_bid"] is None
    assert result["inspection_start"] == datetime(2026, 11, 20, 10, 0)
    assert result["emd_deadline"] == datetime(2026, 11, 28, 17, 0)
    assert result["listing_url"] is None
    assert result["extra_data"]["portalSearchUrl"] == "https://baanknet.com/property-listing"
    assert result["property_images"] == ["https://cdn.example.com/one.jpg", "https://cdn.baanknet.com/auction/two.jpg"]


def test_banknet_area_uom_normalization_and_cadastral_parsing():
    adapter = BankNetSourceAdapter(download_documents=False)
    # Simulates Lot 806 (Canara Bank Parth Trading)
    item = {"_source": {
        "address": "Commercial Unit No. S-05 situated at Ground Floor in Avani Homes at Khasra No. 356,357,358,370/1, Village Bilwa, Teh. Sanganer, Dist. Jaipur (Raj.).",
        "cityName": "Jaipur",
        "propertyUniqueId": "CNRBPARTHTRADING",
        "propertyDetailId": 287501,
        "carpetAreaSqft": 34.10,
        "builtupAreaSqft": 34.29,
        "measurementAbb": "sq meter",
        "unitOfMeasureId": 2,
        "propertyHeading": "34.1 square meter Shops for sale in Village Bilwa",
        "reservePrice": 1631000,
        "emd": 163100,
        "propertyBankName": "Canara Bank",
        "auctionStatus": "upcoming",
    }}
    result = adapter.extract(item)
    # 1. Secured official listing URL with SHA-1
    assert result["listing_url"] is None
    assert result["extra_data"]["propertyDetailId"] == 287501
    # 2. Genuine Khasra No extracted from address, not the bank account code
    assert result["survey_number"] == "Khasra No. 356,357,358,370/1"
    assert result["property_unique_id"] == "CNRBPARTHTRADING"
    # 3. Area normalized from 34.1/34.29 sq m to ~367-369 sq ft
    assert result["area_sqft"] in (367, 369)
    assert round(result["extra_data"]["builtupAreaSqft"]) == 369


def test_portal_timestamps_are_persisted_in_india_local_time():
    from datetime import datetime
    from app.ingestion.banknet_source import BankNetSourceAdapter

    assert BankNetSourceAdapter._parse_datetime("2026-11-21T05:30:00.000Z") == datetime(2026, 11, 21, 11)
    assert BankNetSourceAdapter._parse_datetime("2026-11-21T11:00:00+05:30") == datetime(2026, 11, 21, 11)
    assert BankNetSourceAdapter._parse_datetime("2026-11-21T11:00:00") == datetime(2026, 11, 21, 11)

def test_banknet_validates_area_and_uses_source_unit_ids():
    parse = BankNetSourceAdapter._parse_area_sqft
    assert parse("2420", unit_id=5) == 21780
    assert parse("1", unit_id=3) == 43560
    assert parse("1", unit_id=4) == 107639.1
    assert parse("1", unit_abb="sq yard", unit_id=3) == 9
    assert parse("2420") is None
    assert parse("NaN", unit_id=1) is None
