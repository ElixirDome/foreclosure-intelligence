import re
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from math import ceil
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from app.models import Property, PropertyDocument, Document, PropertyValuation, Evidence

from sqlalchemy import String, and_, case, cast, func, or_, select

from fastapi import HTTPException
from app.schemas import PropertyCreate, ExtractedProperty
from app.services.llm import LLMProvider,generate_property_analysis
from app.services.normalization import create_property_key

from app.services.valuation import record_valuation
from app.services.listing_sources import listing_source_links
from app.services.auction_date import IST_TIMEZONE, get_current_ist_date, get_current_ist_datetime
from app.services.auction_status import PAST_STATES, round_status_payload, round_status_sql

from app.domain.auction_intelligence import (
    calculate_emd_percentage,
    calculate_reserve_price_per_sqft,
    evaluate_auction_assessment,
    MARKET_VALUATION_UNAVAILABLE_MESSAGE,
    FinancialIntelligence,
    AuctionIntelligenceDetails,
    PropertyLegalIntelligence,
)
def get_property_by_id(
    property_id: int,
    db: Session
):
    return get_property_or_404(property_id,db)

def create_property(
    db: Session,
    property_data: PropertyCreate,
    user_id: int
):
    property_key = create_property_key(
        address=property_data.address,
        area_sqft=property_data.area_sqft,
        property_type=property_data.property_type,
        survey_number=property_data.survey_number,
    )

    property = Property(
        **property_data.model_dump(),
        user_id=user_id,
        property_key=property_key,
    )

    db.add(property)
    db.commit()
    db.refresh(property)

    return property

def save_extracted_properties(
    db: Session,
    properties: list[ExtractedProperty],
    user_id: int,
):
    saved_properties = []
    skipped_properties = []
    today_ist = get_current_ist_date()

    for extracted in properties:

        property_key = create_property_key(
            address=extracted.address or "Unknown",
            area_sqft=extracted.area_sqft,
            property_type=extracted.property_type,
            survey_number=extracted.survey_number,
        )

        existing_property = (
            db.query(Property)
            .filter(Property.property_key == property_key)
            .first()
        )

        auction_date = (
            extracted.auction_start.date()
            if extracted.auction_start is not None
            else None
        )

        if existing_property:
            # Re-auction / Rescheduled: if the property has a new future auction date, reactivate it
            if auction_date is not None and auction_date >= today_ist:
                existing_property.auction_date = auction_date
                existing_property.auction_start = extracted.auction_start
                existing_property.auction_end = extracted.auction_end
                existing_property.foreclosure_status = "scheduled"
                if extracted.opening_bid is not None:
                    existing_property.opening_bid = extracted.opening_bid
                    existing_property.reserve_price = extracted.opening_bid
                db.commit()

            skipped_properties.append({
                "property_id": existing_property.id,
                "address": existing_property.address,
                "reason": "duplicate",
            })
            continue

        # Prevent creation of new active property listings from outdated/historical auction notices
        if auction_date is not None and auction_date < today_ist:
            skipped_properties.append({
                "address": extracted.address or "Unknown",
                "auction_date": str(auction_date),
                "reason": "historical_expired_auction_archived",
            })
            continue

        property_obj = Property(
            user_id=user_id,
            address=extracted.address or "Unknown",
            price=extracted.opening_bid,
            area_sqft=(
                int(extracted.area_sqft)
                if extracted.area_sqft is not None
                else None
            ),
            opening_bid=extracted.opening_bid,
            property_type=extracted.property_type,
            survey_number=extracted.survey_number,
            auction_date=auction_date,
            foreclosure_status="scheduled",
            property_key=property_key,
        )

        db.add(property_obj)
        saved_properties.append(property_obj)

    db.commit()

    for property_obj in saved_properties:
        db.refresh(property_obj)

    return {
        "saved": saved_properties,
        "skipped": skipped_properties,
    }

def _has_source_photos():
    return or_(
        cast(Property.property_images, String).notin_(["null", "[]"]),
        select(PropertyDocument.id)
        .join(Document, Document.id == PropertyDocument.document_id)
        .where(PropertyDocument.property_id == Property.id, Document.document_type == "photographs")
        .exists(),
    )


def property_added_window(days: int) -> tuple[datetime, datetime]:
    today = get_current_ist_date()
    start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), IST_TIMEZONE)
    end = datetime.combine(today + timedelta(days=1), datetime.min.time(), IST_TIMEZONE)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def get_property_locations(db: Session, city: str | None) -> dict[str, list[str]]:
    field = func.trim(Property.locality if city else Property.city)
    query = db.query(field).filter(
        Property.extra_data["listing_replaced_by"].as_integer().is_(None),
        field != "",
    )
    if city:
        query = query.filter(func.lower(func.trim(Property.city)) == city.casefold())
    values = {value for (value,) in query.distinct()}
    return {"localities" if city else "cities": sorted(values, key=lambda value: (value.casefold(), value))}


def _contains_pattern(value: str) -> str:
    return "%" + value.replace("~", "~~").replace("%", "~%").replace("_", "~_") + "%"


def get_properties(
    db: Session,
    page: int = 1,
    limit: int = 20,
    search: str | None = None,
    min_price: int | float | None = None,
    max_price: int | float | None = None,
    bedrooms: int | None = None,
    sort_by: str = "id",
    order: str = "asc",
    min_area: int | float | None = None,
    max_area: int | float | None = None,
    min_discount: float | None = None,
    max_discount: float | None = None,
    foreclosure_status: str | None = None,
    auction_date_from: date | None = None,
    auction_date_to: date | None = None,
    property_type: str | None = None,
    city: str | None = None,
    district: str | None = None,
    locality: str | None = None,
    include_expired: bool = False,
    include_terminal: bool = False,
    physical_only: bool = False,
    with_photos: bool = False,
    property_ids: tuple[int, ...] | None = None,
    added_window: tuple[datetime, datetime] | None = None,
    inventory: str | None = None,
    round_filter: str | None = None,
    **kwargs,
):
    """
    Query properties with calculated deal metrics.

    Database-specific SQL expressions live here, while the
    underlying business rules are defined in
    app.domain.deal_analysis.
    """

    query = db.query(Property).filter(Property.extra_data["listing_replaced_by"].as_integer().is_(None))
    status_fields = round_status_sql(get_current_ist_datetime())
    status_code, registration_open, _ = status_fields
    exact_lot = False

    if property_ids is not None:
        query = query.filter(Property.id.in_(property_ids))
    if physical_only:
        query = query.filter(func.lower(Property.possession_type).in_(["physical", "physical possession"]))

    if with_photos:
        query = query.filter(_has_source_photos())

    # Search across address, city, and locality
    if search:
        term = search.strip()
        lot_match = re.fullmatch(r"(?:lot\s+)?#?\s*([0-9]{1,10})", term, re.IGNORECASE)
        if lot_match and int(lot_match[1]) <= 2_147_483_647:
            exact_lot = True
            lot_id = int(lot_match[1])
            original = db.get(Property, lot_id)
            replacement = (original.extra_data or {}).get("listing_replaced_by") if original else None
            query = query.filter(
                Property.id == (replacement or lot_id) if original else Property.property_unique_id == str(lot_id)
            )
        else:
            search_columns = (
                Property.address, Property.property_unique_id, Property.auction_id,
                Property.city, Property.locality, Property.district, Property.state,
            )
            for fragment in dict.fromkeys(term.split()):
                pattern = _contains_pattern(fragment)
                query = query.filter(or_(*(column.ilike(pattern, escape="~") for column in search_columns)))

    # Price filters
    if min_price is not None:
        query = query.filter(Property.reserve_price >= min_price)

    if max_price is not None:
        query = query.filter(Property.reserve_price <= max_price)

    # Property filters
    if bedrooms is not None:
        query = query.filter(Property.bedrooms == bedrooms)

    if min_area is not None:
        query = query.filter(Property.area_sqft >= min_area)

    if max_area is not None:
        query = query.filter(Property.area_sqft <= max_area)

    if added_window is not None:
        start, end = added_window
        query = query.filter(Property.created_at >= start, Property.created_at < end)

    trusted_estimate = (
        select(PropertyValuation.estimated_value)
        .where(
            PropertyValuation.property_id == Property.id,
            PropertyValuation.source == "market_comparables",
            PropertyValuation.valuation_method == "residential_comparable_sales",
        )
        .order_by(PropertyValuation.id.desc())
        .limit(1)
        .scalar_subquery()
    )

    if min_discount is not None:
        query = query.filter(
            trusted_estimate.is_not(None),
            Property.reserve_price.is_not(None),
            trusted_estimate > 0,
            (((trusted_estimate - Property.reserve_price) / trusted_estimate) * 100) >= min_discount,
        )

    if max_discount is not None:
        query = query.filter(
            trusted_estimate.is_not(None),
            Property.reserve_price.is_not(None),
            trusted_estimate > 0,
            (((trusted_estimate - Property.reserve_price) / trusted_estimate) * 100) <= max_discount,
        )

    # Foreclosure status visibility rules:
    # If caller specifies a status, filter to that exact status.
    # Otherwise, hide sold and cancelled properties from active listings.
    if not exact_lot and inventory and inventory != "all":
        if inventory in {"past", "sold"}:
            query = query.filter(status_code.in_(PAST_STATES))
        else:
            query = query.filter(status_code.notin_(PAST_STATES))
        if round_filter == "registration_open":
            query = query.filter(registration_open.is_(True))
        elif round_filter or inventory == "sold":
            status = "sold" if inventory == "sold" else round_filter
            query = query.filter(status_code == ("closed" if status == "outcome_unknown" else status))
    if foreclosure_status is not None and not exact_lot:
        query = query.filter(
            func.lower(Property.foreclosure_status)
            == foreclosure_status.lower()
        )
    elif not inventory and not exact_lot and not include_terminal:
        query = query.filter(
            or_(
                Property.foreclosure_status.is_(None),
                func.lower(Property.foreclosure_status).notin_(["sold", "cancelled", "archived", "expired"]),
            )
        )

    # Auction date visibility rules:
    # If explicit date bounds are passed, honour them.
    # Otherwise, if include_expired is False, restrict to current/future actionable auctions.
    today_ist = get_current_ist_date()
    if auction_date_from is not None:
        query = query.filter(
            Property.auction_date >= auction_date_from
        )
    elif not inventory and not exact_lot and not include_expired:
        today_start = datetime.combine(today_ist, datetime.min.time())
        query = query.filter(
            or_(
                Property.auction_date >= today_ist,
                and_(
                    Property.auction_date.is_(None),
                    Property.auction_end.is_not(None),
                    Property.auction_end >= today_start,
                ),
                and_(
                    Property.auction_date.is_(None),
                    Property.auction_end.is_(None),
                ),
            )
        )

    if auction_date_to is not None:
        query = query.filter(
            Property.auction_date <= auction_date_to
        )

    if property_type is not None:
        pt = property_type.strip().lower()
        if pt == "residential":
            query = query.filter(
                or_(
                    func.lower(Property.property_type).ilike("%residential%"),
                    func.lower(Property.property_type).ilike("%flat%"),
                    func.lower(Property.property_type).ilike("%apartment%"),
                    func.lower(Property.property_type).ilike("%house%"),
                    func.lower(Property.property_type).ilike("%villa%"),
                    func.lower(Property.property_type).ilike("%duplex%"),
                ),
                ~func.lower(Property.property_type).ilike("%commercial%"),
                ~func.lower(Property.property_type).ilike("%industrial%"),
                ~func.lower(Property.property_type).ilike("%shop%"),
                ~func.lower(Property.property_type).ilike("%office%"),
                ~func.lower(Property.property_type).ilike("%factory%"),
                ~func.lower(Property.property_type).ilike("%warehouse%"),
            )
        elif pt == "commercial":
            query = query.filter(
                or_(
                    func.lower(Property.property_type).ilike("%commercial%"),
                    func.lower(Property.property_type).ilike("%industrial%"),
                    func.lower(Property.property_type).ilike("%shop%"),
                    func.lower(Property.property_type).ilike("%office%"),
                    func.lower(Property.property_type).ilike("%factory%"),
                    func.lower(Property.property_type).ilike("%warehouse%"),
                )
            )
        elif pt != "all":
            query = query.filter(
                func.lower(Property.property_type) == pt
            )

    # Location filters
    if city:
        query = query.filter(func.lower(func.trim(Property.city)) == city.strip().lower())
    if locality:
        query = query.filter(Property.locality.ilike(_contains_pattern(locality.strip()), escape="~"))
    if district:
        query = query.filter(
            or_(
                func.lower(Property.district).ilike(f"%{district.strip().lower()}%"),
                func.lower(Property.city).ilike(f"%{district.strip().lower()}%"),
                func.lower(Property.address).ilike(f"%{district.strip().lower()}%"),
            )
        )

    # Pagination count
    total = query.count()

    # Sorting whitelist
    sort_fields = {
        "id": Property.id,
        "price": Property.reserve_price,
        "bedrooms": Property.bedrooms,
        "bathrooms": Property.bathrooms,
        "area_sqft": Property.area_sqft,
    }

    if sort_by not in sort_fields:
        raise ValueError("Invalid sort field")

    if order not in {"asc", "desc"}:
        raise ValueError("Order must be 'asc' or 'desc'")

    sort_column = sort_fields[sort_by]

    if order == "desc":
        query = query.order_by(sort_column.desc().nulls_last(), Property.id.asc())
    else:
        query = query.order_by(sort_column.asc().nulls_last(), Property.id.asc())

    # Pagination
    offset = (page - 1) * limit

    results = (
        query.add_columns(*status_fields)
        .offset(offset)
        .limit(limit)
        .all()
    )

    valuations_by_prop = {}
    if results:
        prop_ids = [p.id for p, *_ in results]
        val_rows = (
            db.query(PropertyValuation.property_id, PropertyValuation.estimated_value)
            .filter(
                PropertyValuation.property_id.in_(prop_ids),
                PropertyValuation.source == "market_comparables",
                PropertyValuation.valuation_method == "residential_comparable_sales",
            )
            .order_by(PropertyValuation.id.asc())
            .all()
        )
        for p_id, est_val in val_rows:
            valuations_by_prop[p_id] = float(est_val)

    properties = []

    for property, *round_values in results:
        res_price = float(property.reserve_price) if property.reserve_price is not None else None
        emd_val = float(property.emd) if getattr(property, "emd", None) is not None else None
        area_val = float(property.area_sqft) if property.area_sqft is not None else None
        emd_pct = calculate_emd_percentage(emd_val, res_price)
        res_psf = calculate_reserve_price_per_sqft(res_price, area_val, bundled_assets=(property.extra_data or {}).get("bundled_assets", False))

        est_val = valuations_by_prop.get(property.id)
        disc_pct = None
        d_score = None
        m_val_status = MARKET_VALUATION_UNAVAILABLE_MESSAGE
        if est_val is not None and res_price is not None and est_val > 0:
            disc_pct = ((est_val - res_price) / est_val) * 100
            d_score = disc_pct - 10.0
            m_val_status = f"Automated comparable valuation: ₹{est_val:,.2f}"

        property_data = {
            "id": property.id,
            "address": property.address,
            "city": property.city,
            "locality": property.locality,
            "price": property.price,
            "bedrooms": property.bedrooms,
            "bathrooms": property.bathrooms,
            "area_sqft": property.area_sqft,
            "auction_date": property.auction_date,
            "foreclosure_status": property.foreclosure_status,
            "auction_round_status": round_status_payload(property, *round_values),
            "opening_bid": property.opening_bid,
            "reserve_price": res_price,
            "emd": emd_val,
            "emd_percentage": emd_pct,
            "reserve_price_per_sqft": res_psf,
            "estimated_value": est_val,
            "property_type": property.property_type,
            "property_sub_type": property.property_sub_type,
            "survey_number": property.survey_number,
            "district": property.district,
            "state": property.state,
            "pincode": property.pincode,
            "bank_name": property.bank_name,
            "branch_name": property.branch_name,
            "possession_type": property.possession_type,
            "auction_start": property.auction_start,
            "auction_end": property.auction_end,
            "emd_deadline": property.emd_deadline,
            "inspection_start": property.inspection_start,
            "inspection_end": property.inspection_end,
            "property_unique_id": property.property_unique_id,
            "auction_id": property.auction_id,
            "property_images": property.property_images or [],
            "listing_url": property.listing_url,
            "extra_data": property.extra_data or {},
            "raw_status": property.raw_status,
            "market_valuation_status": m_val_status,
            "discount_percentage": disc_pct,
            "deal_score": d_score,
        }

        properties.append(property_data)

    pages = ceil(total / limit)

    if properties:
        prop_ids = [item["id"] for item in properties]
        rows = (
            db.query(
                PropertyDocument.property_id,
                Document.id,
                Document.source_name,
                Document.source_url,
                Document.document_type,
                Document.title,
                Document.filename,
                Document.storage_path,
            )
            .join(Document, Document.id == PropertyDocument.document_id)
            .filter(PropertyDocument.property_id.in_(prop_ids))
            .order_by(Document.last_seen_at.desc(), Document.id.desc())
            .all()
        )
        by_prop: dict[int, list] = {}
        for prop_id, doc_id, s_name, s_url, d_type, d_title, d_fname, storage_path in rows:
            by_prop.setdefault(prop_id, []).append({
                "document_id": doc_id,
                "source_name": s_name,
                "source_url": s_url,
                "document_type": d_type,
                "title": d_title,
                "filename": d_fname,
                "has_local_file": bool(storage_path and Path(storage_path).is_file()),
            })
        for item in properties:
            item["sources"] = by_prop.get(item["id"], [])
            item["source_listing_url"], item["source_notice_url"], item["source_search_url"] = listing_source_links(
                item["listing_url"], item["extra_data"], item["sources"]
            )
            item["listing_url"] = item["source_listing_url"]
            ptype = item.get("property_type")
            if ptype:
                low = str(ptype).lower()
                if "commercial" in low:
                    item["property_type"] = "commercial"
                elif any(
                    k in low
                    for k in (
                        "residential",
                        "flat",
                        "apartment",
                        "house",
                        "villa",
                        "duplex",
                    )
                ):
                    item["property_type"] = "residential"

    return {
        "items": properties,
        "page": page,
        "limit": limit,
        "total": total,
        "pages": pages,
    }


def update_property(
    db: Session,
    property: Property,
    update_data: dict
):
    allowed_fields = {
        "address",
        "price",
        "bedrooms",
        "bathrooms",
        "area_sqft",
        "auction_date",
        "foreclosure_status",
        "opening_bid",
        "property_type",
        "survey_number",
    }

    for field, value in update_data.items():
        if field in allowed_fields:
            setattr(property, field, value)

    property.property_key = create_property_key(
        address=property.address,
        area_sqft=property.area_sqft,
        property_type=property.property_type,
        survey_number=property.survey_number,
    )

    try:
        db.commit()
        db.refresh(property)

    except SQLAlchemyError:
        db.rollback()
        raise

    return property

def delete_property(
    db: Session,
    property: Property
):
    db.delete(property)
    db.commit()

def get_property_or_404(# helper function
    property_id: int,
    db: Session
):
    property = (
        db.query(Property)
        .filter(Property.id == property_id)
        .first()
    )

    if property is None:
        raise HTTPException(
            status_code=404,
            detail="Property not found"
        )
    
    return property    
    
# Layer 1 — deterministic
# analyze_property()
# It should always produce the same answer for the same property.

def analyze_property(property: Property):
    """
    Deterministic auction intelligence analysis.
    Eliminates unverified AVM estimates, arbitrary deal scores, and discount ratings.
    Evaluates financial intelligence, operational particulars, legal intelligence, and transparent assessments.
    """
    extra = property.extra_data or {}

    # Financial Intelligence
    reserve_price = float(property.reserve_price) if property.reserve_price is not None else None
    emd = float(property.emd) if getattr(property, "emd", None) is not None else None
    area_sqft = float(property.area_sqft) if property.area_sqft is not None else None
    opening_bid = float(property.opening_bid) if property.opening_bid is not None else None

    emd_percentage = calculate_emd_percentage(emd, reserve_price)
    reserve_psf = calculate_reserve_price_per_sqft(reserve_price, area_sqft, bundled_assets=extra.get("bundled_assets", False))

    borrower_recovery_debt = (
        extra.get("borrowerRecoveryDebt")
        or extra.get("borrowerDues")
    )
    if borrower_recovery_debt:
        borrower_recovery_debt = str(borrower_recovery_debt).strip()

    disclosed_third_party_dues = (
        extra.get("thirdPartyEncumbranceTotal")
        or extra.get("statutoryDues")
    )
    if disclosed_third_party_dues:
        disclosed_third_party_dues = str(disclosed_third_party_dues).strip()

    disclosed_dues = (
        disclosed_third_party_dues
        or borrower_recovery_debt
        or extra.get("outstandingDues")
        or extra.get("dues")
    )
    if disclosed_dues:
        disclosed_dues = str(disclosed_dues).strip()

    area_breakdown = extra.get("areas") if isinstance(extra.get("areas"), dict) else None
    extraction_verified = bool(extra.get("extraction_verified"))
    boundaries = extra.get("boundaries") if isinstance(extra.get("boundaries"), str) else None

    financial_obligations: list[str] = []
    if extra.get("otherObligations"):
        raw_obs = extra.get("otherObligations")
        if isinstance(raw_obs, list):
            financial_obligations.extend(str(o) for o in raw_obs if o)
        elif isinstance(raw_obs, str):
            financial_obligations.append(raw_obs)
    if extra.get("pendingElectricityDues"):
        financial_obligations.append(f"Electricity dues: {extra.get('pendingElectricityDues')}")
    if extra.get("societyMaintenanceDues"):
        financial_obligations.append(f"Society maintenance: {extra.get('societyMaintenanceDues')}")

    financial = FinancialIntelligence(
        reserve_price=reserve_price,
        emd=emd,
        emd_percentage=emd_percentage,
        property_area=area_sqft,
        reserve_price_per_sqft=reserve_psf,
        disclosed_outstanding_dues=disclosed_dues,
        borrower_recovery_debt=borrower_recovery_debt,
        disclosed_third_party_dues=disclosed_third_party_dues,
        area_breakdown=area_breakdown,
        extraction_verified=extraction_verified,
        other_financial_obligations=financial_obligations,
        market_valuation_status=MARKET_VALUATION_UNAVAILABLE_MESSAGE,
    )

    # Operational Auction Intelligence
    contact_parts: list[str] = []
    if extra.get("contactPerson"):
        contact_parts.append(f"Officer: {extra.get('contactPerson')}")
    if extra.get("contactPhone") or extra.get("phone"):
        contact_parts.append(f"Phone: {extra.get('contactPhone') or extra.get('phone')}")
    if extra.get("contactEmail") or extra.get("email"):
        contact_parts.append(f"Email: {extra.get('contactEmail') or extra.get('email')}")
    if extra.get("branchAddress"):
        contact_parts.append(f"Branch: {extra.get('branchAddress')}")
    sp = extra.get("serviceProvider")
    if isinstance(sp, dict) and sp.get("helpdesk"):
        contact_parts.append(f"Portal Helpdesk ({sp.get('name', 'e-Auction')}): {sp.get('helpdesk')}")
    contact_details = " | ".join(contact_parts) if contact_parts else None

    inspection_window = None
    if property.inspection_start or property.inspection_end:
        s_str = property.inspection_start.strftime("%d-%b-%Y %I:%M %p") if property.inspection_start else ""
        e_str = property.inspection_end.strftime("%d-%b-%Y %I:%M %p") if property.inspection_end else ""
        inspection_window = f"{s_str} to {e_str}".strip(" to ")

    platform = extra.get("auctionPlatform")
    if not platform and property.listing_url:
        platform = property.listing_url.split("/")[2] if "://" in property.listing_url else None

    auction = AuctionIntelligenceDetails(
        auction_date=property.auction_date,
        auction_start=property.auction_start,
        auction_end=property.auction_end,
        emd_deadline=property.emd_deadline,
        inspection_start=property.inspection_start,
        inspection_end=property.inspection_end,
        inspection_window=inspection_window,
        auction_status=property.foreclosure_status or "scheduled",
        bank_name=property.bank_name,
        branch_name=property.branch_name,
        contact_details=contact_details,
        auction_platform=platform,
    )

    # Property and Legal Intelligence
    possession_raw = property.possession_type or extra.get("possessionType") or extra.get("possession")
    if possession_raw:
        pos_lower = str(possession_raw).strip().lower()
        if "physical" in pos_lower:
            possession_type = "physical"
        elif "symbolic" in pos_lower:
            possession_type = "symbolic"
        else:
            possession_type = pos_lower
    else:
        possession_type = "not specified"

    disclosed_encumbrances: list[str] = []
    if extra.get("encumbrances"):
        raw_enc = extra.get("encumbrances")
        if isinstance(raw_enc, list):
            disclosed_encumbrances.extend(str(e) for e in raw_enc if e)
        else:
            disclosed_encumbrances.append(str(raw_enc))

    pending_litigation: list[str] = []
    if extra.get("litigation") or extra.get("pendingLitigation"):
        raw_lit = extra.get("litigation") or extra.get("pendingLitigation")
        if isinstance(raw_lit, list):
            pending_litigation.extend(str(l) for l in raw_lit if l)
        else:
            pending_litigation.append(str(raw_lit))

    title_concerns: list[str] = []
    if extra.get("titleConcerns"):
        raw_tc = extra.get("titleConcerns")
        if isinstance(raw_tc, list):
            title_concerns.extend(str(t) for t in raw_tc if t)
        else:
            title_concerns.append(str(raw_tc))

    property_discrepancies: list[str] = []
    if extra.get("discrepancies"):
        raw_disc = extra.get("discrepancies")
        if isinstance(raw_disc, list):
            property_discrepancies.extend(str(d) for d in raw_disc if d)
        else:
            property_discrepancies.append(str(raw_disc))

    missing_documentation: list[str] = []
    bank_conditions: list[str] = []
    if extra.get("customConditions"):
        raw_cc = extra.get("customConditions")
        if isinstance(raw_cc, list):
            bank_conditions.extend(str(c) for c in raw_cc if c)

    legal = PropertyLegalIntelligence(
        possession_type=possession_type,
        disclosed_encumbrances=disclosed_encumbrances,
        pending_litigation=pending_litigation,
        title_concerns=title_concerns,
        property_discrepancies=property_discrepancies,
        missing_documentation=missing_documentation,
        bank_conditions=bank_conditions,
    )

    assessment = evaluate_auction_assessment(
        financial=financial,
        auction=auction,
        legal=legal,
    )

    # Check if automated comparable valuation exists on the property
    estimated_value = None
    discount_amount = None
    discount_percentage = None
    deal_score = None
    potential_upside = None
    if hasattr(property, "valuations") and property.valuations:
        valid_vals = [
            v for v in property.valuations
            if getattr(v, "source", None) == "market_comparables"
            and getattr(v, "valuation_method", None) == "residential_comparable_sales"
        ]
        if valid_vals:
            latest_val = sorted(valid_vals, key=lambda v: getattr(v, "id", 0) or 0)[-1]
            if latest_val.estimated_value:
                estimated_value = float(latest_val.estimated_value)
                if reserve_price and estimated_value > 0:
                    discount_amount = round(estimated_value - reserve_price, 2)
                    discount_percentage = ((estimated_value - reserve_price) / estimated_value) * 100
                    deal_score = discount_percentage - 10.0
                    potential_upside = discount_amount

    return {
        # Financial Intelligence
        "reserve_price": reserve_price,
        "emd": emd,
        "emd_percentage": emd_percentage,
        "area_sqft": area_sqft,
        "reserve_price_per_sqft": reserve_psf,
        "disclosed_outstanding_dues": disclosed_dues,
        "borrower_recovery_debt": borrower_recovery_debt,
        "disclosed_third_party_dues": disclosed_third_party_dues,
        "area_breakdown": area_breakdown,
        "boundaries": boundaries,
        "extraction_verified": extraction_verified,
        "other_financial_obligations": financial_obligations,
        "market_valuation_status": MARKET_VALUATION_UNAVAILABLE_MESSAGE if not estimated_value else f"Automated comparable valuation: ₹{estimated_value:,.2f}",
        # Auction Intelligence
        "auction_date": property.auction_date,
        "auction_start": property.auction_start,
        "auction_end": property.auction_end,
        "emd_deadline": property.emd_deadline,
        "inspection_start": property.inspection_start,
        "inspection_end": property.inspection_end,
        "inspection_window": inspection_window,
        "auction_status": property.foreclosure_status or "scheduled",
        "bank_name": property.bank_name,
        "branch_name": property.branch_name,
        "contact_details": contact_details,
        "auction_platform": platform,
        # Property and Legal Intelligence
        "possession_type": possession_type,
        "disclosed_encumbrances": disclosed_encumbrances,
        "pending_litigation": pending_litigation,
        "title_concerns": title_concerns,
        "property_discrepancies": property_discrepancies,
        "missing_documentation": missing_documentation,
        "bank_conditions": bank_conditions,
        # Transparent Assessment
        "assessment_label": assessment.assessment_label,
        "important_concerns": assessment.important_concerns,
        "missing_information": assessment.missing_information,
        "financial_considerations": assessment.financial_considerations,
        "possession_concerns": assessment.possession_concerns,
        "procedural_considerations": assessment.procedural_considerations,
        "summary": assessment.summary,
        # Legacy fields
        "opening_bid": opening_bid,
        "estimated_value": estimated_value,
        "discount_amount": discount_amount,
        "discount_percentage": discount_percentage,
        "price_per_sqft": reserve_psf,
        "potential_upside": potential_upside,
        "risk_level": 1,
        "deal_rating": None,
        "deal_score": deal_score,
        "valuation_confidence": None,
    }

#It takes those facts and asks the LLM to interpret them.
def analyze_property_with_ai(
    property: Property,
    provider: LLMProvider,
):
    deterministic_analysis = analyze_property(property)

    property_data = {
        "address": property.address,
        "property_type": property.property_type,
            "survey_number": property.survey_number,
        "price": property.price,
        "bedrooms": property.bedrooms,
        "bathrooms": property.bathrooms,
        "area_sqft": property.area_sqft,
        "auction_date": property.auction_date,
        "foreclosure_status": property.foreclosure_status,
        "opening_bid": property.opening_bid,
        "reserve_price": property.reserve_price,
        "emd": property.emd,
        "estimated_value": deterministic_analysis["estimated_value"],
    }

    return generate_property_analysis(
        property_data=property_data,
        analysis_data=deterministic_analysis,
        provider=provider,
    )

def get_property_summary(db: Session):
    status_code, _, _ = round_status_sql(get_current_ist_datetime())
    visible = Property.extra_data["listing_replaced_by"].as_integer().is_(None)
    active_condition = and_(visible, status_code.notin_(PAST_STATES))

    total_properties = (
        db.query(func.count(Property.id)).filter(Property.extra_data["listing_replaced_by"].as_integer().is_(None)).scalar() or 0
    )

    upcoming_auctions = (
        db.query(func.count(Property.id))
        .filter(active_condition)
        .scalar()
        or 0
    )

    residential = (
        db.query(func.count(Property.id))
        .filter(
            active_condition,
            or_(
                func.lower(Property.property_type).ilike("%residential%"),
                func.lower(Property.property_type).ilike("%flat%"),
                func.lower(Property.property_type).ilike("%house%"),
                func.lower(Property.property_type).ilike("%apartment%"),
                func.lower(Property.property_type).ilike("%villa%"),
                func.lower(Property.property_type).ilike("%duplex%"),
            ),
            ~func.lower(Property.property_type).ilike("%commercial%"),
            ~func.lower(Property.property_type).ilike("%industrial%"),
            ~func.lower(Property.property_type).ilike("%shop%"),
            ~func.lower(Property.property_type).ilike("%office%"),
            ~func.lower(Property.property_type).ilike("%factory%"),
            ~func.lower(Property.property_type).ilike("%warehouse%"),
        )
        .scalar()
        or 0
    )

    commercial = (
        db.query(func.count(Property.id))
        .filter(
            active_condition,
            or_(
                func.lower(Property.property_type).ilike("%commercial%"),
                func.lower(Property.property_type).ilike("%industrial%"),
                func.lower(Property.property_type).ilike("%shop%"),
                func.lower(Property.property_type).ilike("%office%"),
                func.lower(Property.property_type).ilike("%factory%"),
                func.lower(Property.property_type).ilike("%warehouse%"),
            ),
        )
        .scalar()
        or 0
    )

    sold = (
        db.query(func.count(Property.id))
        .filter(visible, status_code == "sold")
        .scalar()
        or 0
    )

    return {
        "total_properties": total_properties,
        "upcoming_auctions": upcoming_auctions,
        "properties_with_estimates": 0,
        "residential": residential,
        "commercial": commercial,
        "sold": sold,
        "past_auctions": db.query(func.count(Property.id)).filter(visible, status_code.in_(PAST_STATES)).scalar() or 0,
        "with_photos": db.query(func.count(Property.id)).filter(_has_source_photos()).scalar() or 0,
    }


def archive_expired_properties(
    db: Session,
    as_of_date: date | None = None,
    admin_id: int | None = None,
) -> tuple[int, list[int]]:
    """
    Safely hide/archive all properties whose auction date has expired (strictly before as_of_date, defaults to today).
    Sets foreclosure_status and raw_status to 'archived', preserves all child evidence, valuations, and documents,
    and updates extra_data with audit provenance.
    Returns (count of newly archived properties, list of archived property IDs).
    """
    if as_of_date is None:
        as_of_date = date.today()

    today_start = datetime.combine(as_of_date, datetime.min.time())

    status_code, _, _ = round_status_sql(get_current_ist_datetime())
    expired_props = (
        db.query(Property)
        .add_columns(status_code)
        .filter(
            or_(
                and_(Property.auction_date.is_not(None), Property.auction_date < as_of_date),
                and_(
                    Property.auction_date.is_(None),
                    Property.auction_end.is_not(None),
                    Property.auction_end < today_start,
                ),
            ),
            func.lower(func.coalesce(Property.foreclosure_status, "")) != "archived",
        )
        .all()
    )

    if not expired_props:
        return 0, []

    archived_ids: list[int] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for p, prior_status in expired_props:
        p.foreclosure_status = "archived"
        p.raw_status = "archived"
        extra = dict(p.extra_data or {})
        extra["archived_at"] = now_iso
        extra["archive_reason"] = "expired_auction"
        if prior_status in {"sold", "unsold", "cancelled"}:
            extra["statusBeforeArchival"] = prior_status
        if admin_id:
            extra["archived_by_admin_id"] = admin_id
        p.extra_data = extra
        archived_ids.append(p.id)

    db.flush()
    db.commit()
    return len(archived_ids), archived_ids


def delete_expired_properties(
    db: Session,
    as_of_date: date | None = None,
    hard_delete: bool = False,
    admin_id: int | None = None,
) -> int:
    """
    Handle expired properties. Defaults to safe archiving/hiding rather than permanent deletion.
    If hard_delete=True is explicitly requested, permanently deletes property records and cascades child records.
    Returns the count of affected properties.
    """
    if as_of_date is None:
        as_of_date = date.today()

    if not hard_delete:
        count, _ = archive_expired_properties(db, as_of_date=as_of_date, admin_id=admin_id)
        return count

    today_start = datetime.combine(as_of_date, datetime.min.time())
    expired_props = (
        db.query(Property)
        .filter(
            or_(
                and_(Property.auction_date.is_not(None), Property.auction_date < as_of_date),
                and_(
                    Property.auction_date.is_(None),
                    Property.auction_end.is_not(None),
                    Property.auction_end < today_start,
                ),
            )
        )
        .all()
    )

    if not expired_props:
        return 0

    expired_ids = [p.id for p in expired_props]

    # Delete foreign key references in child tables
    db.query(Evidence).filter(Evidence.property_id.in_(expired_ids)).delete(synchronize_session=False)
    db.query(PropertyValuation).filter(PropertyValuation.property_id.in_(expired_ids)).delete(synchronize_session=False)
    db.query(PropertyDocument).filter(PropertyDocument.property_id.in_(expired_ids)).delete(synchronize_session=False)

    deleted_count = (
        db.query(Property)
        .filter(Property.id.in_(expired_ids))
        .delete(synchronize_session=False)
    )

    db.commit()
    return deleted_count
