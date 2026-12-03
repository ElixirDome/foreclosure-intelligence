"""
BankNet (baanknet.com) property ingestion via official listing API.

Endpoint (discovered via browser Network):
  POST https://baanknet.com/api/v1/auction/detail/auction-listing

Response hits use Elasticsearch shape:
  data.data[]._index == "psba_auction_property"
  data.data[]._source == property + auction fields + documents
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
import re
from typing import Any

import requests

from app.ingestion.base import SourceAdapter, SourceDocument
from app.ingestion.cancellation import check_ingestion_cancelled
from app.services.document_classification import classify_auction_document, select_primary_sale_notice
from app.services.listing_sources import listing_source_links, verify_original_listing

LISTING_URL = "https://baanknet.com/api/v1/auction/detail/auction-listing"
CDN_BASE = "https://cdn.baanknet.com"
PORTAL_SEARCH_URL = "https://baanknet.com/property-listing"

PROPERTY_TYPE_RESIDENTIAL = 1
PROPERTY_TYPE_COMMERCIAL = 2

STATUS_FILTERS = (
    "upcoming",
    "live",
)

AUCTION_STATUS_TO_FORECLOSURE = {
    "upcoming": "upcoming",
    "live": "active",
    "completed": "closed",
    "closed": "closed",
    "ended": "closed",
    "unsold": "unsold",
    "sold": "sold",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}


class BankNetSourceAdapter(SourceAdapter):
    """
    Fetch auction properties from BankNet listing API and map to
    Property + Document payloads for run_ingestion.
    """

    def __init__(
        self,
        *,
        city_id: int | None = None,
        property_type_ids: list[int] | None = None,
        auction_statuses: list[str] | None = None,
        limit: int = 50,
        max_pages: int = 5,
        upcoming_within_days: int = 30,
        timeout: int = 30,
        download_documents: bool = True,
    ):
        self.city_id = city_id
        self.property_type_ids = property_type_ids or [
            PROPERTY_TYPE_RESIDENTIAL,
            PROPERTY_TYPE_COMMERCIAL,
        ]
        self.auction_statuses = auction_statuses or list(STATUS_FILTERS)
        self.limit = limit
        self.max_pages = max_pages
        self.upcoming_within_days = upcoming_within_days
        self.timeout = timeout
        self.download_documents = download_documents

        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Origin": "https://baanknet.com",
                "Referer": "https://baanknet.com/property-listing",
            }
        )

    def fetch(self) -> list[dict[str, Any]]:
        horizon = (
            datetime.now(timezone.utc)
            + timedelta(days=self.upcoming_within_days)
        ).isoformat().replace("+00:00", "Z")

        seen: set[str] = set()
        items: list[dict[str, Any]] = []

        for status in self.auction_statuses:
            for type_id in self.property_type_ids:
                page = 1
                total_pages = None
                while page <= self.max_pages:
                    check_ingestion_cancelled()
                    if total_pages is not None and page > total_pages:
                        break

                    body: dict[str, Any] = {
                        "auctionStatus": status,
                        "limit": self.limit,
                        "sort": {"type": "closest"},
                        # BankNet pagination: currentPage in response
                        "page": page,
                        "currentPage": page,
                        "search": {
                            "propertyTypeId": type_id,
                            "upcomingWithinDays": horizon,
                        },
                    }
                    if self.city_id is not None:
                        body["search"]["cityId"] = self.city_id

                    try:
                        resp = self.session.post(
                            LISTING_URL,
                            json=body,
                            timeout=self.timeout,
                        )
                        resp.raise_for_status()
                        payload = resp.json()
                    except Exception as exc:
                        print(
                            f"BankNet listing failed "
                            f"status={status} type={type_id} page={page}: {exc}"
                        )
                        break

                    hits = self._extract_hits(payload)
                    meta = self._extract_page_meta(payload)
                    if meta.get("total_pages") is not None:
                        total_pages = int(meta["total_pages"])

                    if not hits:
                        break

                    new_on_page = 0
                    for hit in hits:
                        source = hit.get("_source") or hit
                        key = self._item_key(source)
                        if key in seen:
                            continue
                        seen.add(key)
                        hit["_banknet_filter_status"] = status
                        items.append(hit)
                        new_on_page += 1

                    print(
                        f"BankNet status={status} typeId={type_id} "
                        f"page={page}/{total_pages or '?'}: "
                        f"{len(hits)} hits, {new_on_page} new "
                        f"(total≈{meta.get('total', '?')})"
                    )

                    # Stop at last page from API metadata
                    if total_pages is not None and page >= total_pages:
                        break
                    if len(hits) < self.limit:
                        break
                    page += 1

        print(f"BankNet fetch total unique items: {len(items)}")
        return items

    @staticmethod
    def _extract_page_meta(payload: Any) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if not isinstance(payload, dict):
            return meta
        data = payload.get("data")
        if isinstance(data, dict):
            meta["total"] = (
                data.get("total")
                or data.get("recordsTotal")
                or data.get("totalRecords")
                or data.get("recordsFiltered")
            )
            meta["total_pages"] = (
                data.get("total_pages")
                or data.get("totalPages")
                or data.get("pages")
            )
        elif isinstance(data, list):
            meta["total"] = len(data)
            meta["total_pages"] = 1
        return meta

    @staticmethod
    def _extract_hits(payload: Any) -> list[dict]:
        if not isinstance(payload, dict):
            return []
        data = payload.get("data")
        if isinstance(data, dict):
            inner = data.get("data")
            if isinstance(inner, list):
                return [h for h in inner if isinstance(h, dict)]
        if isinstance(data, list):
            return [h for h in data if isinstance(h, dict)]
        return []

    @staticmethod
    def _item_key(source: dict) -> str:
        asset = source.get("propertyUniqueId") or source.get("propertyDetailId") or id(source)
        return f"{asset}:{source.get('auctionId') or ''}"

    @staticmethod
    def _extract_image_urls(source: dict) -> list[str]:
        """Normalize known BankNet photo fields; never fabricate image URLs."""
        candidates = []
        for key in ("propertyImages", "propertyImage", "propertyImageList", "imageUrls", "images", "propertyPhotos", "photoGallery", "imagePath", "imageUrl", "propertyPhoto"):
            value = source.get(key)
            if value:
                candidates.extend(value if isinstance(value, list) else [value])
        for attachment in source.get("auctionDocuments") or []:
            if not isinstance(attachment, dict):
                continue
            filename = attachment.get("filename") or attachment.get("filepath") or attachment.get("filePath") or ""
            if re.search(r"\.(?:jpe?g|png|webp|gif|avif)(?:[?#]|$)", str(filename), re.IGNORECASE):
                if classify_auction_document(attachment.get("description"), filename)["document_type"] == "photographs":
                    candidates.append(attachment)
        urls: list[str] = []
        for item in candidates:
            if isinstance(item, dict):
                item = item.get("url") or item.get("imageUrl") or item.get("filepath") or item.get("filePath") or item.get("path") or item.get("src")
            if not isinstance(item, str):
                continue
            value = item.strip()
            if not value:
                continue
            if value.startswith("//"):
                value = "https:" + value
            elif not value.startswith(("https://", "http://")):
                if ":" in value.split("/", 1)[0]:
                    continue
                value = f"{CDN_BASE}/{value.lstrip('/')}"
            if re.search(r"\.pdf(?:[?#]|$)", value, re.IGNORECASE):
                continue
            if value.startswith("https://") and value not in urls:
                urls.append(value)
        return urls[:12]

    def extract(self, item: dict) -> dict | None:
        source = item.get("_source") if isinstance(item, dict) else None
        if not isinstance(source, dict):
            source = item if isinstance(item, dict) else None
        if not source:
            return None

        address = (source.get("address") or "").strip()
        if not address:
            heading = (source.get("propertyHeading") or "").strip()
            locality = (source.get("locality") or "").strip()
            city = (source.get("cityName") or "").strip()
            address = heading or ", ".join(p for p in (locality, city) if p)
        if not address:
            return None

        heading = (source.get("propertyHeading") or "").strip()
        measurement_abb = source.get("measurementAbb")
        measurement_name = source.get("measurementName")
        unit_id = source.get("unitOfMeasureId")

        carpet_area = self._parse_area_sqft(
            source.get("carpetAreaSqft"),
            unit_abb=measurement_abb,
            unit_id=unit_id,
            text_hint=heading,
        )
        builtup_area = self._parse_area_sqft(
            source.get("builtupAreaSqft"),
            unit_abb=measurement_abb,
            unit_id=unit_id,
            text_hint=heading,
        )
        area = carpet_area if carpet_area is not None else builtup_area

        # Portal financial fields are independent. Malformed or non-finite values stay empty.
        def amount(raw: Any) -> float | None:
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                return None
            return value if math.isfinite(value) and value > 0 else None

        reserve_price = amount(source.get("reservePrice"))
        emd = amount(source.get("emd"))
        increment_amount = amount(source.get("incrementPrice") or source.get("bidIncrement"))
        opening_bid = amount(source.get("openingBid"))

        # Dates & Times
        auction_start = self._parse_datetime(source.get("auctionFrom"))
        auction_end = self._parse_datetime(source.get("auctionTo"))
        registration_start = self._parse_datetime(source.get("registrationFrom"))
        registration_end = self._parse_datetime(source.get("registrationTo"))
        auction_time = auction_start or auction_end
        auction_date = auction_time.date() if auction_time else self._parse_date(
            source.get("auctionFrom") or source.get("auctionTo")
        )

        raw_status = source.get("auctionStatus")
        filter_status = item.get("_banknet_filter_status")
        foreclosure = self._map_status(raw_status, filter_status)
        sale_outcome = str(source.get("auctionOutcome") or "").strip().lower()
        registration_status = str(source.get("registrationStatus") or "").strip().lower()

        prop_type = source.get("propertyType")
        if isinstance(prop_type, str):
            prop_type = prop_type.strip().lower() or None
        else:
            prop_type = None

        prop_sub_type = source.get("propertySubType")
        if isinstance(prop_sub_type, str):
            prop_sub_type = prop_sub_type.strip() or None
        else:
            prop_sub_type = None

        unique = source.get("propertyUniqueId")

        inspection_start = self._parse_datetime(source.get("inspectionFrom"))
        inspection_end = self._parse_datetime(source.get("inspectionTo"))
        emd_deadline = self._parse_datetime(source.get("emdSubmissionDeadline"))
        property_images = self._extract_image_urls(source)
        property_detail_id = source.get("propertyDetailId")

        # Resolve primary notice PDF from auctionDocuments strictly (never selects photos or land records)
        auction_docs = source.get("auctionDocuments") or []
        primary_notice_url, notice_classification = select_primary_sale_notice(auction_docs, CDN_BASE)

        cadastral_parcel = self._extract_cadastral_number(address, heading)

        extra_data = {
            "inspectionFrom": source.get("inspectionFrom"),
            "inspectionTo": source.get("inspectionTo"),
            "emdSubmissionDeadline": source.get("emdSubmissionDeadline"),
            "propertyDetailId": property_detail_id,
            "auction_terms_source": "banknet_api",
            "noticeUrl": primary_notice_url,
            "portalSearchUrl": PORTAL_SEARCH_URL,
            "measurementAbb": measurement_abb,
            "measurementName": measurement_name,
            "unitOfMeasureId": unit_id,
            "rawCarpetArea": source.get("carpetAreaSqft"),
            "rawBuiltupArea": source.get("builtupAreaSqft"),
            "auctionId": source.get("auctionId"),
            "propertyImages": property_images,
            "propertyHeading": heading,
            "projectName": source.get("projectName"),
            "furnishedStatus": source.get("furnishedStatus"),
            "typeOfAction": source.get("typeOfAction"),
            "branchAddress": source.get("branchAddress"),
            "carpetAreaSqft": carpet_area,
            "builtupAreaSqft": builtup_area,
            "rawAuctionStatus": raw_status,
            "auctionTimezone": "Asia/Kolkata",
            "confirmedSaleOutcome": sale_outcome if sale_outcome in {"sold", "unsold"} else None,
            "verifiedRegistrationStart": registration_start.isoformat(timespec="seconds") if registration_start else None,
            "verifiedRegistrationEnd": registration_end.isoformat(timespec="seconds") if registration_end else None,
            "verifiedRegistrationStatus": registration_status if registration_status in {"open", "closed"} else None,
        }
        candidate = source.get("listingUrl") or source.get("propertyUrl")
        extra_data["verifiedListingUrl"] = candidate
        exact_candidate = listing_source_links(None, extra_data).listing
        verified = verify_original_listing(exact_candidate, PORTAL_SEARCH_URL, str(unique or source.get("auctionId") or "")) if exact_candidate else None
        extra_data["verifiedListingUrl"] = verified
        extra_data["listingVerifiedAt"] = datetime.now(timezone.utc).isoformat() if verified else None
        extra_data["listingVerificationStatus"] = "verified" if verified else "unavailable"

        return {
            "address": address,
            "city": (source.get("cityName") or None),
            "locality": (source.get("locality") or "").strip() or None,
            "district": (source.get("districtName") or None),
            "state": (source.get("stateName") or None),
            "pincode": (str(source.get("pincode")).strip() if source.get("pincode") else None),
            "area_sqft": int(round(area)) if area is not None else None,
            "opening_bid": opening_bid,
            "reserve_price": reserve_price,
            "emd": emd,
            "increment_amount": increment_amount,
            "auction_start": auction_start,
            "auction_end": auction_end,
            "auction_date": auction_date,
            "foreclosure_status": foreclosure,
            "raw_status": str(raw_status) if raw_status is not None else None,
            "property_type": prop_type,
            "property_sub_type": prop_sub_type,
            "possession_type": source.get("propertyPossessionType"),
            "survey_number": cadastral_parcel,
            "bank_name": source.get("propertyBankName"),
            "branch_name": source.get("branchName"),
            "property_unique_id": str(unique) if unique is not None else None,
            "auction_id": str(source.get("auctionId")) if source.get("auctionId") is not None else None,
            "property_images": property_images,
            "inspection_start": inspection_start,
            "inspection_end": inspection_end,
            "emd_deadline": emd_deadline,
            "listing_url": verified,
            "possession": source.get("propertyPossessionType"),
            "extra_data": extra_data,
        }

    def get_documents(self, item: dict) -> list[SourceDocument]:
        source = item.get("_source") if isinstance(item, dict) else None
        if not isinstance(source, dict):
            return []

        bank = source.get("propertyBankName") or "BankNet"
        unique = source.get("propertyUniqueId") or source.get("auctionId")
        detail_id = source.get("propertyDetailId")
        title = source.get("propertyHeading") or f"BankNet {unique}"

        docs: list[SourceDocument] = []
        auction_docs = source.get("auctionDocuments") or []

        for doc in auction_docs:
            check_ingestion_cancelled()
            if not isinstance(doc, dict):
                continue
            filepath = doc.get("filepath") or ""
            filename = doc.get("filename") or "auction.pdf"
            if not filepath:
                continue
            url = filepath
            if not filepath.startswith("http"):
                url = f"{CDN_BASE}/{filepath.lstrip('/')}"

            content: bytes | str = b""
            if self.download_documents:
                try:
                    r = self.session.get(url, timeout=self.timeout)
                    r.raise_for_status()
                    content = r.content
                except Exception as exc:
                    print(f"BankNet document download failed {url}: {exc}")
                    content = b""

            doc_desc = doc.get("description") or title
            classification = classify_auction_document(doc_desc, filename)

            docs.append(
                SourceDocument(
                    source_name=str(bank).strip() or "BankNet",
                    source_url=url,
                    document_type=classification["document_type"],
                    title=doc_desc,
                    filename=filename,
                    mime_type="application/pdf",
                    content=content,
                )
            )

        primary_doc_url = None
        for doc in docs:
            if doc.source_url and doc.source_url.startswith("http"):
                primary_doc_url = doc.source_url
                break
        listing_url = primary_doc_url or PORTAL_SEARCH_URL

        if not docs:
            docs.append(
                SourceDocument(
                    source_name=str(bank).strip() or "BankNet",
                    source_url=listing_url,
                    document_type="auction_listing",
                    title=title,
                    filename=None,
                    mime_type="text/html",
                    content=title or listing_url,
                )
            )

        return docs

    def get_evidence(self, item: dict) -> list[dict]:
        source = item.get("_source") if isinstance(item, dict) else None
        if not isinstance(source, dict):
            return []

        evidence: list[dict] = []
        pairs = [
            ("reserve_price", source.get("reservePrice"), "reservePrice"),
            ("emd", source.get("emd"), "emd"),
            ("opening_bid", source.get("openingBid"), "openingBid"),
            ("increment_amount", source.get("incrementPrice") or source.get("bidIncrement"), "incrementPrice"),
            ("address", source.get("address"), "address"),
            ("property_type", source.get("propertyType"), "propertyType"),
            ("auction_date", source.get("auctionFrom"), "auctionFrom"),
            ("auction_end", source.get("auctionTo"), "auctionTo"),
            ("emd_deadline", source.get("emdSubmissionDeadline"), "emdSubmissionDeadline"),
            (
                "possession",
                source.get("propertyPossessionType"),
                "propertyPossessionType",
            ),
            ("bank_name", source.get("propertyBankName"), "propertyBankName"),
            ("branch_name", source.get("branchName"), "branchName"),
        ]
        for field, value, key in pairs:
            if value is None or value == "":
                continue
            evidence.append(
                {
                    "field": field,
                    "value": str(value),
                    "source_text": f"{key}: {value}",
                    "extraction_method": "banknet_api",
                    "confidence": 0.95,
                    "page_number": None,
                }
            )
        return evidence

    @staticmethod
    def _extract_cadastral_number(address: str, heading: str | None = None) -> str | None:
        """
        Extract genuine Cadastral parcel numbers (Khasra No., Survey No., Gat No., CTS No., Plot No.)
        from property address and legal description text.
        Never conflates internal bank asset/loan tracking codes with revenue parcel identifiers.
        """
        combined = f"{address} {heading or ''}"
        # 1. Khasra No (Northern/Central India: RJ, UP, MP, HR, PB, DL)
        khasra_match = re.search(
            r'(?:Khasra\s*(?:No\.?|Nos?\.?|Number)?\s*[:\-]?\s*)([0-9\/\,\s\-]+(?:\([^\)]+\))?)',
            combined,
            re.IGNORECASE,
        )
        if khasra_match:
            val = khasra_match.group(0).strip().rstrip(",.-")
            if len(val) <= 60:
                return val

        # 2. Survey No (Southern/Western India: MH, GJ, KA, TN, AP, TS, KL)
        survey_match = re.search(
            r'(?:Survey\s*(?:No\.?|Nos?\.?|Number)?\s*[:\-]?\s*)([0-9\/\,\s\-]+(?:\([^\)]+\))?)',
            combined,
            re.IGNORECASE,
        )
        if survey_match:
            val = survey_match.group(0).strip().rstrip(",.-")
            if len(val) <= 60:
                return val

        # 3. Gat No / CTS No (Western India: MH, Goa, GJ)
        gat_match = re.search(
            r'(?:(?:Gat|CTS|C\.T\.S\.)\s*(?:No\.?|Nos?\.?|Number)?\s*[:\-]?\s*)([0-9\/\,\s\-]+)',
            combined,
            re.IGNORECASE,
        )
        if gat_match:
            val = gat_match.group(0).strip().rstrip(",.-")
            if len(val) <= 40:
                return val

        # 4. Plot No (Specific clean parcel identifier)
        plot_match = re.search(
            r'(?:Plot\s*(?:No\.?|Nos?\.?|Number)?\s*[:\-]?\s*)([A-Za-z0-9\/\,\s\-]+)',
            combined,
            re.IGNORECASE,
        )
        if plot_match:
            val = plot_match.group(0).strip().rstrip(",.-")
            if len(val) <= 40 and not any(kw in val.lower() for kw in ("situated", "measuring", "bounded", "facing")):
                return val

        return None

    @staticmethod
    def _parse_area_sqft(
        raw_area: Any,
        unit_abb: str | None = None,
        unit_id: Any = None,
        text_hint: str | None = None,
    ) -> float | None:
        """
        Normalize property area to square feet based on unit of measure metadata and text hints.
        Prevents raw square meter/yard metrics from being directly stored as sq ft.
        """
        if raw_area is None:
            return None
        try:
            val = float(str(raw_area).replace(",", "").strip())
        except (TypeError, ValueError):
            return None
        if not math.isfinite(val) or val <= 0:
            return None

        def factor(label: str) -> float | None:
            label = label.lower()
            if re.search(r"\b(?:sq(?:uare)?[. ]*(?:m(?:et(?:re|er)s?|tr|t)?|sqm))\b", label):
                return 10.76391
            if re.search(r"\b(?:sq(?:uare)?[. ]*(?:yards?|yds?)|gaj)\b", label):
                return 9.0
            if re.search(r"\bacres?\b", label):
                return 43_560.0
            if re.search(r"\bhectares?\b", label):
                return 107_639.1
            if re.search(r"\bsq(?:uare)?[. ]*(?:ft|feet|foot)\b", label):
                return 1.0
            return None

        # IDs observed in BaankNet's own unit metadata. Its area field names can
        # contain "Sqft" even when the underlying unit is acres or square yards.
        unit_factors = {"1": 1.0, "2": 10.76391, "3": 43_560.0, "4": 107_639.1, "5": 9.0}
        conversion = factor(unit_abb or "") or unit_factors.get(str(unit_id)) or factor(text_hint or "")
        if conversion is None:
            return None
        converted = val * conversion
        return round(converted, 2) if math.isfinite(converted) else None

    @staticmethod
    def _parse_area(raw: Any) -> float | None:
        return BankNetSourceAdapter._parse_area_sqft(raw, unit_abb="sq ft")

    @staticmethod
    def _parse_datetime(raw: Any) -> datetime | None:
        if not raw or ":" not in str(raw):
            return None
        text = str(raw).strip()
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
            return parsed
        except ValueError:
            try:
                return datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None

    @staticmethod
    def _parse_date(raw: Any) -> date | None:
        if not raw:
            return None
        text = str(raw).strip()
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            return datetime.fromisoformat(text).date()
        except ValueError:
            try:
                return datetime.strptime(text[:10], "%Y-%m-%d").date()
            except ValueError:
                return None

    @staticmethod
    def _map_status(api_status: Any, filter_status: str | None) -> str:
        if api_status is not None:
            key = str(api_status).lower().strip()
            if key in AUCTION_STATUS_TO_FORECLOSURE:
                return AUCTION_STATUS_TO_FORECLOSURE[key]
        if filter_status:
            mapped = AUCTION_STATUS_TO_FORECLOSURE.get(
                str(filter_status).lower().strip()
            )
            if mapped:
                return mapped
        return "scheduled"
