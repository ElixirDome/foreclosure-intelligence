"""Repair overwritten reserves and misconverted areas using stored BaankNet evidence.

Run from the project root with python -m scripts.repair_banknet_financials.
Pass --apply only after reviewing the candidate count.
"""

import argparse
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from app.database import SessionLocal
from app.ingestion.banknet_source import BankNetSourceAdapter
from app.models import Document, Evidence, Property


CANDIDATES = text("""
    WITH portal AS (
        SELECT property_id, field, min(value::numeric) AS amount
        FROM evidence
        WHERE extraction_method = 'banknet_api'
          AND field IN ('reserve_price', 'emd')
          AND value ~ '^[0-9]+([.][0-9]+)?$'
        GROUP BY property_id, field
        HAVING count(DISTINCT value::numeric) = 1
    )
    SELECT p.id, p.reserve_price AS old_reserve, r.amount AS reserve, e.amount AS deposit
    FROM properties p
    JOIN portal r ON r.property_id = p.id AND r.field = 'reserve_price'
    JOIN portal e ON e.property_id = p.id AND e.field = 'emd'
    WHERE p.extra_data->>'propertyDetailId' IS NOT NULL
      AND p.reserve_price <> r.amount AND p.opening_bid = p.reserve_price AND p.price = p.reserve_price
      AND p.emd = e.amount AND r.amount > 0 AND e.amount BETWEEN 0.05 * r.amount AND 0.25 * r.amount
      AND NOT EXISTS (
        SELECT 1 FROM evidence b
        WHERE b.property_id = p.id AND b.field = 'opening_bid' AND b.extraction_method = 'banknet_api'
      )
    ORDER BY p.id
""")


def _read_amount(value):
    try:
        return Decimal(value.strip().replace(",", "").lstrip(chr(8377)))
    except (InvalidOperation, AttributeError):
        return None


def repair(db, *, apply):
    candidates = db.execute(CANDIDATES).all()
    repaired = 0
    for row in candidates:
        if not apply:
            print(f"Lot {row.id}: {row.old_reserve} -> {row.reserve}")
            continue

        lot = db.query(Property).filter_by(id=row.id).with_for_update().one()
        if (lot.reserve_price, lot.price, lot.opening_bid, lot.emd) != (
            row.old_reserve, row.old_reserve, row.old_reserve, row.deposit,
        ):
            continue

        lot.reserve_price = row.reserve
        lot.opening_bid = lot.price = None
        extra = dict(lot.extra_data or {})
        extra["auction_terms_source"] = "banknet_api"
        extra.pop("extraction_verified", None)
        extra["legacy_reserve_repair"] = {
            "previous_reserve": str(row.old_reserve),
            "replacement_reserve": str(row.reserve),
        }
        current_date = lot.auction_date.isoformat() if lot.auction_date else None
        history = [
            {**entry, "reserve_price": float(row.reserve), "emd": float(row.deposit)}
            if entry.get("auction_date") == current_date and entry.get("reserve_price") == row.old_reserve
            else entry
            for entry in extra.get("auction_history", [])
        ]
        extra["auction_history"] = history
        extra["auction_round"] = len({entry.get("auction_date") for entry in history if entry.get("auction_date")}) or 1
        if extra.get("previous_reserve_price") == row.old_reserve:
            for field in ("previous_reserve_price", "price_drop_pct", "price_reduced"):
                extra.pop(field, None)
        lot.extra_data = extra

        for item in db.query(Evidence).filter(
            Evidence.property_id == lot.id,
            Evidence.field.in_(["opening_bid", "reserve_price"]),
            Evidence.extraction_method != "banknet_api",
        ):
            if _read_amount(item.value) == row.old_reserve:
                item.field = f"rejected_{item.field}"
                item.confidence = 0

        # The linked SBI terms explicitly corroborate both local times for this lot.
        if lot.id == 2230:
            terms = db.get(Document, 1998)
            excerpt = terms.extracted_text or "" if terms else ""
            if (
                "21.11.2026 (Saturday)" in excerpt
                and "Time: From 11:00 AM to 04:00 PM" in excerpt
                and lot.auction_start == datetime(2026, 11, 21, 5, 30)
                and lot.auction_end == datetime(2026, 11, 21, 10, 30)
            ):
                lot.auction_start = datetime(2026, 11, 21, 11)
                lot.auction_end = datetime(2026, 11, 21, 16)
        repaired += 1
    print(f"Candidates: {len(candidates)}. Repaired: {repaired}.")


def repair_areas(db, *, apply):
    candidates = repaired = 0
    for lot in db.query(Property).filter(Property.extra_data["propertyDetailId"].as_string().is_not(None)):
        extra = dict(lot.extra_data or {})
        unit = extra.get("measurementAbb") or extra.get("measurementName")
        unit_id = extra.get("unitOfMeasureId")
        if not unit and not unit_id:
            continue

        converted = [
            BankNetSourceAdapter._parse_area_sqft(extra.get(field), unit_abb=unit, unit_id=unit_id)
            for field in ("rawCarpetArea", "rawBuiltupArea")
        ]
        area = next((value for value in converted if value is not None), None)
        if area is None:
            continue
        whole = round(area)
        if (lot.area_sqft, extra.get("carpetAreaSqft"), extra.get("builtupAreaSqft")) == (whole, *converted):
            continue
        candidates += 1
        if not apply:
            print(f"Lot {lot.id} area: {lot.area_sqft} -> {whole}")
            continue

        old_area = lot.area_sqft
        locked = db.query(Property).filter_by(id=lot.id).with_for_update().populate_existing().one()
        if locked.area_sqft != old_area or (locked.extra_data or {}) != extra:
            continue
        locked.area_sqft = whole
        extra["carpetAreaSqft"], extra["builtupAreaSqft"] = converted
        extra["area_source"] = "banknet_api"
        locked.extra_data = extra
        repaired += 1
        if old_area is not None and old_area != whole:
            for row in db.query(Evidence).filter_by(property_id=lot.id, field="area_sqft"):
                if row.extraction_method != "banknet_api" and _read_amount(row.value) == old_area:
                    row.field = "rejected_area_sqft"
                    row.confidence = 0
    print(f"Area candidates: {candidates}. Repaired: {repaired}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with SessionLocal.begin() as db:
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        repair(db, apply=args.apply)
        repair_areas(db, apply=args.apply)
