from concurrent.futures import CancelledError
from app.ingestion.cancellation import check_ingestion_cancelled
import logging
import time
from sqlalchemy import String, cast, func
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.ingestion.document_ingest import ingest_document
from app.services.listing_sources import is_banknet_snapshot, separate_saved_listing
from app.services.live_events import broker
from app.models import (
    Evidence,
    IngestionRun,
    Property,
    PropertyDocument,
)
from app.services.normalization import create_property_key

logger = logging.getLogger(__name__)


def _evidence_value(evidence):
    if isinstance(evidence, dict):
        return evidence

    return {
        "field": evidence.field,
        "value": evidence.value,
        "page_number": evidence.page_number,
        "source_text": evidence.source_text,
        "extraction_method": evidence.extraction_method,
        "confidence": evidence.confidence,
        "document_chunk_id": getattr(
            evidence,
            "document_chunk_id",
            None,
        ),
    }


def _normalize_document_payload(document_data):
    """Accept SourceDocument, dict, or dict-like from adapters."""
    if hasattr(document_data, "__dataclass_fields__"):
        return {
            "source_name": document_data.source_name,
            "source_url": document_data.source_url,
            "document_type": document_data.document_type,
            "content": document_data.content,
            "title": document_data.title,
            "filename": document_data.filename,
            "mime_type": document_data.mime_type,
            "storage_path": document_data.storage_path,
        }
    return document_data


def _reconcile_property_from_source(property_obj: Property, property_data: dict) -> None:
    """Apply newer non-null source facts to an existing canonical property."""
    if not property_obj.city and property_data.get("city"):
        property_obj.city = property_data["city"]

    if not property_obj.locality and property_data.get("locality"):
        property_obj.locality = property_data["locality"]

    if (property_data.get("extra_data") or {}).get("auction_terms_source") == "banknet_api":
        # Replace the portal snapshot together so an omitted bid or deadline cannot
        # retain an OCR estimate or a value from an earlier auction.
        for field in (
            "reserve_price", "emd", "opening_bid", "area_sqft", "auction_date",
            "auction_start", "auction_end", "emd_deadline", "inspection_start",
            "inspection_end", "increment_amount",
        ):
            setattr(property_obj, field, property_data.get(field))
        property_obj.price = property_data.get("opening_bid")
        for field in ("address", "city", "locality", "district", "state", "pincode", "property_type", "property_sub_type", "possession_type"):
            if property_data.get(field):
                setattr(property_obj, field, property_data[field])

    new_status = property_data.get("foreclosure_status")
    if new_status and new_status != property_obj.foreclosure_status:
        property_obj.foreclosure_status = new_status

    opening_bid = property_data.get("opening_bid")
    if opening_bid is not None:
        property_obj.opening_bid = opening_bid
        if property_obj.price is None:
            property_obj.price = opening_bid

    # Only explicit reserve_price/emd fields update these bank terms.
    # An opening bid is deliberately not treated as a reserve price.
    reserve_price = property_data.get("reserve_price")
    if reserve_price is not None:
        property_obj.reserve_price = reserve_price

    emd = property_data.get("emd")
    if emd is not None:
        property_obj.emd = emd

    auction_date = property_data.get("auction_date")
    if auction_date is not None:
        property_obj.auction_date = auction_date

    increment_amount = property_data.get("increment_amount")
    if increment_amount is not None:
        property_obj.increment_amount = increment_amount

    if property_data.get("auction_start") is not None:
        property_obj.auction_start = property_data["auction_start"]

    if property_data.get("auction_end") is not None:
        property_obj.auction_end = property_data["auction_end"]

    if property_data.get("possession_type"):
        property_obj.possession_type = property_data["possession_type"]

    if property_data.get("property_sub_type"):
        property_obj.property_sub_type = property_data["property_sub_type"]

    if property_data.get("district") and not property_obj.district:
        property_obj.district = property_data["district"]

    if property_data.get("state") and not property_obj.state:
        property_obj.state = property_data["state"]

    if property_data.get("pincode") and not property_obj.pincode:
        property_obj.pincode = property_data["pincode"]

    if property_data.get("bank_name") and not property_obj.bank_name:
        property_obj.bank_name = property_data["bank_name"]

    if property_data.get("branch_name") and not property_obj.branch_name:
        property_obj.branch_name = property_data["branch_name"]

    if property_data.get("raw_status"):
        property_obj.raw_status = property_data["raw_status"]

    area_sqft = property_data.get("area_sqft")
    if area_sqft is not None:
        property_obj.area_sqft = area_sqft

    survey_number = property_data.get("survey_number")
    if survey_number:
        # Update if unset or previously polluted by bank asset tracking ID
        if not property_obj.survey_number or property_obj.survey_number == property_obj.property_unique_id:
            property_obj.survey_number = survey_number

    for field in ("property_unique_id", "auction_id", "property_images", "inspection_start", "inspection_end", "emd_deadline", "listing_url"):
        value = property_data.get(field)
        if value not in (None, [], ""):
            if field == "listing_url" and isinstance(value, str) and "view-property" in value:
                continue
            setattr(property_obj, field, value)

    if property_data.get("extra_data"):
        existing_extra = dict(property_obj.extra_data or {})
        if is_banknet_snapshot(property_data["extra_data"]):
            existing_extra.pop("extraction_verified", None)
        existing_extra.update(property_data["extra_data"])
        property_obj.extra_data = existing_extra


def save_ingested_properties(
    db: Session,
    properties: list[dict],
    user_id: int,
    ingestion_run_id: int,
):
    """
    Persist properties, linking each to universally ingested documents.

    Document path (Phase 2):
        SourceDocument → Document + extracted_text + DocumentChunk[]
    Property path (unchanged for now):
        structured fields → Property + Evidence
    """
    saved = []
    skipped = []
    failed_documents = []

    for item in properties:
        check_ingestion_cancelled()
        property_data = item["property"]
        extra = dict(property_data.get("extra_data") or {})
        if "listing_url" in property_data:
            property_data = {**property_data, "listing_url": separate_saved_listing(property_data["listing_url"], extra)}
        if extra:
            property_data = {**property_data, "extra_data": extra}
        documents = item.get("documents") or []
        evidence_items = item.get("evidence", [])

        property_key = create_property_key(
            address=property_data["address"],
            area_sqft=property_data.get("area_sqft"),
            property_type=property_data.get("property_type"),
            survey_number=property_data.get("survey_number"),
        )

        # Multi-Tier Deduplication Matcher
        property_obj = None

        # Tier 1: Source Bank Asset Tracking Match (property_unique_id + bank_name or propertyDetailId)
        unique_id = property_data.get("property_unique_id")
        bank_name = property_data.get("bank_name")
        extra_incoming = property_data.get("extra_data") or {}
        incoming_detail_id = extra_incoming.get("propertyDetailId")

        if incoming_detail_id:
            property_obj = (
                db.query(Property)
                .filter(cast(Property.extra_data["propertyDetailId"].as_string(), String) == str(incoming_detail_id))
                .order_by((Property.auction_id == property_data.get("auction_id")).desc().nulls_last(),
                          Property.auction_date.desc().nulls_last(), Property.id.desc())
                .first()
            )

        if not property_obj and unique_id and bank_name:
            property_obj = (
                db.query(Property)
                .filter(
                    Property.property_unique_id == str(unique_id),
                    func.lower(Property.bank_name) == func.lower(bank_name),
                )
                .order_by((Property.auction_id == property_data.get("auction_id")).desc().nulls_last(),
                          Property.auction_date.desc().nulls_last(), Property.id.desc())
                .first()
            )

        # Tier 2: Canonical Property Key Match (address + area + type + cadastral survey)
        if not property_obj:
            property_obj = (
                db.query(Property)
                .filter(Property.property_key == property_key)
                .first()
            )

        # Tier 3: Bank + City + Cadastral Parcel Number (Khasra No / Survey No)
        cadastral_num = property_data.get("survey_number")
        city_name = property_data.get("city")
        if not property_obj and bank_name and city_name and cadastral_num and len(cadastral_num) > 3:
            property_obj = (
                db.query(Property)
                .filter(
                    func.lower(Property.bank_name) == func.lower(bank_name),
                    func.lower(Property.city) == func.lower(city_name),
                    Property.survey_number == cadastral_num,
                )
                .first()
            )

        next_round = None
        incoming_auction_id = property_data.get("auction_id")
        if property_obj and (
            incoming_auction_id
            and (property_obj.auction_id or (
                extra_incoming.get("confirmedAuctionRound") is True
                and property_obj.auction_date and property_data.get("auction_date")
                and property_data["auction_date"] > property_obj.auction_date
            ))
            and incoming_auction_id != property_obj.auction_id
            and (is_banknet_snapshot(extra_incoming) or extra_incoming.get("confirmedAuctionRound") is True)
            and bank_name and property_obj.bank_name
            and bank_name.casefold() == property_obj.bank_name.casefold()
            and (property_obj.property_unique_id == str(unique_id) or (property_obj.property_key or "").split(":auction:")[0] == property_key)
        ):
            # A different official auction ID is a distinct round. A date change
            # with the same ID updates the published schedule in place.
            property_key = f"{property_key}:auction:{incoming_auction_id}"
            existing_round = db.query(Property).filter(Property.property_key == property_key).first()
            if existing_round is None:
                incoming_date = property_data.get("auction_date")
                if incoming_date and property_obj.auction_date and incoming_date < property_obj.auction_date:
                    next_round = property_obj
                else:
                    property_data["extra_data"] = {**extra_incoming, "previousAuctionRoundId": property_obj.id}
            property_obj = existing_round

        if property_obj:
            existing_extra = property_obj.extra_data or {}
            clean_extra = dict(existing_extra)
            sanitized = separate_saved_listing(property_obj.listing_url, clean_extra)
            if sanitized != property_obj.listing_url:
                property_obj.listing_url = sanitized
                property_obj.extra_data = existing_extra = clean_extra
            if (
                extra_incoming.get("verifiedScheduleRevision") and property_data.get("auction_end")
                and property_obj.property_key == property_key
                and bank_name and property_obj.bank_name
                and bank_name.casefold() == property_obj.bank_name.casefold()
                and not existing_extra.get("listing_replaced_by")
                and not is_banknet_snapshot(existing_extra)
            ):
                for field in ("auction_date", "auction_start", "auction_end", "emd_deadline"):
                    if property_data.get(field) is not None:
                        setattr(property_obj, field, property_data[field])
                if property_obj.foreclosure_status in {"closed", "completed", "expired", "archived"}:
                    property_obj.foreclosure_status = "scheduled"
                if property_obj.raw_status in {"closed", "completed", "expired", "archived"}:
                    property_obj.raw_status = None
                property_obj.extra_data = {**existing_extra, "verifiedScheduleRevision": extra_incoming["verifiedScheduleRevision"]}
                reason = "updated_verified_schedule"
            elif existing_extra.get("listing_replaced_by") or (
                not is_banknet_snapshot(extra_incoming)
                and (is_banknet_snapshot(existing_extra) or existing_extra.get("reviewed_notice_id")
                     or existing_extra.get("verifiedScheduleRevision"))
            ):
                reason = "kept_reviewed_listing"
            else:
                _reconcile_property_from_source(property_obj, property_data)
                reason = "updated_existing_property"
            skipped.append({"property_id": property_obj.id, "address": property_obj.address, "reason": reason})
        else:
            property_obj = Property(
                user_id=user_id,
                address=property_data["address"],
                city=property_data.get("city"),
                locality=property_data.get("locality"),
                district=property_data.get("district"),
                state=property_data.get("state"),
                pincode=property_data.get("pincode"),
                area_sqft=property_data.get("area_sqft"),
                opening_bid=property_data.get("opening_bid"),
                reserve_price=property_data.get("reserve_price"),
                emd=property_data.get("emd"),
                increment_amount=property_data.get("increment_amount"),
                price=property_data.get("opening_bid"),
                property_type=property_data.get("property_type"),
                property_sub_type=property_data.get("property_sub_type"),
                possession_type=property_data.get("possession_type"),
                survey_number=property_data.get("survey_number"),
                auction_date=property_data.get("auction_date"),
                auction_start=property_data.get("auction_start"),
                auction_end=property_data.get("auction_end"),
                foreclosure_status=(
                    property_data.get("foreclosure_status") or "scheduled"
                ),
                raw_status=property_data.get("raw_status"),
                bank_name=property_data.get("bank_name"),
                branch_name=property_data.get("branch_name"),
                property_unique_id=property_data.get("property_unique_id"),
                auction_id=property_data.get("auction_id"),
                property_images=property_data.get("property_images"),
                inspection_start=property_data.get("inspection_start"),
                inspection_end=property_data.get("inspection_end"),
                emd_deadline=property_data.get("emd_deadline"),
                listing_url=property_data.get("listing_url"),
                property_key=property_key,
                extra_data=property_data.get("extra_data"),
            )

            try:
                with db.begin_nested():
                    db.add(property_obj)
                    db.flush()
                saved.append(property_obj)
                if next_round and not (next_round.extra_data or {}).get("previousAuctionRoundId"):
                    next_round.extra_data = {**(next_round.extra_data or {}), "previousAuctionRoundId": property_obj.id}
            except IntegrityError:
                # Another worker may have inserted the same canonical key
                # after our initial lookup. Reuse that row instead of failing
                # the entire ingestion run or creating a duplicate.
                property_obj = (
                    db.query(Property)
                    .filter(Property.property_key == property_key)
                    .first()
                )
                if property_obj is None:
                    raise
                _reconcile_property_from_source(property_obj, property_data)
                skipped.append({
                    "property_id": property_obj.id,
                    "address": property_obj.address,
                    "reason": "concurrent_duplicate_upsert",
                })

        for document_data in documents:
            check_ingestion_cancelled()
            payload = _normalize_document_payload(document_data)
            try:
                with db.begin_nested():
                    # 1. Document-specific page association:
                    # Check if document_data or payload has its own extracted pages
                    doc_pages = None
                    if isinstance(document_data, dict):
                        doc_pages = document_data.get("pages")
                    elif hasattr(document_data, "pages"):
                        doc_pages = getattr(document_data, "pages", None)

                    if not doc_pages and isinstance(payload, dict):
                        doc_pages = payload.get("pages")

                    # Only reuse item pages if this is a single 1-to-1 document association
                    if not doc_pages and len(documents) == 1 and item.get("pages"):
                        doc_pages = item.get("pages")

                    ingest_result = ingest_document(
                        db,
                        payload,
                        pages=doc_pages,
                    )
                    document = ingest_result["document"]

                    existing_relationship = (
                        db.query(PropertyDocument)
                        .filter(
                            PropertyDocument.property_id == property_obj.id,
                            PropertyDocument.document_id == document.id,
                        )
                        .first()
                    )

                    if not existing_relationship:
                        property_document = PropertyDocument(
                            property_id=property_obj.id,
                            document_id=document.id,
                            relationship_type=payload.get(
                                "document_type",
                                document.document_type,
                            ),
                        )
                        try:
                            with db.begin_nested():
                                db.add(property_document)
                                db.flush()
                        except IntegrityError:
                            # The unique (property_id, document_id) constraint is the
                            # final guard if concurrent workers attach the same doc.
                            pass

                    # Run canonical schema-enforced notice extraction (timelines, areas, encumbrances, Evidence)
                    try:
                        if document.extracted_text:
                            from app.services.notice_extraction import apply_notice_extraction_to_db
                            apply_notice_extraction_to_db(
                                db,
                                document,
                                property_ids=[property_obj.id],
                            )
                    except Exception as ext_exc:
                        logger.warning(
                            "Canonical notice extraction skipped for Doc #%s / Property #%s: %s",
                            document.id, property_obj.id, ext_exc,
                        )

                    # Evidence belongs to the property + document.
                    for raw_evidence in evidence_items:
                        evidence_data = _evidence_value(raw_evidence)

                        existing_evidence = (
                            db.query(Evidence)
                            .filter(
                                Evidence.property_id == property_obj.id,
                                Evidence.document_id == document.id,
                                Evidence.field == evidence_data["field"],
                                Evidence.value == str(evidence_data["value"]),
                                Evidence.page_number
                                == evidence_data.get("page_number"),
                            )
                            .first()
                        )

                        if existing_evidence:
                            continue

                        db.add(
                            Evidence(
                                property_id=property_obj.id,
                                document_id=document.id,
                                document_chunk_id=evidence_data.get(
                                    "document_chunk_id"
                                ),
                                field=evidence_data["field"],
                                value=str(evidence_data["value"]),
                                page_number=evidence_data.get("page_number"),
                                source_text=evidence_data.get("source_text"),
                                extraction_method=evidence_data.get(
                                    "extraction_method"
                                ),
                                confidence=evidence_data.get("confidence"),
                            )
                        )
            except CancelledError:
                raise
            except Exception as exc:
                doc_title = (
                    (payload.get("title") or payload.get("source_url") or "unknown_doc")
                    if "payload" in locals() and isinstance(payload, dict)
                    else "unknown_doc"
                )
                logger.error(
                    "Document ingestion failed for '%s' on Property #%s: %s",
                    doc_title, property_obj.id, exc, exc_info=True,
                )
                failed_documents.append({
                    "document": doc_title,
                    "property_id": property_obj.id,
                    "error": str(exc),
                })

    ingestion_run = (
        db.query(IngestionRun)
        .filter(IngestionRun.id == ingestion_run_id)
        .first()
    )

    if ingestion_run:
        ingestion_run.items_created = len(saved)
        ingestion_run.items_skipped = len(skipped)

    check_ingestion_cancelled()
    db.commit()

    if saved or skipped:
        from app.services.cache import cache
        cache.invalidate_prefix("property:")

    # Emit real-time events strictly after successful database commit
    now = time.time()
    for prop in saved:
        broker.publish(
            "property_created",
            {
                "property_id": prop.id,
                "action": "created",
                "address": prop.address,
                "city": prop.city,
                "locality": prop.locality,
                "property_type": prop.property_type,
                "reserve_price": float(prop.reserve_price) if prop.reserve_price is not None else None,
                "emd": float(prop.emd) if prop.emd is not None else None,
                "opening_bid": float(prop.opening_bid) if prop.opening_bid is not None else None,
                "auction_date": prop.auction_date.isoformat() if prop.auction_date else None,
                "foreclosure_status": prop.foreclosure_status or "scheduled",
                "survey_number": prop.survey_number,
                "area_sqft": prop.area_sqft,
                "ingestion_run_id": ingestion_run_id,
                "timestamp": now,
            },
        )

    for skip in skipped:
        if skip.get("reason") in ("updated_existing_property", "concurrent_duplicate_upsert"):
            prop_id = skip["property_id"]
            prop = db.query(Property).filter(Property.id == prop_id).first()
            if prop:
                broker.publish(
                    "property_updated",
                    {
                        "property_id": prop.id,
                        "action": "updated",
                        "address": prop.address,
                        "city": prop.city,
                        "locality": prop.locality,
                        "property_type": prop.property_type,
                        "reserve_price": float(prop.reserve_price) if prop.reserve_price is not None else None,
                        "emd": float(prop.emd) if prop.emd is not None else None,
                        "opening_bid": float(prop.opening_bid) if prop.opening_bid is not None else None,
                        "auction_date": prop.auction_date.isoformat() if prop.auction_date else None,
                        "foreclosure_status": prop.foreclosure_status or "scheduled",
                        "survey_number": prop.survey_number,
                        "area_sqft": prop.area_sqft,
                        "ingestion_run_id": ingestion_run_id,
                        "timestamp": now,
                    },
                )

    for property_obj in saved:
        db.refresh(property_obj)

    if saved or any(s.get("reason") in ("updated_existing_property", "concurrent_duplicate_upsert") for s in skipped):
        from app.services.cache import cache
        cache.invalidate_prefix("property:")

    return {
        "saved": saved,
        "skipped": skipped,
        "failed_documents": failed_documents,
    }

