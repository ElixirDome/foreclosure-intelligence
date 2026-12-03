from datetime import datetime, timedelta, timezone
import re
from typing import NamedTuple
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit

from bs4 import BeautifulSoup
from requests import RequestException

from app.ingestion.source_security import UnsafeSourceURL, safe_get, validate_source_url

PORTAL_SEARCH_URLS = {
    "baanknet": "https://baanknet.com/property-listing",
    "mstc": "https://web.mstcecommerce.com/auctionhome/propsearch/property_search.jsp",
    "c1": "https://www.bankeauctions.com/",
    "ibapi": "https://ibapi.in/",
}
NOTICE_TYPES = {"auction_notice", "sale_notice", "corrigendum"}


def _source_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        parsed = urlsplit(validate_source_url(value))
    except UnsafeSourceURL:
        return None
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        return None
    if parsed.hostname in {"example.com", "localhost", "127.0.0.1"}:
        return None
    return value


def is_banknet_snapshot(extra_data: dict | None) -> bool:
    extra = extra_data or {}
    return bool(extra.get("propertyDetailId") or extra.get("auction_terms_source") == "banknet_api")


class ListingSourceLinks(NamedTuple):
    listing: str | None
    notice: str | None
    search: str | None


def auction_portal_reference(property_id: str | None, auction_id: str | None) -> tuple[str, str] | None:
    if property_id:
        return "Bank Property ID", property_id
    if auction_id and not auction_id.startswith("pnb:"):
        return "Auction ID", auction_id
    return None


def _is_bank_notice_download(url: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.hostname in {"pnb.bank.in", "www.pnb.bank.in", "pnbindia.in", "www.pnbindia.in"}
        and parsed.path.lower() in {"/viewtendereauction.aspx", "/downloadprocess.aspx"}
        and any(field.casefold() == "fileid" and value for field, value in parse_qsl(parsed.query))
    )


def _is_notice_url(url: str) -> bool:
    parsed = urlsplit(url)
    return (
        ".pdf" in unquote(parsed.path).lower()
        or any(".pdf" in value.lower() for values in parse_qs(parsed.query).values() for value in values)
        or _is_bank_notice_download(url)
    )


def _notice_destination(url: str) -> str:
    if not _is_bank_notice_download(url):
        return url
    parsed = urlsplit(url)
    # PNB publishes base64 IDs that can include a literal plus sign.
    query = urlencode(parse_qsl(parsed.query.replace("+", "%2B"), keep_blank_values=True))
    return parsed._replace(query=query).geturl()


def _url_identity(url: str) -> tuple:
    parsed = urlsplit(url)
    return (parsed.hostname or "").removeprefix("www."), parsed.path.rstrip("/").lower(), parse_qs(parsed.query)


def _named_portal(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.casefold()
    for key, aliases in (
        ("baanknet", ("baanknet", "psb alliance")),
        ("mstc", ("mstc",)),
        ("c1", ("c1 india", "bankeauctions.com")),
        ("ibapi", ("ibapi",)),
    ):
        if any(alias in name for alias in aliases):
            return PORTAL_SEARCH_URLS[key]
    return None


def portal_named_in_notice(text: str) -> str | None:
    for line in text.splitlines():
        if re.search(r"through|website|web portal|service provider|auction platform|https?://", line, re.I):
            if portal := _named_portal(line):
                return portal
    return None


def is_document_listing_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    value = value.strip()
    path = unquote(urlsplit(value).path).rstrip("/").casefold() if _source_url(value) else value.split("?", 1)[0]
    return bool(re.fullmatch(r"/documents/\d+/file", path) or (
        _source_url(value) and (_is_notice_url(value) or urlsplit(value).hostname == "cdn.baanknet.com")
    ))


def exact_listing_candidate(value: object, search: str | None = None) -> str | None:
    url = _source_url(value)
    if not url or is_document_listing_url(url):
        return None
    _, path, query = _url_identity(url)
    if path in {"", "/auction", "/auctions", "/eauction", "/eauction.aspx", "/property-listing",
                "/properties", "/listings", "/search", "/login", "/register", "/eauction-psb/x-login"} and not query:
        return None
    if search and _url_identity(url) == _url_identity(search):
        return None
    return url


def verify_original_listing(candidate: object, portal: str, reference: str) -> str | None:
    url = exact_listing_candidate(candidate, portal)
    if not url or not reference or _url_identity(url)[0] != _url_identity(portal)[0]:
        return None
    try:
        with safe_get(url, timeout=8, max_bytes=2 * 1024 * 1024) as response:
            final = exact_listing_candidate(response.url, portal)
            if (
                not final or _url_identity(final)[0] != _url_identity(portal)[0]
                or "html" not in response.headers.get("Content-Type", "").lower()
                or response.content.startswith(b"%PDF-")
            ):
                return None
            if _url_identity(final) != _url_identity(url) and reference.casefold() not in unquote(final).casefold():
                return None
            soup = BeautifulSoup(response.text, "html.parser")
            title = soup.title.get_text(strip=True).casefold() if soup.title else ""
            if re.search(r"access denied|forbidden|not found|login|sign in|captcha", title):
                return None
            identity = rf"(?<![\w-]){re.escape(reference)}(?![\w-])"
            if not re.search(identity, soup.get_text(" ", strip=True), re.IGNORECASE):
                return None
            return final
    except (RequestException, UnsafeSourceURL):
        return None


def separate_saved_listing(listing_url: object, extra: dict) -> str | None:
    """Move misplaced document URLs into notice or document provenance."""
    if is_document_listing_url(listing_url):
        if _source_url(listing_url) and _is_notice_url(listing_url):
            extra.setdefault("noticeUrl", listing_url)
        else:
            extra.setdefault("legacyDocumentUrl", listing_url)
        return None
    return exact_listing_candidate(listing_url, _source_url(extra.get("portalSearchUrl")))


def listing_source_links(
    listing_url: str | None, extra_data: dict | None, documents=(),
) -> ListingSourceLinks:
    extra = extra_data or {}
    saved = _source_url(listing_url)
    provider = extra.get("serviceProvider")
    search = _source_url(extra.get("portalSearchUrl"))
    if search and is_document_listing_url(search):
        search = None
    search = search or _named_portal(extra.get("auctionPlatform")) or (
        _named_portal(provider.get("name")) if isinstance(provider, dict) else None
    )
    if not search and (is_banknet_snapshot(extra) or (saved and _named_portal(urlsplit(saved).hostname) == PORTAL_SEARCH_URLS["baanknet"])):
        search = PORTAL_SEARCH_URLS["baanknet"]
    notice = None
    for candidate in (_source_url(extra.get("noticeUrl")), saved):
        if candidate and _is_notice_url(candidate) and not any(
            document.get("source_url") == candidate and document.get("document_type") not in NOTICE_TYPES
            for document in documents
        ):
            notice = _notice_destination(candidate)
            break

    if notice is None:
        for document in documents:
            if document.get("document_type") not in NOTICE_TYPES:
                continue
            source = _source_url(document.get("source_url"))
            if document.get("has_local_file") and document.get("document_id"):
                notice = f"/documents/{document['document_id']}/file"
            elif source and (not search or _url_identity(source) != _url_identity(search)):
                notice = _notice_destination(source)
            if notice:
                break

    # A publisher's ID or an old constructed URL does not prove that the detail page opens.
    listing = exact_listing_candidate(extra.get("verifiedListingUrl"), search)
    if extra.get("listingVerificationStatus") in {"blocked", "stale", "generic", "unavailable"}:
        listing = None
    checked_at = extra.get("listingVerifiedAt")
    if listing and checked_at:
        try:
            if datetime.now(timezone.utc) - datetime.fromisoformat(checked_at) > timedelta(days=1):
                listing = None
        except (ValueError, TypeError):
            listing = None
    if listing:
        parsed = urlsplit(listing)
        # Known non-detail destinations must never be promoted to the listing action.
        if (
            listing == notice or any(document.get("source_url") == listing
                                     and document.get("document_type") in NOTICE_TYPES for document in documents)
            or (search and _url_identity(listing)[0] != _url_identity(search)[0])
        ):
            listing = None
        elif parsed.hostname in {"baanknet.com", "www.baanknet.com"}:
            parts = parsed.path.strip("/").split("/")
            valid_paths = (
                ("property-detail", str(extra.get("propertyDetailId") or "")),
                ("auction-detail", str(extra.get("auctionId") or "")),
            )
            if tuple(parts[:2]) not in valid_paths:
                listing = None

    return ListingSourceLinks(listing, notice, search if not listing else None)
