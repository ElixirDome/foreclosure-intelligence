import pytest
from app.services.pnb_extraction import (
    _parse_price,
    _parse_emd,
    _extract_address,
    extract_location,
    extract_pnb_properties,
)

SAMPLE_PNB_NOTICE_TEXT = """
PUNJAB NATIONAL BANK
SAM Branch Delhi, 4th Floor, 7 Bhikaji Cama Place, Delhi

M/s Shree Kripa Agro (Borrower)
536, DLF Tower, Shivaji Marg, Moti Nagar, New Delhi — 110015
Also at: Flat No 1101, Tower 27, Lotus Panache, Sector 110, Noida, Uttar Pradesh - 201304

Sh. Rahul Garg s/o Sh. Shyam Garg [Proprietor, Mortgagor and Legal Heir of Late Sh. Shyam Garg (Guarantor)]
C-2, C-5, Parsanna Apartment, Bhama Shah Marg, New Delhi — 110009
Also at: Flat No. C-2, Plot No. C-5, Prasanna Apartment, Near Nanak Piao Gurudwara, Bhamashah Marg, Delhi — 110009

SCHEDULE OF THE SECURED ASSETS

Lot. No. 1.
Equitable mortgage of Commercial office space no. DSM 537 on Fifth Floor having plinth area 75.622 Sq Mtrs and Super Area 116.382 Sq Mtrs in the multi-storeyed Building known as DLF Tower, Shivaji Marg, constructed on the said portion of land being part of the said land situated at 15, Shivaji Marg, Nazafgarh Road, Delhi along with exclusive right of usage of covered car parking space no PB-3100.
A) Date of Demand Notice: 07.09.2017
B) Outstanding dues: Rs. 11,02,27,627.50
C) Possession Date: 31.07.2019
D) Physical Possession

Reserve Price & EMD:
A) 2.66 Cr.
B) 0.266 Cr.
C) 03.12.2026 and 03:50 PM

Lot. No. 2.
Equitable mortgage of Commercial office space no. DSM 536 on Fifth Floor having plinth area 74.622 Sq Mtrs. and Super Area 115.040 Sq Mtrs in the multi-storeyed Building known as DLF Tower Shivaji Marg, constructed on the said portion of land being part of the said land situated at 15, Shivaji Marg Nazafgarh Road, Delhi along with exclusive right of usage of covered car parking space no PB-3088.
Same as Lot No. 1.
A) 2.64 Cr.
B) 0.264 Cr.
C) 03.12.2026 and 03:50 PM
"""

def test_pnb_date_rejection_in_price_parser():
    # Demand notice date must never be parsed as price 7.09
    date_snippet = "A) Date of Demand Notice: 07.09.2017"
    assert _parse_price(date_snippet) is None

    # Table price in crores
    price_snippet = "A) 2.66 Cr."
    assert _parse_price(price_snippet) == 26600000.0


def test_pnb_crore_and_lakh_parsing():
    assert _parse_price("Reserve Price: Rs. 2.66 Cr.") == 26600000.0
    assert _parse_price("Reserve Price: Rs. 45.50 Lakh") == 4550000.0
    assert _parse_emd("EMD: 0.266 Cr.", reserve_price=26600000.0) == 2660000.0
    assert _parse_emd("B) 0.264 Cr.", reserve_price=26400000.0) == 2640000.0


def test_extract_pnb_properties_preserves_distinct_commercial_units():
    properties = extract_pnb_properties(SAMPLE_PNB_NOTICE_TEXT)
    assert len(properties) == 2

    # Lot 1 (DSM 537)
    p1 = properties[0]
    assert "537" in p1["address"]
    assert p1["reserve_price"] == 26600000.0
    assert p1["emd"] == 2660000.0
    assert p1["property_type"] == "Commercial Property"
    assert p1["possession_type"] == "Physical"
    assert p1["city"] == "Delhi"

    # Lot 2 (DSM 536)
    p2 = properties[1]
    assert "536" in p2["address"]
    assert p2["reserve_price"] == 26400000.0
    assert p2["emd"] == 2640000.0
    assert p2["property_type"] == "Commercial Property"
    assert p2["possession_type"] == "Physical"
    assert p2["city"] == "Delhi"


def test_extract_location_for_delhi_ut():
    city, locality = extract_location("15 Shivaji Marg, Nazafgarh Road, Delhi")
    assert city == "Delhi"
    assert "Nazafgarh" in locality

def test_boundary_flat_and_bundled_garage_are_not_independent_assets():
    notice = (
        "SCHEDULE OF THE SECURED ASSETS\n"
        "Property-2: Schedule-A: Undivided share of land.\n"
        "Schedule-B: Residential flat bearing Flat No. 1-B at First Floor, "
        "measuring 835 sq.ft including super built area.\n"
        "Boundary as per deed: North-Common passage, West-Flat No. 1 C\n"
        "Schedule-C: One Covered Garage measuring 135 Sq Ft on the North-East side "
        "of the Ground Floor (Garage No. 1)."
    )
    properties = extract_pnb_properties(notice)
    assert len(properties) == 1
    assert "1-B" in properties[0]["address"]
    assert properties[0]["area_sqft"] == 835
