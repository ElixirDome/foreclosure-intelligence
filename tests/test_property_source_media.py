from datetime import datetime, timezone
from io import BytesIO

from PIL import Image

from app.models import Document, Property, PropertyDocument
from app.ingestion.banknet_source import BankNetSourceAdapter
from app.services.pnb_extraction import _parse_emd, extract_pnb_properties


def test_banknet_keeps_image_attachments_out_of_notice_pdf_preview_input():
    source = {"auctionDocuments": [
        {"filename": "Site photos.jpg", "filepath": "docs/site.jpg"},
        {"filename": "Property photographs.pdf", "filepath": "docs/site.pdf"},
        {"filename": "Sale notice.jpg", "filepath": "docs/notice.jpg"},
    ]}
    assert BankNetSourceAdapter._extract_image_urls(source) == ["https://cdn.baanknet.com/docs/site.jpg"]


def test_photo_pdf_preview_and_both_property_views(client, db, monkeypatch):
    photo_pdf = BytesIO()
    Image.new("RGB", (640, 480), "blue").save(photo_pdf, format="PDF")

    class Download:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def iter_content(self, chunk_size):
            yield photo_pdf.getvalue()

    def download(url, **kwargs):
        assert url == "https://cdn.baanknet.com/photos.pdf"
        assert kwargs["allow_redirects"] is False
        return Download()

    monkeypatch.setattr("requests.get", download)
    property_record = Property(user_id=1, address="Auction property")
    doc = Document(
        source_name="Baanknet",
        document_type="photographs",
        filename="photographs.pdf",
        mime_type="application/pdf",
        source_url="https://cdn.baanknet.com/photos.pdf",
        first_seen_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    db.add_all([property_record, doc])
    db.flush()
    db.add(PropertyDocument(property_id=property_record.id, document_id=doc.id, relationship_type="photographs"))
    db.commit()

    listing = client.get("/properties/").json()["items"][0]
    detail = client.get(f"/properties/{property_record.id}").json()
    assert listing["sources"][0]["document_id"] == detail["sources"][0]["document_id"] == doc.id
    photos = client.get("/properties/", params={"inventory": "all", "with_photos": True}).json()
    assert photos["total"] == 1
    assert photos["items"][0]["id"] == property_record.id
    assert client.get("/properties/summary").json()["with_photos"] == 1

    result = client.get(f"/documents/{doc.id}/photo-preview")
    assert result.status_code == 200
    assert result.headers["content-type"] == "image/jpeg"
    with Image.open(BytesIO(result.content)) as thumbnail:
        assert thumbnail.size == (640, 480)


def test_pnb_does_not_turn_unlabelled_table_decimal_into_rupee_emd():
    assert _parse_emd("Flat No. 1-D\nB) Rs 16.387") is None
    assert _parse_emd("B) Rs 16.387 lakh") == 1_638_700


def test_pnb_uses_labelled_auction_date_and_stops_at_next_property():
    rows = extract_pnb_properties(
        "Date/Time of E-Auction: 03.12.2026, 10:00 AM\n"
        "SCHEDULE OF THE SECURED ASSETS\n"
        "Property-1: Schedule-B: Residential flat bearing Flat No. 1-D at First Floor, "
        "measuring 713 sq.ft, Pirojpur, English Bazar, Malda. 08.05.2028\n"
        "Property-2: Schedule-B: Residential flat bearing Flat No. 1-B at First Floor, "
        "measuring 835 sq.ft, Pirojpur, English Bazar, Malda.\n"
        "Reserve Price: Rs. 81.42 lakh\nEMD: Rs. 8.142 lakh"
    )
    flat = next(row for row in rows if "1-D" in row["address"])
    assert flat["auction_date"].isoformat() == "2026-12-03"
    assert flat["emd"] is None
    assert flat["reserve_price"] is None

def test_pnb_scales_explicit_lakh_column_with_a_complete_pair():
    rows = extract_pnb_properties(
        "SCHEDULE OF THE SECURED ASSETS\n"
        "A) Reserve Price (Rs. in lacs) B) EMD\n"
        "Flat No. 1-D at First Floor, measuring 713 sq.ft.\n"
        "A) Rs. 84.25 | B) Rs. 8.45"
    )
    assert rows[0]["reserve_price"] == 8_425_000
    assert rows[0]["emd"] == 845_000
