"""
Unit & Integration Tests for Canonical Notice Extraction, OCR Artifact Repair,
Deduplication Invariance, Honesty Assessment Invariant, and OOD Property Q&A.
"""

from datetime import date, datetime, timezone

from app.domain.auction_intelligence import (
    AuctionIntelligenceDetails,
    FinancialIntelligence,
    LABEL_FURTHER_INVESTIGATION,
    LABEL_IMPORTANT_RISKS,
    PropertyLegalIntelligence,
    evaluate_auction_assessment,
)
from app.models import Document, DocumentChunk, Evidence, Property, PropertyDocument, User
from app.services.normalization import create_property_key
from app.services.notice_extraction import (
    CanonicalLotExtraction,
    _calculate_evidence_confidence,
    _evaluate_field_level_verification,
    _find_evidence_provenance,
    apply_notice_extraction_to_db,
    extract_canonical_notice,
)
from app.services.pdf import normalize_ocr_artifacts
from app.services.query_understanding import QueryIntent, classify_query


SAMPLE_SHREE_KRIPA_NOTICE = """
punjab national bank
SAM Branch Delhi, 4th Floor, 7 Bhikaji Cama Place, Delhi
E-mail: zs8343@pnb.bank.in
Date 09.11.2026
M/s Shree Kripa Agro (Borrower)
Notice is hereby given... will be sold on 03.12.2026 for recovery of dues Rs. 11,02,27,627.5O0/- (as on date 31.08.2017) Plus further Interest.

SCHEDULE OF THE SECURED ASSETS
1. Equitable mortgage of Commercial office space no. DSM 537 on Fifth Floor having plinth area 75.622 Sq Mtrs and Super Area 116.382 Sq Mtrs in DLF Tower, 15 Shivaji Marg, Delhi along with exclusive right of usage of covered car parking space no PB-3100.
North:- DSM 536, South:- DSM 538, East:- Corridor, West:- Open
Parking Space No. PB-3100: North:- PB: 3101, South:- PB-3099, East:- Driveway, West:- PB-3089
A) 07.09.2017
B) Rs. 11,02,27,627.5O0/- (as on date 31.08.2017)
C) 31.07.2019
D) Physical Possession
A) 2.66 Cr.
B) Cr.
C) 03.12.2026 and 03:50 PM
D) 0.01 Cr.
E) 30.11.2026 04:00 PM to PM
03.12.2026 From 11:00 AM to 04:00 PM
0.266
05:00
As per letter no. SMCA/DSM536-537/09/26 dated 27.09.2026, Total dues against Shop No. DSM 536-537 as on date 26.09.2026 are Rs. 39,11,383.43/-, details are as under:
DLF Home Develop ers Ltd (Building Owning Company) - Rs O/-
DLF Utilities Ltd (Building Maintena nce Agency, upto 31 March 2021) Rs 139.24/-
Shivaji Marg Condomi nium Associati on (Building Maintena nce Agency - w.e.f. 01 April 2021) - Rs 39,11,24
4.19/-

2. Same as Lot No. 1.
Equitable mortgage of Commercial office space no. DSM 536 on Fifth Floor having plinth area 74.622 Sq Mtrs. and Super Area 115.040 Sq Mtrs in DLF Tower, 15 Shivaji Marg, Delhi along with parking space no PB-3088.
North:- Open/Void, South:- DSM 537, East:- Corridor, West:- Open
Parking Space No. PB-3088: North:- PB-3087, South:- PB-3089, East:- PB-3101, West:- Driveway
Same as Lot No. 1.
A) 2.64 Cr.
B) 0.264 Cr.
C) 03.12.2026 and 03:50 PM
E) 30.11.2026 04:00 PM
D) 0.01 Cr
to 05:00 PM
03.12.2026 From 11:00 AM to 04:00 PM
Same as Lot No. 1.

TERMS AND CONDITIONS OF E-AUCTION SALE
The auction sale will be online through e-auction portal https://Baanknet.com.
M/s PSB Alliance Pvt. Ltd. (Helpdesk Number +91 8291220220, Email Id: support.ebkray@psballiance.com).
10 minutes time will be allowed to bidders to quote successive higher bid.
The successful bidder shall have to deposit 25% of the bid amount on the same day or not later than the next working day and the remaining amount shall be paid within 15 days.
Payment will be subject to TDS under Section 194-IA of Income Tax Act 1961.
It is open to the Bank to appoint a representative and make self-bid and participate in the auction.
"""


def test_ocr_artifact_repair():
    raw = "Develop ers Rs O/- Maintena nce Rs 39,11,24\n4.19/- and 11,02,27,627.5O0/-"
    fixed = normalize_ocr_artifacts(raw)
    assert "Developers" in fixed
    assert "Maintenance" in fixed
    assert "Rs 0/-" in fixed
    assert "39,11,244.19/-" in fixed
    assert "11,02,27,627.50/-" in fixed


def test_canonical_notice_extraction_full_schedule_and_inheritance():
    ext = extract_canonical_notice(SAMPLE_SHREE_KRIPA_NOTICE, document_id=1103)
    assert ext.notice_date == "09.11.2026"
    assert ext.borrower_name == "M/s Shree Kripa Agro"
    assert ext.contact_email == "zs8343@pnb.bank.in"
    assert ext.auction_platform == "https://Baanknet.com"
    assert ext.service_provider_helpdesk == "+91 8291220220"
    assert len(ext.payment_terms) >= 4
    assert len(ext.lots) == 2

    lot1, lot2 = ext.lots[0], ext.lots[1]
    assert lot1.unit_identifier == "DSM 537"
    assert lot1.plinth_area_sqm == 75.622
    assert lot1.plinth_area_sqft == 814
    assert lot1.super_area_sqm == 116.382
    assert lot1.super_area_sqft == 1253
    assert lot1.primary_area_sqft == 1253
    assert lot1.primary_area_basis == "super_area"
    assert lot1.reserve_price == 26_600_000.0
    assert lot1.emd == 2_660_000.0
    assert lot1.bid_increment == 100_000.0
    assert lot1.auction_start == datetime(2026, 12, 3, 11, 0)
    assert lot1.auction_end == datetime(2026, 12, 3, 16, 0)
    assert lot1.emd_deadline == datetime(2026, 12, 3, 15, 50)
    assert lot1.inspection_start == datetime(2026, 11, 30, 16, 0)
    assert lot1.inspection_end == datetime(2026, 11, 30, 17, 0)
    assert lot1.borrower_recovery_debt == 110_227_627.5
    assert lot1.total_disclosed_encumbrance_amount == 3_911_383.43
    assert len(lot1.known_encumbrances) == 2

    # Lot 2 cross-row "Same as Lot No. 1." inheritance
    assert lot2.unit_identifier == "DSM 536"
    assert lot2.super_area_sqft == 1238
    assert lot2.reserve_price == 26_400_000.0
    assert lot2.emd == 2_640_000.0
    assert lot2.inspection_start == datetime(2026, 11, 30, 16, 0)
    assert lot2.inspection_end == datetime(2026, 11, 30, 17, 0)
    assert lot2.borrower_recovery_debt == 110_227_627.5
    assert lot2.total_disclosed_encumbrance_amount == 3_911_383.43
    assert all(e.shared_across_lots for e in lot2.known_encumbrances)


def test_deduplication_key_invariant_to_plinth_vs_super_area():
    k_super = create_property_key("Commercial office space DSM 537, DLF Tower", 1253, "Commercial Property", "DSM-537")
    k_plinth = create_property_key("Commercial office space DSM 537, DLF Tower", 814, "Commercial Property", "DSM-537")
    assert k_super == k_plinth


def test_honesty_assessment_invariant():
    # Unverified extraction must NEVER be labeled "No major concerns identified"
    fin_unverified = FinancialIntelligence(
        reserve_price=26_600_000.0,
        emd=2_660_000.0,
        emd_percentage=10.0,
        property_area=1253.0,
        extraction_verified=False,
    )
    auc = AuctionIntelligenceDetails(
        auction_date=date(2026, 12, 3),
        emd_deadline=datetime(2026, 12, 3, 15, 50),
        inspection_window="30-Nov-2026 04:00 PM to 05:00 PM",
    )
    leg_clean = PropertyLegalIntelligence(possession_type="physical")
    res_unverified = evaluate_auction_assessment(fin_unverified, auc, leg_clean)
    assert res_unverified.assessment_label == LABEL_FURTHER_INVESTIGATION

    # Disclosed Rule 8(6) encumbrances MUST be labeled "Important risks identified"
    fin_verified = FinancialIntelligence(
        reserve_price=26_600_000.0,
        emd=2_660_000.0,
        emd_percentage=10.0,
        property_area=1253.0,
        extraction_verified=True,
    )
    leg_enc = PropertyLegalIntelligence(
        possession_type="physical",
        disclosed_encumbrances=["Shivaji Marg Condominium Association: ₹3,911,244.19"],
    )
    res_enc = evaluate_auction_assessment(fin_verified, auc, leg_enc)
    assert res_enc.assessment_label == LABEL_IMPORTANT_RISKS


def test_ood_chatbot_routing_fixes_all_four_real_failures():
    # 1. "is this a commercial proerty or residential one" must NOT hijack to inventory_discovery or drop property_id
    r1 = classify_query("is this a commercial proerty or residential one", property_id=1168)
    assert r1.intent == QueryIntent.PROPERTY_QA
    assert r1.property_id == 1168

    # 2. Plinth vs super area math must NOT hijack to valuation_explanation
    r2 = classify_query(
        "what does plinth area mean the sale notice mentions it and super area is 115.040 sq mtrs which one is used in the property area field which is in sq ft and if super area is used then how is it 1253 sq ft",
        property_id=1168,
    )
    assert r2.intent == QueryIntent.PROPERTY_QA
    assert r2.property_id == 1168

    # 3. Typo "what does pleated area mean here" must NOT default to SARFAESI Act Overview
    r3 = classify_query("what does pleated area mean here", property_id=1168)
    assert r3.intent == QueryIntent.PROPERTY_QA
    assert r3.property_id == 1168
    assert r3.intent != QueryIntent.TERMINOLOGY

    # 4. "is lot 1168 a commercial property?" must NOT hijack to property_liens_inquiry
    r4 = classify_query("is lot 1168 a commercial property?", property_id=1168)
    assert r4.intent == QueryIntent.PROPERTY_QA
    assert r4.property_id == 1168


def test_evidence_provenance_and_confidence_calibration(db):
    # Setup a sample Document and DocumentChunks on different pages
    now = datetime.now(timezone.utc)
    doc = Document(
        source_name="PNB SAM Branch",
        source_url="https://bank.example/notice-dlf.pdf",
        document_type="auction_notice",
        extracted_text="Full text",
        first_seen_at=now,
        last_seen_at=now,
    )
    db.add(doc)
    db.flush()

    chunk_p1 = DocumentChunk(
        document_id=doc.id,
        chunk_index=0,
        page_number=1,
        text="Commercial office space DSM 537 in DLF Tower. Reserve Price is Rs. 2.66 Cr.",
    )
    chunk_p2 = DocumentChunk(
        document_id=doc.id,
        chunk_index=1,
        page_number=2,
        text="EMD amount is 0.266 Cr. E-auction date 03.12.2026 From 11:00 AM to 04:00 PM.",
    )
    db.add_all([chunk_p1, chunk_p2])
    db.flush()

    # 1. Page provenance lookup:
    # Text on page 1 returns page 1 and the chunk snippet
    p_no, c_id, snippet = _find_evidence_provenance(
        db, doc.id, supporting_span="Reserve Price is Rs. 2.66 Cr.", candidate_needles=["2.66 Cr"]
    )
    assert p_no == 1
    assert c_id == chunk_p1.id
    assert "Reserve Price is Rs. 2.66 Cr" in snippet

    # Text on page 2 returns page 2
    p_no2, c_id2, snippet2 = _find_evidence_provenance(
        db, doc.id, supporting_span="03.12.2026 From 11:00 AM to 04:00 PM", candidate_needles=["03.12.2026"]
    )
    assert p_no2 == 2
    assert c_id2 == chunk_p2.id

    # Missing text must return None, None, NOT page 1!
    p_none, c_none, snip_missing = _find_evidence_provenance(
        db, doc.id, supporting_span="Nonexistent boundary information", candidate_needles=["999,999,999"]
    )
    assert p_none is None
    assert c_none is None
    assert snip_missing == "Nonexistent boundary information"

    # 2. Confidence Calibration:
    sample_lot = CanonicalLotExtraction(
        lot_number=1,
        property_name="Commercial office space DSM 537",
        reserve_price=26_600_000.0,
        emd=2_660_000.0,
        bid_increment=100_000.0,
        primary_area_sqft=1253.0,
        auction_start=datetime(2026, 12, 3, 11, 0),
        auction_end=datetime(2026, 12, 3, 16, 0),
        emd_deadline=datetime(2026, 12, 3, 15, 50),
    )

    # When page is None, confidence must be capped at 0.45
    conf_unprovenanced = _calculate_evidence_confidence("reserve_price", None, sample_lot)
    assert conf_unprovenanced <= 0.45

    # Calibrated scores when provenanced (NEVER a universal 0.95)
    conf_rp = _calculate_evidence_confidence("reserve_price", 1, sample_lot)
    assert conf_rp == 0.92  # 10% EMD confirmed
    assert conf_rp != 0.95

    conf_emd = _calculate_evidence_confidence("emd", 2, sample_lot)
    assert conf_emd == 0.92
    assert conf_emd != 0.95

    conf_area = _calculate_evidence_confidence("super_area", 1, sample_lot)
    assert conf_area == 0.90
    assert conf_area != 0.95

    conf_auc = _calculate_evidence_confidence("auction_window", 2, sample_lot)
    assert conf_auc == 0.90
    assert conf_auc != 0.95

    # 3. Field-level verification:
    valid_ev_rows = [
        Evidence(field="reserve_price", page_number=1),
        Evidence(field="emd", page_number=2),
        Evidence(field="super_area", page_number=1),
        Evidence(field="auction_window", page_number=2),
        Evidence(field="emd_deadline", page_number=2),
    ]
    verified, errors = _evaluate_field_level_verification(sample_lot, valid_ev_rows)
    assert verified is True
    assert errors == []

    # If reserve_price lacks page provenance:
    unprov_ev_rows = [
        Evidence(field="reserve_price", page_number=None),
        Evidence(field="emd", page_number=2),
        Evidence(field="super_area", page_number=1),
        Evidence(field="auction_window", page_number=2),
    ]
    v_fail, v_err = _evaluate_field_level_verification(sample_lot, unprov_ev_rows)
    assert v_fail is False
    assert "reserve_price_unprovenanced" in v_err

    # If EMD ratio is abnormal (e.g. 50%):
    bad_lot = sample_lot.model_copy(update={"emd": 13_300_000.0})
    v_bad_ratio, v_err_ratio = _evaluate_field_level_verification(bad_lot, valid_ev_rows)
    assert v_bad_ratio is False
    assert any("emd_ratio_abnormal" in e for e in v_err_ratio)


def test_apply_notice_extraction_provenance_end_to_end(db):
    now = datetime.now(timezone.utc)
    user = User(email="investor@example.com", password_hash="test-hash", role="user")
    db.add(user)
    db.flush()

    prop = Property(
        user_id=user.id,
        address="Commercial office space no. DSM 537, DLF Tower, New Delhi",
        city="New Delhi",
        state="Delhi",
        reserve_price=26_600_000.0,
        property_key="pnb:dsm_537",
        extra_data={},
    )
    db.add(prop)
    db.flush()

    # Create document containing SAMPLE_SHREE_KRIPA_NOTICE chunked across 2 pages
    p1_text = SAMPLE_SHREE_KRIPA_NOTICE[:len(SAMPLE_SHREE_KRIPA_NOTICE) // 2]
    p2_text = SAMPLE_SHREE_KRIPA_NOTICE[len(SAMPLE_SHREE_KRIPA_NOTICE) // 2:]

    doc = Document(
        source_name="PNB Notice",
        source_url="https://pnb.example/shree-kripa.pdf",
        document_type="auction_notice",
        extracted_text=SAMPLE_SHREE_KRIPA_NOTICE,
        first_seen_at=now,
        last_seen_at=now,
    )
    db.add(doc)
    db.flush()

    chunk1 = DocumentChunk(document_id=doc.id, chunk_index=0, page_number=1, text=p1_text)
    chunk2 = DocumentChunk(document_id=doc.id, chunk_index=1, page_number=2, text=p2_text)
    db.add_all([chunk1, chunk2])
    db.add(PropertyDocument(property_id=prop.id, document_id=doc.id, relationship_type="auction_notice"))
    db.flush()

    # Apply extraction
    res = apply_notice_extraction_to_db(db, doc, property_ids=[prop.id])
    assert res["updated_properties"] >= 1
    assert res["evidence_rows"] > 0

    evidence_rows = db.query(Evidence).filter(
        Evidence.property_id == prop.id,
        Evidence.document_id == doc.id,
    ).all()
    assert len(evidence_rows) > 0

    # Strict invariant assertions:
    for ev in evidence_rows:
        # 1. No synthetic "Extracted from" strings
        assert not (ev.source_text or "").startswith("Extracted from "), (
            f"Field {ev.field} has synthetic source_text: {ev.source_text}"
        )
        # 2. No universal 0.95 confidence
        assert ev.confidence != 0.95, f"Field {ev.field} has uncalibrated 0.95 confidence"
        # 3. If provenanced, page number is 1 or 2
        if ev.page_number is not None:
            assert ev.page_number in (1, 2)
            assert ev.confidence > 0.45
        else:
            # If unprovenanced, confidence must be penalized
            assert ev.confidence <= 0.45

    # Verify extraction verification status on Property
    assert prop.extra_data.get("extraction_verified") is True
    assert "verification_errors" not in prop.extra_data

    # Test unprovenanced failure mode:
    # Property linked to a notice whose chunks cannot be found/are missing
    prop_unprov = Property(
        user_id=user.id,
        address="Commercial office space no. DSM 537, DLF Tower, New Delhi",
        city="New Delhi",
        state="Delhi",
        reserve_price=26_600_000.0,
        property_key="pnb:dsm_537_unprov",
        extra_data={},
    )
    db.add(prop_unprov)
    db.flush()

    doc_empty_chunks = Document(
        source_name="PNB Corrupted Notice",
        source_url="https://pnb.example/shree-kripa-corrupted.pdf",
        document_type="auction_notice",
        extracted_text=SAMPLE_SHREE_KRIPA_NOTICE,
        first_seen_at=now,
        last_seen_at=now,
    )
    db.add(doc_empty_chunks)
    db.flush()
    # Note: no DocumentChunks added for this document!
    db.add(PropertyDocument(property_id=prop_unprov.id, document_id=doc_empty_chunks.id, relationship_type="auction_notice"))
    db.flush()

    res_unprov = apply_notice_extraction_to_db(db, doc_empty_chunks, property_ids=[prop_unprov.id])
    assert res_unprov["updated_properties"] >= 1

    ev_unprov_rows = db.query(Evidence).filter(
        Evidence.property_id == prop_unprov.id,
        Evidence.document_id == doc_empty_chunks.id,
    ).all()
    assert len(ev_unprov_rows) > 0
    for ev in ev_unprov_rows:
        assert ev.page_number is None
        assert ev.confidence <= 0.45

    assert prop_unprov.extra_data.get("extraction_verified") is False
    v_errors = prop_unprov.extra_data.get("verification_errors", [])
    assert "reserve_price_unprovenanced" in v_errors
    assert "emd_unprovenanced" in v_errors


def test_partially_extracted_multi_lot_notice_does_not_contaminate_other_properties(db):
    """
    Regression test: When a multi-lot document is linked to multiple properties,
    if OCR/parsing only extracts Lot 1, Lot 1's details must NEVER contaminate Property 2.
    """
    now = datetime.now(timezone.utc)
    user = User(email="cross-contam-test@example.com", password_hash="test-hash", role="user")
    db.add(user)
    db.flush()

    prop_a = Property(
        user_id=user.id,
        address="Commercial office space no. DSM 537, 5th Floor, DLF Tower, New Delhi",
        city="New Delhi",
        state="Delhi",
        reserve_price=26_600_000.0,
        property_key="pnb:dsm_537",
        extra_data={"unit_identifier": "DSM 537"},
    )
    prop_b = Property(
        user_id=user.id,
        address="Commercial office space no. DSM 536, 5th Floor, DLF Tower, New Delhi",
        city="New Delhi",
        state="Delhi",
        reserve_price=26_400_000.0,
        property_key="pnb:dsm_536",
        extra_data={"unit_identifier": "DSM 536"},
    )
    db.add_all([prop_a, prop_b])
    db.flush()

    # Document text contains ONLY Lot 1 (DSM 537). Lot 2 was missed by OCR/parsing.
    partial_notice_text = """
    punjab national bank SAM Branch Delhi
    Date 09.11.2026
    SCHEDULE OF THE SECURED ASSETS
    1. Equitable mortgage of Commercial office space no. DSM 537 on Fifth Floor having plinth area 75.622 Sq Mtrs and Super Area 116.382 Sq Mtrs in DLF Tower, 15 Shivaji Marg, Delhi.
    North:- DSM 536, South:- DSM 538, East:- Corridor, West:- Open
    A) 2.66 Cr.
    B) 0.266 Cr.
    C) 03.12.2026 and 03:50 PM
    03.12.2026 From 11:00 AM to 04:00 PM
    """
    doc = Document(
        source_name="PNB SAM Branch",
        source_url="https://pnb.example/partial-multi-lot.pdf",
        document_type="auction_notice",
        extracted_text=partial_notice_text,
        first_seen_at=now,
        last_seen_at=now,
    )
    db.add(doc)
    db.flush()

    chunk = DocumentChunk(
        document_id=doc.id,
        chunk_index=0,
        page_number=1,
        text=partial_notice_text,
    )
    db.add(chunk)
    db.add_all([
        PropertyDocument(property_id=prop_a.id, document_id=doc.id, relationship_type="auction_notice"),
        PropertyDocument(property_id=prop_b.id, document_id=doc.id, relationship_type="auction_notice"),
    ])
    db.flush()

    # Apply extraction to the document (which is linked to both properties)
    res = apply_notice_extraction_to_db(db, doc)
    # Only Property A should be updated! Property B must NOT be updated or contaminated!
    assert res["updated_properties"] == 1

    db.expire_all()
    reloaded_a = db.query(Property).filter(Property.id == prop_a.id).first()
    reloaded_b = db.query(Property).filter(Property.id == prop_b.id).first()

    # Property A matched Lot 1
    assert reloaded_a.reserve_price == 26_600_000.0
    assert reloaded_a.area_sqft == 1253
    evidence_a = db.query(Evidence).filter(Evidence.property_id == prop_a.id).all()
    assert len(evidence_a) > 0

    # Property B must NOT be contaminated with Lot 1!
    assert reloaded_b.reserve_price == 26_400_000.0  # Retains original 2.64 Cr, not overwritten with 2.66 Cr!
    evidence_b = db.query(Evidence).filter(Evidence.property_id == prop_b.id).all()
    assert len(evidence_b) == 0  # No evidence from Lot 1 attached to Property B!
    assert reloaded_b.extra_data.get("unit_identifier") == "DSM 536"  # Not changed to DSM 537!


def test_independent_relationship_establishes_lot_matching(db):
    """
    When multiple properties are linked to a single extracted lot, if PropertyDocument relationship_type
    or property metadata independently establishes the lot number, matching is permitted for that property and refused for others.
    """
    now = datetime.now(timezone.utc)
    user = User(email="indep-rel-test@example.com", password_hash="test-hash", role="user")
    db.add(user)
    db.flush()

    prop_c = Property(
        user_id=user.id,
        address="Generic Property Title Without Explicit Unit, Okhla",
        city="New Delhi",
        reserve_price=10_000_000.0,
        property_key="pnb:okhla_1",
        extra_data={"lot_number": 1},
    )
    prop_d = Property(
        user_id=user.id,
        address="Another Generic Title Without Unit, Okhla",
        city="New Delhi",
        reserve_price=20_000_000.0,
        property_key="pnb:okhla_2",
        extra_data={"lot_number": 2},
    )
    db.add_all([prop_c, prop_d])
    db.flush()

    single_lot_text = """
    punjab national bank SAM Branch
    SCHEDULE OF THE SECURED ASSETS
    1. Equitable mortgage of Commercial office space no. DSM 101 on First Floor having plinth area 100 Sq Mtrs and Super Area 150 Sq Mtrs.
    A) 1.50 Cr.
    B) 0.15 Cr.
    03.12.2026 From 11:00 AM to 04:00 PM
    """
    doc = Document(
        source_name="PNB Okhla",
        source_url="https://pnb.example/okhla.pdf",
        document_type="auction_notice",
        extracted_text=single_lot_text,
        first_seen_at=now,
        last_seen_at=now,
    )
    db.add(doc)
    db.flush()

    chunk = DocumentChunk(document_id=doc.id, chunk_index=0, page_number=1, text=single_lot_text)
    db.add(chunk)
    # Property C independently establishes it refers to Lot 1 via relationship_type
    db.add(PropertyDocument(property_id=prop_c.id, document_id=doc.id, relationship_type="auction_notice_lot_1"))
    # Property D independently establishes it refers to Lot 2
    db.add(PropertyDocument(property_id=prop_d.id, document_id=doc.id, relationship_type="auction_notice_lot_2"))
    db.flush()

    res = apply_notice_extraction_to_db(db, doc)
    assert res["updated_properties"] == 1

    db.expire_all()
    reloaded_c = db.query(Property).filter(Property.id == prop_c.id).first()
    reloaded_d = db.query(Property).filter(Property.id == prop_d.id).first()

    assert reloaded_c.reserve_price == 15_000_000.0  # Updated to 1.5 Cr
    assert reloaded_d.reserve_price == 20_000_000.0  # Unchanged! NOT contaminated!


def test_single_property_notice_permits_single_lot_fallback(db):
    """
    When a notice is linked to only one single property, single-lot fallback is permitted
    even if the address formatting is generic.
    """
    now = datetime.now(timezone.utc)
    user = User(email="single-prop-fallback@example.com", password_hash="test-hash", role="user")
    db.add(user)
    db.flush()

    prop_lone = Property(
        user_id=user.id,
        address="Commercial unit in Greater Noida West",
        city="Greater Noida",
        reserve_price=5_000_000.0,
        property_key="pnb:lone_1",
    )
    db.add(prop_lone)
    db.flush()

    single_notice_text = """
    punjab national bank SAM Branch
    SCHEDULE OF THE SECURED ASSETS
    1. Equitable mortgage of Commercial office space no. GN 404 having plinth area 50 Sq Mtrs and Super Area 75 Sq Mtrs.
    A) 5.50 Cr.
    B) 0.55 Cr.
    03.12.2026 From 11:00 AM to 04:00 PM
    """
    doc = Document(
        source_name="PNB Noida",
        source_url="https://pnb.example/noida-lone.pdf",
        document_type="auction_notice",
        extracted_text=single_notice_text,
        first_seen_at=now,
        last_seen_at=now,
    )
    db.add(doc)
    db.flush()

    chunk = DocumentChunk(document_id=doc.id, chunk_index=0, page_number=1, text=single_notice_text)
    db.add(chunk)
    # Linked to ONLY prop_lone!
    db.add(PropertyDocument(property_id=prop_lone.id, document_id=doc.id, relationship_type="auction_notice"))
    db.flush()

    res = apply_notice_extraction_to_db(db, doc)
    # Since prop_lone is the only property linked to this document, fallback is allowed
    assert res["updated_properties"] == 1

    db.expire_all()
    reloaded_lone = db.query(Property).filter(Property.id == prop_lone.id).first()
    assert reloaded_lone.reserve_price == 55_000_000.0  # Updated to 5.5 Cr




