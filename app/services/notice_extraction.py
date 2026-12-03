"""
Canonical Schema-Enforced SARFAESI Auction Notice Extraction Service.

Extracts structured financial, timeline, area, legal, encumbrance, and contact
particulars from Indian bank SARFAESI notices (including multi-lot tables with
cross-row 'Same as Lot No. 1' inheritance), validates extracted values against
deterministic business invariants, and persists field-level Evidence provenance.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import Document, DocumentChunk, Evidence, Property, PropertyDocument
from app.services.listing_sources import is_banknet_snapshot
from app.services.pdf import normalize_ocr_artifacts

logger = logging.getLogger(__name__)

SQM_TO_SQFT = 10.7639


class EncumbranceItem(BaseModel):
    creditor: str
    amount: float | None = None
    amount_display: str
    as_of_date: str | None = None
    reference_no: str | None = None
    shared_across_lots: bool = False
    raw_text: str | None = None


class CanonicalLotExtraction(BaseModel):
    lot_no: int = 1
    unit_identifier: str | None = None
    address: str | None = None

    @property
    def lot_number(self) -> int:
        return self.lot_no
    property_type: str | None = None
    property_sub_type: str | None = None
    parking_space: str | None = None

    # Area transparency (metric + imperial + basis)
    plinth_area_sqm: float | None = None
    plinth_area_sqft: int | None = None
    carpet_area_sqm: float | None = None
    carpet_area_sqft: int | None = None
    super_area_sqm: float | None = None
    super_area_sqft: int | None = None
    primary_area_sqft: int | None = None
    primary_area_basis: str | None = None  # "super_area" | "plinth_area" | "carpet_area"

    # Boundaries
    boundaries: str | None = None

    # Financial particulars (strictly separating Sec 13(2) debt from Rule 8(6) encumbrances)
    reserve_price: float | None = None
    emd: float | None = None
    bid_increment: float | None = None
    borrower_recovery_debt: float | None = None
    borrower_recovery_debt_display: str | None = None
    borrower_debt_as_of: str | None = None
    sec13_2_date: str | None = None
    sec13_4_date: str | None = None
    possession_type: str | None = None

    # Operational timelines
    auction_date: date | None = None
    auction_start: datetime | None = None
    auction_end: datetime | None = None
    emd_deadline: datetime | None = None
    inspection_start: datetime | None = None
    inspection_end: datetime | None = None

    # Disclosed Rule 8(6) third-party encumbrances
    known_encumbrances: list[EncumbranceItem] = Field(default_factory=list)
    total_disclosed_encumbrance_amount: float | None = None

    # Provenance & validation warnings
    validation_notes: list[str] = Field(default_factory=list)
    source_page: int | None = None
    supporting_spans: dict[str, str] = Field(default_factory=dict)


class CanonicalNoticeExtraction(BaseModel):
    document_id: int | None = None
    notice_date: str | None = None
    auction_ref: str | None = None
    borrower_name: str | None = None
    bank_name: str | None = None
    branch_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    auction_platform: str | None = None
    service_provider_name: str | None = None
    service_provider_helpdesk: str | None = None
    service_provider_email: str | None = None
    payment_terms: list[str] = Field(default_factory=list)
    lots: list[CanonicalLotExtraction] = Field(default_factory=list)


def _parse_dmy_date(date_str: str) -> date | None:
    if not date_str:
        return None
    norm = date_str.strip().replace("/", ".").replace("-", ".")
    for fmt in ("%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(norm, fmt).date()
        except ValueError:
            continue
    return None


def _parse_dmy_time(d: date | None, time_str: str | None) -> datetime | None:
    if not d or not time_str:
        return None
    t_clean = re.sub(r"\s+", " ", time_str.strip().upper())
    t_clean = t_clean.replace(".", ":")
    for fmt in ("%I:%M %p", "%I %p", "%H:%M"):
        try:
            t_val = datetime.strptime(t_clean, fmt).time()
            return datetime.combine(d, t_val)
        except ValueError:
            continue
    return None


def _parse_inr_amount(num_str: str, is_crore: bool = False, is_lakh: bool = False) -> float | None:
    try:
        val = float(num_str.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None
    if is_crore:
        return round(val * 10_000_000, 2)
    if is_lakh:
        return round(val * 100_000, 2)
    return round(val, 2)


def _extract_notice_metadata(text: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}

    # Notice date
    m_date = re.search(r"\bDate\s*[:\-]?\s*(\d{2}[./-]\d{2}[./-]\d{4})", text, re.IGNORECASE)
    if m_date:
        meta["notice_date"] = m_date.group(1)

    # Auction ref
    m_ref = re.search(r"Auction\s+Ref\s+No\.?\s*[:\-]?\s*([^\n]{3,80})", text, re.IGNORECASE)
    if m_ref:
        meta["auction_ref"] = m_ref.group(1).strip()

    # Borrower
    m_bor = re.search(r"(M/s\.?\s+[^\n(]{3,80}?)\s*\(Borrower\)", text, re.IGNORECASE)
    if m_bor:
        meta["borrower_name"] = re.sub(r"\s+", " ", m_bor.group(1)).strip()

    # Bank & Branch
    if re.search(r"punjab\s+national\s+bank|\bpnb\b", text, re.IGNORECASE):
        meta["bank_name"] = "Punjab National Bank"
    elif re.search(r"state\s+bank\s+of\s+india|\bsbi\b", text, re.IGNORECASE):
        meta["bank_name"] = "State Bank of India"

    m_branch = re.search(r"(SAM\s+Branch\s+[^\n]{3,90}|ARMB\s*[-:]?\s*[^\n]{3,70})", text, re.IGNORECASE)
    if m_branch:
        meta["branch_name"] = re.sub(r"\s+", " ", m_branch.group(1)).strip(" \"'")

    # Bank contact email (prefer bank domain over service provider support email)
    emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    bank_email = next((e for e in emails if "psballiance" not in e.lower() and "support" not in e.lower()), None)
    sp_email = next((e for e in emails if "psballiance" in e.lower() or "support" in e.lower()), None)
    if bank_email:
        meta["contact_email"] = bank_email
    if sp_email:
        meta["service_provider_email"] = sp_email

    # Auction platform & service provider
    if re.search(r"baanknet\.com", text, re.IGNORECASE):
        meta["auction_platform"] = "https://Baanknet.com"
    elif re.search(r"ibapi\.in", text, re.IGNORECASE):
        meta["auction_platform"] = "https://ibapi.in"
    elif re.search(r"bankeauctions\.com", text, re.IGNORECASE):
        meta["auction_platform"] = "https://bankeauctions.com"

    m_sp = re.search(r"(M/s\.?\s+PSB\s+Alliance\s+Pvt\.?\s+Ltd\.?)", text, re.IGNORECASE)
    if m_sp:
        meta["service_provider_name"] = re.sub(r"\s+", " ", m_sp.group(1)).strip()

    m_help = re.search(r"Helpdesk\s+Number\s*[:\-]?\s*(\+?[\d\s\-]{10,16})", text, re.IGNORECASE)
    if m_help:
        meta["service_provider_helpdesk"] = re.sub(r"\s+", " ", m_help.group(1)).strip()

    # Phone number (non-helpdesk)
    phones = re.findall(r"(?:\+91[\s\-]?)?([6-9]\d{9})\b", text)
    helpdesk_digits = re.sub(r"\D", "", meta.get("service_provider_helpdesk") or "")
    bank_phone = next((p for p in phones if p not in helpdesk_digits), None)
    if bank_phone:
        meta["contact_phone"] = bank_phone

    # Extract actual payment & legal terms from Terms & Conditions section
    terms: list[str] = []
    flat = re.sub(r"\s+", " ", text)
    if re.search(r"10\s+minutes\s+time\s+will\s+be\s+allowed", flat, re.IGNORECASE):
        terms.append("Auto-extension: 10 minutes per successive higher bid during inter-se bidding.")
    if re.search(r"25%.*same\s+day\s+or\s+not\s+later\s+than\s+the\s+next\s+working\s+day", flat, re.IGNORECASE):
        terms.append("25% of bid amount (inclusive of EMD) payable on auction day or next working day.")
    if re.search(r"remaining\s+amount\s+shall\s+be\s+paid\s+within\s+15\s+days", flat, re.IGNORECASE):
        terms.append("Balance 75% payable within 15 days of confirmation of sale (forfeiture on default).")
    if re.search(r"TDS\s+under\s+Section\s+194[\s-]*1?I?A", flat, re.IGNORECASE):
        terms.append("TDS under Section 194-IA of Income Tax Act, 1961 applicable on final 75% deposit.")
    if re.search(r"make\s+self[\s-]*bid\s+and\s+participate", flat, re.IGNORECASE):
        terms.append("Bank reserves right to appoint a representative and participate via self-bid.")
    meta["payment_terms"] = terms

    return meta


def _extract_encumbrances_from_text(text: str) -> tuple[list[EncumbranceItem], float | None]:
    """Extract Rule 8(6) third-party encumbrances & itemized condominium/maintenance dues."""
    items: list[EncumbranceItem] = []
    total_amt: float | None = None

    clean_text = normalize_ocr_artifacts(text)
    flat = re.sub(r"\s+", " ", clean_text)

    # Anchor encumbrance parsing to the encumbrance letter block (not borrower Sec 13(2) debt)
    enc_anchor = re.search(r"As\s+per\s+letter\s+no\.?|Total\s+dues\s+against", flat, re.IGNORECASE)
    enc_slice = flat[enc_anchor.start():] if enc_anchor else flat

    ref_no = None
    m_ref = re.search(r"letter\s+no\.?\s*([A-Za-z0-9/\-\s]{4,40}?)(?=\s+dated\b)", enc_slice, re.IGNORECASE)
    if m_ref:
        ref_no = re.sub(r"\s+", "", m_ref.group(1)).strip(" ,.")

    as_of = None
    m_asof = re.search(r"as\s+on\s+date\s*(\d{2}[./-]\d{2}[./-]\d{4})", enc_slice, re.IGNORECASE)
    if m_asof:
        as_of = m_asof.group(1)

    shared = bool(re.search(r"DSM\s*536\s*[-–/]\s*537|Shop\s+No\.?\s*[A-Za-z0-9]+\s*[-–/]\s*\d+", enc_slice, re.IGNORECASE))

    m_total = re.search(
        r"Total\s+dues\s+against.{0,120}?(?:Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)/?-?",
        enc_slice,
        re.IGNORECASE,
    )
    if m_total:
        total_amt = _parse_inr_amount(m_total.group(1))

    # Itemized creditors (handles page breaks between creditor name and amount)
    item_patterns = [
        (
            "DLF Home Developers Ltd (Building Owning Company)",
            r"DLF\s+Home\s+Developers\s+Ltd.{0,80}?(?:Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)/?-?",
        ),
        (
            "DLF Utilities Ltd (Maintenance Agency up to 31 Mar 2021)",
            r"DLF\s+Utilities\s+Ltd.{0,100}?(?:Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)/?-?",
        ),
        (
            "Shivaji Marg Condominium Association (Maintenance w.e.f. 01 Apr 2021)",
            r"(?:Shivaji\s+Marg\s+Condominium\s+Association.{0,120}?|w\.e\.f\.\s*01\s+April\s+2021.{0,40}?)(?:Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)/?-?",
        ),
    ]
    for label, pat in item_patterns:
        m = re.search(pat, enc_slice, re.IGNORECASE)
        if m:
            amt = _parse_inr_amount(m.group(1))
            if amt is not None and amt > 0:
                items.append(
                    EncumbranceItem(
                        creditor=label,
                        amount=amt,
                        amount_display=f"₹{amt:,.2f}",
                        as_of_date=as_of,
                        reference_no=ref_no,
                        shared_across_lots=shared,
                        raw_text=m.group(0)[:220],
                    )
                )

    # Generic fallback if total_amt found without itemized matches
    if not items and total_amt is not None and total_amt > 0:
        items.append(
            EncumbranceItem(
                creditor="Disclosed Condominium / Maintenance / Statutory Dues",
                amount=total_amt,
                amount_display=f"₹{total_amt:,.2f}",
                as_of_date=as_of,
                reference_no=ref_no,
                shared_across_lots=shared,
                raw_text=m_total.group(0)[:220] if m_total else None,
            )
        )

    if total_amt is None and items:
        total_amt = round(sum(i.amount or 0.0 for i in items), 2)

    return items, total_amt


def extract_canonical_notice(
    text: str,
    document_id: int | None = None,
) -> CanonicalNoticeExtraction:
    """
    Parse a full SARFAESI auction notice into a validated CanonicalNoticeExtraction
    capturing all lots, areas (Plinth + Super), timelines, Sec 13(2) debt,
    Rule 8(6) encumbrances, contacts, and cross-row 'Same as Lot No. 1' inheritance.
    """
    clean_text = normalize_ocr_artifacts(text or "")
    flat = re.sub(r"\s+", " ", clean_text)
    meta = _extract_notice_metadata(clean_text)

    # Document-level Sec 13(2) demand debt (appears in preamble and Col 4B)
    borrower_debt_val: float | None = None
    borrower_debt_as_of: str | None = None
    sec13_2_date: str | None = None
    sec13_4_date: str | None = None

    m_debt = re.search(
        r"(?:recovery\s+of\s+dues|B\))\s*(?:Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)/?-?\s*(?:\(?\s*as\s+on\s+date\s*(\d{2}[./-]\d{2}[./-]\d{4}))?",
        flat,
        re.IGNORECASE,
    )
    if m_debt:
        borrower_debt_val = _parse_inr_amount(m_debt.group(1))
        borrower_debt_as_of = m_debt.group(2)

    # Column 4A (Demand Notice u/s 13(2) date) and 4C (Possession Date u/s 13(4))
    m_13_2 = re.search(r"\bA\)\s*(\d{2}\.\d{2}\.\d{4})\s*B\)\s*Rs", flat, re.IGNORECASE)
    if m_13_2:
        sec13_2_date = m_13_2.group(1)
    m_13_4 = re.search(r"\bC\)\s*(\d{2}\.\d{2}\.\d{4})\s*D\)\s*(?:Physical|Symbolic)", flat, re.IGNORECASE)
    if m_13_4:
        sec13_4_date = m_13_4.group(1)

    # Shared/document-level Rule 8(6) encumbrances
    doc_encumbrances, doc_enc_total = _extract_encumbrances_from_text(clean_text)

    # Split schedule section to extract individual lots cleanly
    sched_m = re.search(r"SCHEDULE\s+OF\s+(?:THE\s+)?SECURED\s+ASSETS", clean_text, re.IGNORECASE)
    schedule_text = clean_text[sched_m.start():] if sched_m else clean_text

    # Find each distinct lot unit inside the schedule (excluding guarantor addresses & encumbrance headers)
    unit_pat = re.compile(
        r"(?:Equitable\s+mortgage\s+of\s+)(Commercial\s+office\s+space\s+no\.?\s*([A-Za-z]{1,6}[\s\-]*\d+)"
        r"|(?:Flat|Apartment|Shop|Office\s+space|Plot|House)\s+No\.?\s*([A-Za-z0-9\-/]+))"
        r"|\b(Commercial\s+office\s+space\s+no\.?\s*([A-Za-z]{1,6}[\s\-]*\d+))",
        re.IGNORECASE,
    )
    raw_matches = list(unit_pat.finditer(schedule_text))
    matches = []
    for m in raw_matches:
        prefix = schedule_text[max(0, m.start() - 60):m.start()].lower()
        if any(bad in prefix for bad in ("also at", "total dues against", "borrower", "guarantor", "legal heir")):
            continue
        matches.append(m)

    lots: list[CanonicalLotExtraction] = []
    seen_units: set[str] = set()

    for idx, m in enumerate(matches):
        unit_id = (m.group(2) or m.group(3) or m.group(5) or "").strip()
        norm_unit = re.sub(r"[^a-z0-9]", "", unit_id.lower())
        if not norm_unit or norm_unit in seen_units:
            continue
        seen_units.add(norm_unit)

        start = max(0, m.start() - 120)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(schedule_text)
        # Stop before Terms & Conditions
        tc_m = re.search(r"TERMS\s+AND\s+CONDITIONS\s+OF\s+E-?AUCTION", schedule_text[start:end], re.IGNORECASE)
        if tc_m:
            end = start + tc_m.start()
        sec = schedule_text[start:end]
        sec_flat = re.sub(r"\s+", " ", sec)

        lot = CanonicalLotExtraction(
            lot_no=len(lots) + 1,
            unit_identifier=unit_id or None,
        )

        # Property type & sub-type
        if re.search(r"\b(?:commercial|office|shop)\b", sec_flat, re.IGNORECASE):
            lot.property_type = "Commercial Property"
            if re.search(r"\boffice\s+space\b", sec_flat, re.IGNORECASE):
                lot.property_sub_type = "Commercial Office Space"
            elif re.search(r"\bshop\b", sec_flat, re.IGNORECASE):
                lot.property_sub_type = "Commercial Shop"
        elif re.search(r"\b(?:industrial|factory|shed)\b", sec_flat, re.IGNORECASE):
            lot.property_type = "Industrial Property"
        else:
            lot.property_type = "Residential Property"

        # Areas: Plinth, Carpet, Super (in Sq Mtrs -> Sq Ft)
        m_plinth = re.search(
            r"plinth\s+(?:and\s+)?area\s*[:\-]?\s*(\d+(?:\.\d+)?)\s*(?:[\d:]+\s*[AP]M\s*)?sq\.?\s*m(?:tr|eter|etre)?s?",
            sec_flat,
            re.IGNORECASE,
        )
        if m_plinth:
            lot.plinth_area_sqm = float(m_plinth.group(1))
            lot.plinth_area_sqft = round(lot.plinth_area_sqm * SQM_TO_SQFT)
            lot.supporting_spans["plinth_area"] = m_plinth.group(0).strip()

        m_super = re.search(
            r"super\s+(?:built[\s-]*up\s+)?area\s*[:\-]?\s*(\d+(?:\.\d+)?)\s*(?:[\d:]+\s*[AP]M\s*)?sq\.?\s*m(?:tr|eter|etre)?s?",
            sec_flat,
            re.IGNORECASE,
        )
        if m_super:
            lot.super_area_sqm = float(m_super.group(1))
            lot.super_area_sqft = round(lot.super_area_sqm * SQM_TO_SQFT)
            lot.supporting_spans["super_area"] = m_super.group(0).strip()

        m_carpet = re.search(
            r"carpet\s+area\s*[:\-]?\s*(\d+(?:\.\d+)?)\s*(?:[\d:]+\s*[AP]M\s*)?sq\.?\s*m(?:tr|eter|etre)?s?",
            sec_flat,
            re.IGNORECASE,
        )
        if m_carpet:
            lot.carpet_area_sqm = float(m_carpet.group(1))
            lot.carpet_area_sqft = round(lot.carpet_area_sqm * SQM_TO_SQFT)
            lot.supporting_spans["carpet_area"] = m_carpet.group(0).strip()

        # Canonical primary area: prefer Super Area > Plinth Area > Carpet Area
        if lot.super_area_sqft:
            lot.primary_area_sqft = lot.super_area_sqft
            lot.primary_area_basis = "super_area"
        elif lot.plinth_area_sqft:
            lot.primary_area_sqft = lot.plinth_area_sqft
            lot.primary_area_basis = "plinth_area"
        elif lot.carpet_area_sqft:
            lot.primary_area_sqft = lot.carpet_area_sqft
            lot.primary_area_basis = "carpet_area"

        # Parking space
        m_park = re.search(r"parking\s+space\s+no\.?\s*([A-Za-z0-9\-]+)", sec_flat, re.IGNORECASE)
        if m_park:
            lot.parking_space = m_park.group(1).strip(" ,.")

        # Boundaries (unit + parking; search preamble/full notice too if schedule page broke it)
        b_parts: list[str] = []
        m_b1 = re.search(
            r"(North\s*[:\-]\s*[A-Za-z0-9\-\s/]+?,\s*South\s*[:\-]\s*[A-Za-z0-9\-\s/]+?,\s*East\s*[:\-]\s*[A-Za-z0-9\-\s/]+?,\s*West\s*[:\-]\s*[A-Za-z0-9\-\s/]+?)(?=\s*Parking|\s*A\)|\s*2\.|\s*For\s+detailed|\s*$)",
            sec_flat,
            re.IGNORECASE,
        )
        if not m_b1 and lot.unit_identifier:
            # Also check cover-page property table where boundaries aren't broken across page breaks
            m_cov = re.search(
                re.escape(lot.unit_identifier) + r".{0,450}?(North\s*[:\-].{10,130}?West\s*[:\-]\s*[A-Za-z0-9\-/]+)",
                flat,
                re.IGNORECASE,
            )
            if m_cov:
                m_b1 = m_cov
        if m_b1:
            b_parts.append("Unit: " + re.sub(r"\s+", " ", m_b1.group(1)).strip(" ,."))

        m_b2 = re.search(
            r"(Parking\s+Space\s+No\.?\s*[A-Za-z0-9\-]+:\s*North\s*[:\-].{10,120}?West\s*[:\-]\s*(?:PB[\s\-]*\d+|Driveway|Open|[A-Za-z0-9\-]+))",
            sec_flat,
            re.IGNORECASE,
        )
        if m_b2:
            b_parts.append(re.sub(r"\s+", " ", m_b2.group(1)).strip(" ,."))
        if b_parts:
            lot.boundaries = " | ".join(b_parts)
            lot.supporting_spans["boundaries"] = (m_b1.group(0) if m_b1 else b_parts[0]).strip()

        # Financial column A) Reserve, B) EMD, C) EMD deadline, D) Bid Increment, E) Inspection
        m_rp = re.search(r"\bA\)\s*(?:Rs\.?\s*)?(\d+(?:\.\d+)?)\s*(Cr\.?|Crore|Lakh|Lac)", sec_flat, re.IGNORECASE)
        if m_rp:
            u = m_rp.group(2).lower()
            lot.reserve_price = _parse_inr_amount(m_rp.group(1), is_crore="cr" in u, is_lakh="la" in u)
            lot.supporting_spans["reserve_price"] = m_rp.group(0).strip()

        # EMD: direct "B) 0.264 Cr." OR split OCR "B) Cr. ... 0.266"
        m_emd = re.search(r"\bB\)\s*(?:Rs\.?\s*)?(\d+(?:\.\d+)?)\s*(Cr\.?|Crore|Lakh|Lac)", sec_flat, re.IGNORECASE)
        if m_emd:
            u = m_emd.group(2).lower()
            lot.emd = _parse_inr_amount(m_emd.group(1), is_crore="cr" in u, is_lakh="la" in u)
            lot.supporting_spans["emd"] = m_emd.group(0).strip()
        elif lot.reserve_price:
            # Handle OCR column displacement (e.g., B) Cr. ... 0.266 separated by auction time)
            m_b = re.search(r"\bB\)\s*Cr\.?", sec_flat, re.IGNORECASE)
            if m_b:
                for nm in re.finditer(r"\b(0\.\d{2,4})\b", sec_flat[m_b.end():m_b.end() + 260]):
                    cand = _parse_inr_amount(nm.group(1), is_crore=True)
                    if cand and 0.05 * lot.reserve_price <= cand <= 0.25 * lot.reserve_price:
                        lot.emd = cand
                        lot.supporting_spans["emd"] = f"B) Cr. ... {nm.group(1)}"
                        break

        # Bid Increment: D) 0.01 Cr
        m_inc = re.search(r"\bD\)\s*(?:Rs\.?\s*)?(\d+(?:\.\d+)?)\s*(Cr\.?|Crore|Lakh|Lac)", sec_flat, re.IGNORECASE)
        if m_inc:
            u = m_inc.group(2).lower()
            lot.bid_increment = _parse_inr_amount(m_inc.group(1), is_crore="cr" in u, is_lakh="la" in u)
            lot.supporting_spans["bid_increment"] = m_inc.group(0).strip()

        # EMD Deadline: C) 03.12.2026 and 03:50 PM
        m_emd_dl = re.search(
            r"\bC\)\s*(\d{2}[./-]\d{2}[./-]\d{4})\s*(?:and|at|upto|by)?\s*(\d{1,2}:\d{2}\s*[AP]M)",
            sec_flat,
            re.IGNORECASE,
        )
        if m_emd_dl:
            dl_date = _parse_dmy_date(m_emd_dl.group(1))
            lot.emd_deadline = _parse_dmy_time(dl_date, m_emd_dl.group(2))
            lot.supporting_spans["emd_deadline"] = m_emd_dl.group(0).strip()

        # E-Auction Date & Window: 03.12.2026 From 11:00 AM to 04:00 PM
        m_auc = re.search(
            r"(\d{2}[./-]\d{2}[./-]\d{4})\s*(?:From\s*)?(\d{1,2}:\d{2}\s*[AP]M)\s*to\s*(\d{1,2}:\d{2}\s*[AP]M)",
            sec_flat,
            re.IGNORECASE,
        )
        if m_auc:
            a_date = _parse_dmy_date(m_auc.group(1))
            lot.auction_date = a_date
            lot.auction_start = _parse_dmy_time(a_date, m_auc.group(2))
            lot.auction_end = _parse_dmy_time(a_date, m_auc.group(3))
            lot.supporting_spans["auction_window"] = m_auc.group(0).strip()

        # Inspection / Property Visit Window: E) 30.11.2026 04:00 PM [optional interleaved D) 0.01 Cr] to 05:00 PM
        m_insp = re.search(
            r"\bE\)\s*(\d{2}[./-]\d{2}[./-]\d{4})\s*(?:From\s*)?(\d{1,2}:\d{2}\s*[AP]M)\s*"
            r"(?:D\)\s*[\d.]+\s*(?:Cr\.?|Lakh|Lac)\s*)?(?:to|-)\s*(\d{1,2}:\d{2}\s*[AP]M)",
            sec_flat,
            re.IGNORECASE,
        )
        if m_insp:
            i_date = _parse_dmy_date(m_insp.group(1))
            lot.inspection_start = _parse_dmy_time(i_date, m_insp.group(2))
            lot.inspection_end = _parse_dmy_time(i_date, m_insp.group(3))
            lot.supporting_spans["inspection_window"] = m_insp.group(0).strip()
        else:
            # Split-column OCR fallback: E) 30.11.2026 04:00 PM to PM ... 05:00
            m_insp_split = re.search(
                r"\bE\)\s*(\d{2}[./-]\d{2}[./-]\d{4})\s*(\d{1,2}:\d{2}\s*[AP]M)\s*to\s*(?:([AP]M))",
                sec_flat,
                re.IGNORECASE,
            )
            if m_insp_split:
                i_date = _parse_dmy_date(m_insp_split.group(1))
                lot.inspection_start = _parse_dmy_time(i_date, m_insp_split.group(2))
                meridiem = m_insp_split.group(3).upper()
                tail = sec_flat[m_insp_split.end():m_insp_split.end() + 140]
                # Skip auction times (e.g. 11:00 AM / 04:00 PM) and pick the displaced inspection end time (e.g. 05:00)
                for m_end_t in re.finditer(r"\b(\d{1,2}:\d{2})\b(?!\s*[AP]M)", tail, re.IGNORECASE):
                    cand_dt = _parse_dmy_time(i_date, f"{m_end_t.group(1)} {meridiem}")
                    if cand_dt and lot.inspection_start and cand_dt > lot.inspection_start:
                        lot.inspection_end = cand_dt
                        lot.supporting_spans["inspection_window"] = f"{m_insp_split.group(0)} ... {m_end_t.group(1)}"
                        break

        # Possession type
        m_pos = re.search(r"\b(Physical|Symbolic)\s+Possession\b", sec_flat, re.IGNORECASE)
        if m_pos:
            lot.possession_type = m_pos.group(1).capitalize()
            lot.supporting_spans["possession_type"] = m_pos.group(0).strip()

        # Cross-row inheritance: "Same as Lot No. 1" or shared borrower recovery debt
        inherits_lot1 = bool(re.search(r"Same\s+as\s+Lot\s+No\.?\s*1", sec_flat, re.IGNORECASE))
        if lot.lot_no == 1 or inherits_lot1:
            lot.sec13_2_date = sec13_2_date
            lot.sec13_4_date = sec13_4_date
            lot.borrower_recovery_debt = borrower_debt_val
            lot.borrower_debt_as_of = borrower_debt_as_of
            if borrower_debt_val is not None:
                as_of_suffix = f" (as on {borrower_debt_as_of})" if borrower_debt_as_of else ""
                lot.borrower_recovery_debt_display = f"₹{borrower_debt_val:,.2f}{as_of_suffix} + further interest & charges"
                if m_debt:
                    lot.supporting_spans["borrower_recovery_debt_sec13_2"] = m_debt.group(0).strip()
            if not lot.possession_type and lots:
                lot.possession_type = lots[0].possession_type
                if "possession_type" in lots[0].supporting_spans:
                    lot.supporting_spans["possession_type"] = lots[0].supporting_spans["possession_type"]
            if doc_encumbrances:
                lot.known_encumbrances = list(doc_encumbrances)
                lot.total_disclosed_encumbrance_amount = doc_enc_total
                if doc_encumbrances[0].raw_text:
                    lot.supporting_spans["disclosed_encumbrances_rule8_6"] = doc_encumbrances[0].raw_text.strip()
                elif m_total:
                    lot.supporting_spans["disclosed_encumbrances_rule8_6"] = m_total.group(0).strip()
            if inherits_lot1 and lots:
                for inh_key in ("borrower_recovery_debt_sec13_2", "disclosed_encumbrances_rule8_6"):
                    if inh_key in lots[0].supporting_spans and inh_key not in lot.supporting_spans:
                        lot.supporting_spans[inh_key] = lots[0].supporting_spans[inh_key]

        # Deterministic validation invariants
        if lot.reserve_price and lot.emd:
            ratio = lot.emd / lot.reserve_price
            if not (0.05 <= ratio <= 0.25):
                lot.validation_notes.append(f"Unusual EMD ratio ({ratio * 100:.1f}%) — verify against notice")
        if lot.super_area_sqm and lot.plinth_area_sqm and lot.super_area_sqm < lot.plinth_area_sqm:
            lot.validation_notes.append("Super area is smaller than plinth area — verify OCR")
        if lot.emd_deadline and lot.auction_end and lot.emd_deadline > lot.auction_end:
            lot.validation_notes.append("EMD deadline is after auction end — verify timeline")

        lots.append(lot)

    return CanonicalNoticeExtraction(
        document_id=document_id,
        notice_date=meta.get("notice_date"),
        auction_ref=meta.get("auction_ref"),
        borrower_name=meta.get("borrower_name"),
        bank_name=meta.get("bank_name"),
        branch_name=meta.get("branch_name"),
        contact_email=meta.get("contact_email"),
        contact_phone=meta.get("contact_phone"),
        auction_platform=meta.get("auction_platform"),
        service_provider_name=meta.get("service_provider_name"),
        service_provider_helpdesk=meta.get("service_provider_helpdesk"),
        service_provider_email=meta.get("service_provider_email"),
        payment_terms=meta.get("payment_terms") or [],
        lots=lots,
    )


def _find_evidence_provenance(
    db: Session,
    document_id: int,
    supporting_span: str | None,
    candidate_needles: list[str] | None = None,
) -> tuple[int | None, int | None, str | None]:
    """
    Search document chunks for the exact supporting text span or candidate needles.

    Returns:
        (page_number, document_chunk_id, source_text)
        Returns (None, None, supporting_span or None) when the text cannot be verified on any page.
        NEVER defaults to page 1.
    """
    if not document_id:
        return None, None, supporting_span or None

    chunks = (
        db.query(DocumentChunk.id, DocumentChunk.page_number, DocumentChunk.text)
        .filter(DocumentChunk.document_id == document_id)
        .order_by(DocumentChunk.chunk_index)
        .all()
    )
    if not chunks:
        return None, None, supporting_span or None

    def _norm(s: str) -> str:
        return re.sub(r"\s+", " ", s).strip().lower()

    # 1. Try exact or normalized supporting span match
    if supporting_span and supporting_span.strip():
        span_norm = _norm(supporting_span)
        if len(span_norm) >= 3:
            for chunk in chunks:
                chunk_txt = chunk.text or ""
                chunk_norm = _norm(chunk_txt)
                if span_norm in chunk_norm:
                    idx = chunk_norm.find(span_norm)
                    snippet = chunk_txt.strip()
                    if len(snippet) > 280:
                        start = max(0, idx - 40)
                        end = min(len(chunk_txt), idx + len(supporting_span) + 60)
                        snippet = chunk_txt[start:end].strip()
                    return chunk.page_number, chunk.id, snippet or supporting_span

    # 2. Try candidate needles (specific tokens, dates, or amounts)
    if candidate_needles:
        for needle in candidate_needles:
            if not needle or not needle.strip() or len(needle.strip()) < 3:
                continue
            needle_norm = _norm(needle)
            for chunk in chunks:
                chunk_txt = chunk.text or ""
                chunk_norm = _norm(chunk_txt)
                if needle_norm in chunk_norm:
                    idx = chunk_norm.find(needle_norm)
                    start = max(0, idx - 40)
                    end = min(len(chunk_txt), idx + len(needle) + 60)
                    snippet = chunk_txt[start:end].strip()
                    return chunk.page_number, chunk.id, snippet or needle

    # Page cannot be established. Return None!
    return None, None, supporting_span or None


def _find_evidence_page(db: Session, document_id: int, needle: str) -> int | None:
    page_no, _, _ = _find_evidence_provenance(db, document_id, supporting_span=needle, candidate_needles=[needle])
    return page_no


def _calculate_evidence_confidence(
    field_name: str,
    page_number: int | None,
    lot: CanonicalLotExtraction,
) -> float:
    """
    Calculate calibrated confidence score for an extracted evidence field.
    Penalizes missing page provenance and reflects extraction quality.
    Never assigns a universal 0.95.
    """
    if page_number is None:
        # Unprovenanced claim: cannot prove page location, capped at 0.45
        return 0.45

    if field_name == "reserve_price":
        if lot.reserve_price and lot.reserve_price > 0:
            if lot.emd and 0.08 <= (lot.emd / lot.reserve_price) <= 0.12:
                return 0.92  # Confirmed by standard ~10% EMD ratio
            return 0.85
        return 0.70

    if field_name == "emd":
        if lot.emd and lot.reserve_price and lot.reserve_price > 0:
            ratio = lot.emd / lot.reserve_price
            if 0.09 <= ratio <= 0.11:
                return 0.92  # Exact 10% statutory/customary SARFAESI EMD
            if 0.05 <= ratio <= 0.25:
                return 0.85
        return 0.70

    if field_name == "bid_increment":
        if lot.bid_increment and lot.bid_increment > 0:
            return 0.88
        return 0.70

    if field_name in ("super_area", "plinth_area"):
        if lot.primary_area_sqft and lot.primary_area_sqft > 0:
            return 0.90
        return 0.75

    if field_name == "auction_window":
        if lot.auction_start and lot.auction_end and lot.auction_end >= lot.auction_start:
            return 0.90
        return 0.75

    if field_name == "emd_deadline":
        if lot.emd_deadline and lot.auction_start and lot.emd_deadline <= lot.auction_start:
            return 0.90
        return 0.70

    if field_name == "inspection_window":
        if lot.inspection_start:
            return 0.88
        return 0.70

    if field_name == "borrower_recovery_debt_sec13_2":
        if lot.borrower_recovery_debt and lot.borrower_debt_as_of:
            return 0.88
        return 0.78

    if field_name == "disclosed_encumbrances_rule8_6":
        if lot.total_disclosed_encumbrance_amount and lot.known_encumbrances:
            return 0.85
        return 0.72

    if field_name == "bank_contact_email":
        return 0.88

    if field_name == "auction_platform":
        return 0.88

    if field_name == "boundaries":
        if lot.boundaries and any(d in lot.boundaries for d in ("North", "South", "East", "West")):
            return 0.85
        return 0.70

    return 0.80


def _evaluate_field_level_verification(
    lot: CanonicalLotExtraction,
    evidence_rows: list[Evidence],
) -> tuple[bool, list[str]]:
    """
    Calculate verification status from explicit field-level validation.
    Requires critical financial, area, and timeline fields to be present,
    pass relational constraints (e.g. EMD ratio, deadline order), and possess
    established page provenance (page_number is not None).
    """
    errors: list[str] = []
    ev_by_field: dict[str, Evidence] = {e.field: e for e in evidence_rows}

    # 1. Reserve price check
    if not lot.reserve_price or lot.reserve_price <= 0:
        errors.append("reserve_price_missing_or_non_positive")
    else:
        ev_rp = ev_by_field.get("reserve_price")
        if not ev_rp or ev_rp.page_number is None:
            errors.append("reserve_price_unprovenanced")

    # 2. EMD check & banking ratio
    if not lot.emd or lot.emd <= 0:
        errors.append("emd_missing_or_non_positive")
    elif lot.reserve_price and not (0.05 * lot.reserve_price <= lot.emd <= 0.25 * lot.reserve_price):
        errors.append(f"emd_ratio_abnormal_{lot.emd / lot.reserve_price:.2%}")
    else:
        ev_emd = ev_by_field.get("emd")
        if not ev_emd or ev_emd.page_number is None:
            errors.append("emd_unprovenanced")

    # 3. Area check
    if not lot.primary_area_sqft or lot.primary_area_sqft <= 0:
        errors.append("area_missing_or_non_positive")
    else:
        area_ev = ev_by_field.get("super_area") or ev_by_field.get("plinth_area")
        if not area_ev or area_ev.page_number is None:
            errors.append("area_unprovenanced")

    # 4. Auction timeline check
    if not lot.auction_start and not lot.auction_date:
        errors.append("auction_start_missing")
    else:
        ev_auc = ev_by_field.get("auction_window")
        if not ev_auc or ev_auc.page_number is None:
            errors.append("auction_window_unprovenanced")

    # 5. EMD deadline order check (if EMD deadline is present)
    if lot.emd_deadline:
        if lot.auction_end and lot.emd_deadline > lot.auction_end:
            errors.append("emd_deadline_after_auction_end")
        ev_dl = ev_by_field.get("emd_deadline")
        if not ev_dl or ev_dl.page_number is None:
            errors.append("emd_deadline_unprovenanced")

    is_verified = len(errors) == 0
    return is_verified, errors


def _match_property_to_lot(
    prop: Property,
    lots: list[CanonicalLotExtraction],
    pdoc: PropertyDocument | None = None,
    is_multi_property_doc: bool = False,
) -> CanonicalLotExtraction | None:
    """
    Match a Property to its corresponding extracted CanonicalLotExtraction.
    Strictly prevents cross-property contamination on multi-lot notices:
    - Never uses single-lot fallback when multiple properties are linked to the document,
      unless an independent document-to-property relationship establishes they refer to the same lot.
    - Matches via unit identifier in address, property_key, survey_number, or extra_data.
    - Matches via explicit lot number in extra_data, property_key, or PropertyDocument relationship_type.
    """
    if not lots:
        return None

    def _clean(s: str | None) -> str:
        return re.sub(r"[^a-z0-9]", "", (s or "").lower())

    addr_norm = _clean(prop.address)
    key_norm = _clean(prop.property_key)
    survey_norm = _clean(prop.survey_number)
    uid_norm = _clean(prop.property_unique_id)
    extra = prop.extra_data if isinstance(prop.extra_data, dict) else {}
    extra_unit_norm = _clean(str(extra.get("unit_identifier") or extra.get("unit") or ""))
    extra_lot_num = extra.get("lot_number") or extra.get("lot") or extra.get("lot_no")
    rel_type_norm = _clean(pdoc.relationship_type if pdoc else "")

    # 1. Direct unit identifier match across address, keys, and metadata
    for lot in lots:
        u_norm = _clean(lot.unit_identifier)
        if u_norm and len(u_norm) >= 2:
            if (
                u_norm in addr_norm
                or u_norm in key_norm
                or u_norm in survey_norm
                or u_norm in uid_norm
                or u_norm == extra_unit_norm
                or u_norm in rel_type_norm
            ):
                return lot

    # 2. Independent relationship match via explicit lot number
    for lot in lots:
        l_num = lot.lot_no if getattr(lot, "lot_no", None) is not None else getattr(lot, "lot_number", None)
        if l_num is not None:
            lot_str = str(l_num)
            # Property extra_data lot declaration
            if extra_lot_num is not None and str(extra_lot_num) == lot_str:
                return lot
            # Property key lot marker
            if f"lot{lot_str}" in key_norm or f"lot_{lot_str}" in key_norm:
                return lot
            # PropertyDocument relationship_type explicit binding
            if pdoc and pdoc.relationship_type:
                rel_lower = pdoc.relationship_type.lower()
                if (
                    f"lot_{lot_str}" in rel_lower
                    or f"lot:{lot_str}" in rel_lower
                    or f"lot{lot_str}" in rel_lower
                    or f"lot_number_{lot_str}" in rel_lower
                ):
                    return lot

    # 3. Safe fallback ONLY when document is definitively linked to a single property
    if len(lots) == 1:
        if not is_multi_property_doc:
            # Document is linked to only a single property in the system: safe to apply sole lot
            return lots[0]
        # Multi-property notice where OCR/extraction missed other lots: NEVER fall back!
        # Prevents contaminating other properties with Lot 1's details.
        return None

    return None


def apply_notice_extraction_to_db(
    db: Session,
    document: Document,
    property_ids: list[int] | None = None,
) -> dict[str, Any]:
    """
    Run canonical notice extraction on a Document, update matching Property records
    with missing deadlines/areas/contacts/encumbrances, and persist field-level
    Evidence rows with page provenance.
    """
    q = (
        db.query(Property)
        .join(PropertyDocument, PropertyDocument.property_id == Property.id)
        .filter(PropertyDocument.document_id == document.id)
    )
    if property_ids:
        q = q.filter(Property.id.in_(property_ids))
    # BaankNet portal fields belong to the exact property and auction record.
    # OCR attachments may cover several lots and must never replace those values.
    linked_props = [
        prop for prop in q.all()
        if not is_banknet_snapshot(prop.extra_data)
        and not (prop.extra_data or {}).get("listing_replaced_by")
        and (prop.extra_data or {}).get("reviewed_notice_id") != document.id
    ]
    if not linked_props:
        return {"document_id": document.id, "updated_properties": 0, "evidence_rows": 0}

    # Load all PropertyDocument associations for this document to detect multi-property notices
    pdocs = (
        db.query(PropertyDocument)
        .filter(PropertyDocument.document_id == document.id)
        .all()
    )
    pdoc_by_prop_id = {pd.property_id: pd for pd in pdocs}
    total_linked_count = len(pdocs)
    is_multi_property_doc = (total_linked_count > 1) or (len(linked_props) > 1)

    extraction = extract_canonical_notice(document.extracted_text or "", document_id=document.id)
    if not extraction.lots:
        # Fallback to structured regex extraction for simple/non-SARFAESI notices
        from app.services.structured_extraction import extract_from_document
        structured_results = extract_from_document(db, document.id)
        if not structured_results or not linked_props:
            return {"document_id": document.id, "updated_properties": 0, "evidence_rows": 0}

        updated = 0
        ev_written = 0
        for prop in linked_props:
            # Chunk-level fallback has no dependable row identity for multi-lot notices.
            if is_multi_property_doc or len(set(re.findall(
                r"\b(?:lot|item)\s*(?:no\.?|number)?\s*[:.-]?\s*(\d+)",
                document.extracted_text or "", re.IGNORECASE,
            ))) > 1:
                continue

            reserves = {result.property.reserve_price for result in structured_results if result.property.reserve_price}
            bids = {result.property.opening_bid for result in structured_results if result.property.opening_bid}
            areas = {result.property.area_sqft for result in structured_results if result.property.area_sqft}
            if len(reserves) == 1:
                prop.reserve_price = next(iter(reserves))
                updated += 1
            if len(bids) == 1:
                prop.opening_bid = prop.price = next(iter(bids))
                updated += 1
            if len(areas) == 1:
                prop.area_sqft = next(iter(areas))
                updated += 1

            db.query(Evidence).filter(
                Evidence.property_id == prop.id,
                Evidence.document_id == document.id,
                Evidence.extraction_method.in_(["regex", "structured_regex"]),
            ).delete(synchronize_session="fetch")
            db.flush()
            db.expire_all()

            prop_evidence_rows: list[Evidence] = []
            for s_res in structured_results:
                for s_ev in s_res.evidence:
                    if (
                        (s_ev.field == "reserve_price" and len(reserves) != 1)
                        or (s_ev.field == "opening_bid" and len(bids) != 1)
                        or (s_ev.field == "area_sqft" and len(areas) != 1)
                    ):
                        continue
                    conf = s_ev.confidence or 0.80
                    if s_ev.page_number is None:
                        conf = min(conf, 0.45)
                    ev_row = Evidence(
                        property_id=prop.id,
                        document_id=document.id,
                        document_chunk_id=s_ev.document_chunk_id,
                        field=s_ev.field,
                        value=str(s_ev.value)[:500],
                        page_number=s_ev.page_number,
                        source_text=s_ev.source_text,
                        extraction_method=s_ev.extraction_method or "structured_regex",
                        confidence=conf,
                    )
                    db.add(ev_row)
                    prop_evidence_rows.append(ev_row)
                    ev_written += 1

            extra = dict(prop.extra_data or {})
            has_price = bool(prop.reserve_price and prop.reserve_price > 0)
            has_price_provenance = any(
                e.field == "reserve_price" and e.page_number is not None
                for e in prop_evidence_rows
            )
            fallback_verified = has_price and has_price_provenance
            extra["extraction_verified"] = fallback_verified
            if not fallback_verified:
                extra["verification_errors"] = ["unprovenanced_or_missing_reserve_price"]
            elif "verification_errors" in extra:
                del extra["verification_errors"]
            prop.extra_data = extra
        db.flush()
        return {
            "document_id": document.id,
            "lots_extracted": 0,
            "updated_properties": updated,
            "evidence_rows": ev_written,
        }

    updated = 0
    ev_written = 0

    for prop in linked_props:
        pdoc = pdoc_by_prop_id.get(prop.id)
        matched_lot = _match_property_to_lot(
            prop=prop,
            lots=extraction.lots,
            pdoc=pdoc,
            is_multi_property_doc=is_multi_property_doc,
        )
        if matched_lot is None:
            continue

        # Update structured Property columns
        if matched_lot.primary_area_sqft:
            prop.area_sqft = matched_lot.primary_area_sqft
        if matched_lot.reserve_price:
            prop.reserve_price = matched_lot.reserve_price
        if matched_lot.emd:
            prop.emd = matched_lot.emd
        if matched_lot.bid_increment:
            prop.increment_amount = matched_lot.bid_increment
        if matched_lot.auction_date:
            prop.auction_date = matched_lot.auction_date
        if matched_lot.auction_start:
            prop.auction_start = matched_lot.auction_start
        if matched_lot.auction_end:
            prop.auction_end = matched_lot.auction_end
        if matched_lot.emd_deadline:
            prop.emd_deadline = matched_lot.emd_deadline
        if matched_lot.inspection_start:
            prop.inspection_start = matched_lot.inspection_start
        if matched_lot.inspection_end:
            prop.inspection_end = matched_lot.inspection_end
        if matched_lot.possession_type:
            prop.possession_type = matched_lot.possession_type
        if matched_lot.property_type:
            prop.property_type = matched_lot.property_type
        if matched_lot.property_sub_type:
            prop.property_sub_type = matched_lot.property_sub_type
        if extraction.bank_name and not prop.bank_name:
            prop.bank_name = extraction.bank_name
        if extraction.branch_name and not prop.branch_name:
            prop.branch_name = extraction.branch_name

        # Merge rich structured particulars into extra_data (preserving auction_history etc.)
        extra = dict(prop.extra_data or {})
        extra["noticeDate"] = extraction.notice_date
        extra["borrowerName"] = extraction.borrower_name
        if extraction.contact_email:
            extra["contactEmail"] = extraction.contact_email
        if extraction.contact_phone:
            extra["contactPhone"] = extraction.contact_phone
        if extraction.branch_name:
            extra["branchAddress"] = extraction.branch_name
        if extraction.auction_platform:
            extra["auctionPlatform"] = extraction.auction_platform
        if extraction.service_provider_name:
            extra["serviceProvider"] = {
                "name": extraction.service_provider_name,
                "helpdesk": extraction.service_provider_helpdesk,
                "email": extraction.service_provider_email,
            }
        if extraction.payment_terms:
            extra["customConditions"] = extraction.payment_terms

        # Area transparency
        extra["areas"] = {
            "plinth_area_sqm": matched_lot.plinth_area_sqm,
            "plinth_area_sqft": matched_lot.plinth_area_sqft,
            "carpet_area_sqm": matched_lot.carpet_area_sqm,
            "carpet_area_sqft": matched_lot.carpet_area_sqft,
            "super_area_sqm": matched_lot.super_area_sqm,
            "super_area_sqft": matched_lot.super_area_sqft,
            "primary_area_sqft": matched_lot.primary_area_sqft,
            "primary_area_basis": matched_lot.primary_area_basis,
        }
        if matched_lot.boundaries:
            extra["boundaries"] = matched_lot.boundaries
        if matched_lot.sec13_2_date:
            extra["sec13_2_date"] = matched_lot.sec13_2_date
        if matched_lot.sec13_4_date:
            extra["sec13_4_date"] = matched_lot.sec13_4_date

        # Strictly separate Borrower Recovery Debt (Sec 13(2)) vs Rule 8(6) Encumbrances
        if matched_lot.borrower_recovery_debt_display:
            extra["borrowerRecoveryDebt"] = matched_lot.borrower_recovery_debt_display
            extra["borrowerRecoveryDebtAmount"] = matched_lot.borrower_recovery_debt
            extra["borrowerDebtAsOf"] = matched_lot.borrower_debt_as_of

        if matched_lot.known_encumbrances:
            enc_strings = []
            for enc in matched_lot.known_encumbrances:
                shared_tag = " [shared DSM 536-537]" if enc.shared_across_lots else ""
                enc_strings.append(f"{enc.creditor}: {enc.amount_display}{shared_tag}")
            extra["encumbrances"] = enc_strings
            extra["knownEncumbrances"] = [e.model_dump() for e in matched_lot.known_encumbrances]
            if matched_lot.total_disclosed_encumbrance_amount:
                shared_note = " (combined for adjacent units in notice)" if any(e.shared_across_lots for e in matched_lot.known_encumbrances) else ""
                extra["thirdPartyEncumbranceTotal"] = f"₹{matched_lot.total_disclosed_encumbrance_amount:,.2f}{shared_note}"
                extra["thirdPartyEncumbranceAmount"] = matched_lot.total_disclosed_encumbrance_amount

        prop.extra_data = extra
        updated += 1

        # Persist idempotent Evidence rows with page provenance
        db.query(Evidence).filter(
            Evidence.property_id == prop.id,
            Evidence.document_id == document.id,
            Evidence.extraction_method == "canonical_notice_v2",
        ).delete(synchronize_session="fetch")
        db.flush()
        db.expire_all()

        evidence_specs: list[tuple[str, str, str | None, list[str]]] = []
        if matched_lot.reserve_price:
            rp_needles = [
                f"{matched_lot.reserve_price:,.0f}",
                f"{matched_lot.reserve_price / 1e7:.2f}",
                f"{matched_lot.reserve_price / 1e5:.2f}",
                matched_lot.unit_identifier or "",
            ]
            evidence_specs.append((
                "reserve_price",
                f"₹{matched_lot.reserve_price:,.0f}",
                matched_lot.supporting_spans.get("reserve_price"),
                rp_needles,
            ))

        if matched_lot.emd:
            emd_needles = [
                f"{matched_lot.emd:,.0f}",
                f"{matched_lot.emd / 1e7:.3f}",
                f"{matched_lot.emd / 1e5:.2f}",
                f"{matched_lot.emd / 1e7:.2f}",
            ]
            evidence_specs.append((
                "emd",
                f"₹{matched_lot.emd:,.0f}",
                matched_lot.supporting_spans.get("emd"),
                emd_needles,
            ))

        if matched_lot.bid_increment:
            inc_needles = [
                f"{matched_lot.bid_increment:,.0f}",
                f"{matched_lot.bid_increment / 1e7:.2f}",
                f"{matched_lot.bid_increment / 1e5:.2f}",
            ]
            evidence_specs.append((
                "bid_increment",
                f"₹{matched_lot.bid_increment:,.0f}",
                matched_lot.supporting_spans.get("bid_increment"),
                inc_needles,
            ))

        if matched_lot.super_area_sqm:
            evidence_specs.append((
                "super_area",
                f"{matched_lot.super_area_sqm} sq m ({matched_lot.super_area_sqft:,} sq ft)",
                matched_lot.supporting_spans.get("super_area"),
                [str(matched_lot.super_area_sqm), f"{matched_lot.super_area_sqm:.3f}", "super area"],
            ))

        if matched_lot.plinth_area_sqm:
            evidence_specs.append((
                "plinth_area",
                f"{matched_lot.plinth_area_sqm} sq m ({matched_lot.plinth_area_sqft:,} sq ft)",
                matched_lot.supporting_spans.get("plinth_area"),
                [str(matched_lot.plinth_area_sqm), f"{matched_lot.plinth_area_sqm:.3f}", "plinth area"],
            ))

        if matched_lot.auction_start and matched_lot.auction_end:
            auc_needles = [
                matched_lot.auction_start.strftime("%d.%m.%Y"),
                matched_lot.auction_start.strftime("%d-%m-%Y"),
                matched_lot.auction_start.strftime("%I:%M %p"),
                matched_lot.auction_end.strftime("%I:%M %p"),
            ]
            evidence_specs.append((
                "auction_window",
                f"{matched_lot.auction_start.strftime('%d-%b-%Y %I:%M %p')} to {matched_lot.auction_end.strftime('%I:%M %p')}",
                matched_lot.supporting_spans.get("auction_window"),
                auc_needles,
            ))

        if matched_lot.emd_deadline:
            dl_needles = [
                matched_lot.emd_deadline.strftime("%d.%m.%Y"),
                matched_lot.emd_deadline.strftime("%d-%m-%Y"),
                matched_lot.emd_deadline.strftime("%I:%M %p"),
            ]
            evidence_specs.append((
                "emd_deadline",
                matched_lot.emd_deadline.strftime("%d-%b-%Y %I:%M %p"),
                matched_lot.supporting_spans.get("emd_deadline"),
                dl_needles,
            ))

        if matched_lot.inspection_start:
            insp_str = matched_lot.inspection_start.strftime("%d-%b-%Y %I:%M %p")
            if matched_lot.inspection_end:
                insp_str += f" to {matched_lot.inspection_end.strftime('%I:%M %p')}"
            insp_needles = [
                matched_lot.inspection_start.strftime("%d.%m.%Y"),
                matched_lot.inspection_start.strftime("%d-%m-%Y"),
            ]
            evidence_specs.append((
                "inspection_window",
                insp_str,
                matched_lot.supporting_spans.get("inspection_window"),
                insp_needles,
            ))

        if matched_lot.borrower_recovery_debt_display:
            debt_needles = []
            if matched_lot.borrower_recovery_debt:
                debt_needles.extend([
                    f"{matched_lot.borrower_recovery_debt:,.2f}",
                    f"{int(matched_lot.borrower_recovery_debt):,}",
                ])
            if matched_lot.borrower_debt_as_of:
                debt_needles.append(matched_lot.borrower_debt_as_of)
            evidence_specs.append((
                "borrower_recovery_debt_sec13_2",
                matched_lot.borrower_recovery_debt_display,
                matched_lot.supporting_spans.get("borrower_recovery_debt_sec13_2"),
                debt_needles,
            ))

        if matched_lot.total_disclosed_encumbrance_amount:
            enc_needles = [
                f"{matched_lot.total_disclosed_encumbrance_amount:,.2f}",
                f"{int(matched_lot.total_disclosed_encumbrance_amount):,}",
            ]
            for enc_item in matched_lot.known_encumbrances:
                if enc_item.reference_no:
                    enc_needles.append(enc_item.reference_no)
                if enc_item.creditor:
                    enc_needles.append(enc_item.creditor[:20])
            evidence_specs.append((
                "disclosed_encumbrances_rule8_6",
                extra.get("thirdPartyEncumbranceTotal", ""),
                matched_lot.supporting_spans.get("disclosed_encumbrances_rule8_6"),
                enc_needles,
            ))

        if extraction.contact_email:
            evidence_specs.append((
                "bank_contact_email",
                extraction.contact_email,
                extraction.contact_email,
                [extraction.contact_email],
            ))

        if extraction.auction_platform:
            platform_domain = extraction.auction_platform.split("://")[-1]
            evidence_specs.append((
                "auction_platform",
                extraction.auction_platform,
                extraction.auction_platform,
                [platform_domain],
            ))

        if matched_lot.boundaries:
            evidence_specs.append((
                "boundaries",
                matched_lot.boundaries,
                matched_lot.supporting_spans.get("boundaries"),
                ["North", "South", "East", "West"],
            ))

        prop_evidence_rows: list[Evidence] = []
        for field_name, val_str, supp_span, cand_needles in evidence_specs:
            page_no, chunk_id, actual_snippet = _find_evidence_provenance(
                db,
                document.id,
                supporting_span=supp_span,
                candidate_needles=cand_needles,
            )
            confidence = _calculate_evidence_confidence(field_name, page_no, matched_lot)

            ev_row = Evidence(
                property_id=prop.id,
                document_id=document.id,
                document_chunk_id=chunk_id,
                field=field_name,
                value=val_str[:500],
                page_number=page_no,
                source_text=(actual_snippet or supp_span or "")[:500] or None,
                extraction_method="canonical_notice_v2",
                confidence=confidence,
            )
            db.add(ev_row)
            prop_evidence_rows.append(ev_row)
            ev_written += 1

        # Calculate verification status from explicit field-level validation
        is_verified, v_errors = _evaluate_field_level_verification(matched_lot, prop_evidence_rows)
        extra["extraction_verified"] = is_verified
        if v_errors:
            extra["verification_errors"] = v_errors
        elif "verification_errors" in extra:
            del extra["verification_errors"]
        prop.extra_data = extra

    db.flush()
    return {
        "document_id": document.id,
        "lots_extracted": len(extraction.lots),
        "updated_properties": updated,
        "evidence_rows": ev_written,
    }
