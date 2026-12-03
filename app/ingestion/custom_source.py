"""Admin-configured HTML listing source with declarative extraction rules.

Supported rules are CSS item_selector plus regexes for opening bid, reserve,
and EMD. This adapter intentionally does not execute user-supplied code.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.ingestion.base import SourceAdapter, SourceDocument
from app.ingestion.source_security import safe_get
from app.services.listing_sources import is_document_listing_url, verify_original_listing


def _money(text: str, pattern: str | None) -> float | None:
    if not pattern or not text:
        return None
    match = re.search(pattern, text, flags=re.I)
    if not match or not match.groups():
        return None
    raw = match.group(1).replace(",", "").replace("₹", "").strip()
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


class CustomHtmlSourceAdapter(SourceAdapter):
    def __init__(self, name: str, listing_url: str, rules: dict | None = None):
        self.name = name
        self.listing_url = listing_url
        self.rules = rules or {}

    def fetch(self) -> list[Any]:
        response = safe_get(
            self.listing_url,
            timeout=20,
            headers={"User-Agent": "ForeclosureIntelligence/1.0"},
        )
        try:
            page_text = response.text
            soup = BeautifulSoup(page_text, "html.parser")
            cards = soup.select(
                self.rules.get("item_selector") or "article, .property, tr"
            )
            if not cards:
                return [{"html": page_text, "url": self.listing_url}]

            limit = int(self.rules.get("limit") or 40)
            items = []
            for card in cards[:limit]:
                link = card.find("a", href=True)
                items.append(
                    {
                        "html": str(card),
                        "text": card.get_text(" ", strip=True),
                        "url": (
                            urljoin(self.listing_url, link["href"])
                            if link
                            else self.listing_url
                        ),
                        "title": card.get_text(" ", strip=True)[:180],
                        "link_label": link.get_text(" ", strip=True) if link else "",
                    }
                )
            return items
        finally:
            response.close()

    def extract(self, item: Any) -> dict:
        text = item.get("text") or BeautifulSoup(
            item.get("html") or "", "html.parser"
        ).get_text(" ", strip=True)
        opening_bid = _money(text, self.rules.get("opening_bid"))
        reserve = _money(text, self.rules.get("reserve"))
        emd = _money(text, self.rules.get("emd"))
        property_ref = re.search(r"\b(?:bank\s+)?property\s+id\s*[:#]?\s*([\w-]+)", text, re.I)
        auction_ref = re.search(r"\bauction\s+id\s*[:#]?\s*([\w-]+)", text, re.I)
        property_id = property_ref[1] if property_ref else None
        auction_id = auction_ref[1] if auction_ref else None
        candidate = item.get("url")
        extra = {"portalSearchUrl": self.listing_url}
        if is_document_listing_url(candidate) and re.search(r"\b(?:auction\s+notice|sale\s+notice|notice\s+pdf)\b",
                                                               item.get("link_label") or "", re.I):
            extra["noticeUrl"] = candidate
        verified = verify_original_listing(candidate, self.listing_url, property_id or auction_id or "")
        if verified:
            extra.update(verifiedListingUrl=verified, listingVerifiedAt=datetime.now(timezone.utc).isoformat())
        else:
            extra["verifiedListingUrl"] = None
        return {
            "address": (item.get("title") or text[:240] or "Unknown listing").strip(),
            "reserve_price": reserve,
            "opening_bid": opening_bid,
            "emd": emd,
            # Keep the legacy price field aligned to an explicitly extracted
            # opening bid, never silently copy the reserve price into it.
            "price": opening_bid,
            "property_unique_id": property_id,
            "auction_id": auction_id,
            "listing_url": verified,
            "extra_data": extra,
            "source_url": candidate or self.listing_url,
            "source_name": self.name,
        }

    def get_documents(self, item: Any) -> list[SourceDocument]:
        html = item.get("html") or ""
        if is_document_listing_url(item.get("url")):
            return []
        return [
            SourceDocument(
                source_name=self.name,
                source_url=item.get("url") or self.listing_url,
                document_type="listing_page",
                content=html,
                title=item.get("title"),
                mime_type="text/html",
            )
        ]
