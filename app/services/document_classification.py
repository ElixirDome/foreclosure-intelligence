"""
Domain document classification for SARFAESI and Indian bank foreclosure auctions.
Categorizes uploaded files into:
- sale_notice (Official SARFAESI Auction Sale Notice)
- tender_terms (Terms & Conditions, Tender Documents, Annexures)
- record_of_rights (ROR, Khatiyan, Patta, Jamabandi, 7/12)
- photographs (Site / Valuation Photographs)
- title_deed (Sale Deed, Conveyance, Chain Deeds)
- possession_notice (Rule 8(1) Possession Notice)
- demand_notice (Section 13(2) Demand Notice)
- valuation_report (Chartered Engineer / Valuation Report)
- corrigendum (Auction Extension / Rescheduling Notice)
"""

import re
from typing import TypedDict


class DocumentClassification(TypedDict):
    document_type: str
    display_label: str
    language: str  # "english", "vernacular", "unspecified"
    is_sale_notice: bool
    is_upside_down: bool


VERNACULAR_KEYWORDS = [
    "hindi", "gujarati", "telugu", "tamil", "odia", "oriya", "marathi",
    "bengali", "kannada", "punjabi", "malayalam", "vernacular",
    "dainik", "jagran", "amar ujala", "andhra jyothi", "eenadu",
    "sakshi", "dinamalar", "daily thanthi", "lokmat", "samaja", "sambad"
]


def classify_auction_document(
    title: str | None,
    filename: str | None = None,
) -> DocumentClassification:
    combined = f"{title or ''} {filename or ''}".lower().strip()

    # 1. Detect language
    is_english = any(kw in combined for kw in ("english", "eng", "toi", "financial express", "business line", "the hindu", "tribune"))
    is_vernacular = any(kw in combined for kw in VERNACULAR_KEYWORDS)

    if is_vernacular and not is_english:
        lang = "vernacular"
    elif is_english:
        lang = "english"
    else:
        lang = "english"

    # 2. Check for Record of Rights (ROR) / Land Revenue Records
    if re.search(r'\b(ror|record\s*of\s*rights?|khatiyan|patta|jamabandi|7\s*/\s*12|satbara|khata|adangal|pahani|chitta)\b', combined):
        return {
            "document_type": "record_of_rights",
            "display_label": f"Record of Rights (ROR / Land Record)",
            "language": "vernacular" if ("tradex" in combined or is_vernacular) else lang,
            "is_sale_notice": False,
            "is_upside_down": "ror" in combined and "tradex" in combined,  # Flag known upside-down ROR scan (Lot 1006)
        }

    # 3. Check for Site Photographs / Valuation Photos
    if re.search(r'\b(photo|photos|photograph|photographs|image|images|pic|picture|site\s*photos?)\b', combined):
        return {
            "document_type": "photographs",
            "display_label": "Site / Property Photographs",
            "language": "unspecified",
            "is_sale_notice": False,
            "is_upside_down": False,
        }

    # 4. Check for Possession Notice (SARFAESI Rule 8(1))
    if re.search(r'\b(possession\s*notice|symbolic\s*possession|physical\s*possession)\b', combined):
        return {
            "document_type": "possession_notice",
            "display_label": f"Possession Notice ({lang.title()})",
            "language": lang,
            "is_sale_notice": False,
            "is_upside_down": False,
        }

    # 5. Check for Demand Notice (SARFAESI Sec 13(2))
    if re.search(r'\b(demand\s*notice|13\s*\(\s*2\s*\))\b', combined):
        return {
            "document_type": "demand_notice",
            "display_label": f"Demand Notice ({lang.title()})",
            "language": lang,
            "is_sale_notice": False,
            "is_upside_down": False,
        }

    # 6. Check for Corrigendum / Date Extension
    if re.search(r'\b(corrigendum|extension|postponement|amendment)\b', combined):
        return {
            "document_type": "corrigendum",
            "display_label": f"Corrigendum / Extension Notice ({lang.title()})",
            "language": lang,
            "is_sale_notice": True,
            "is_upside_down": False,
        }

    # 7. Check for Tender Terms & Conditions / Bid Annexures
    if re.search(r'\b(terms\s*(?:and|&)\s*conditions?|t\s*&\s*c|tender\s*doc|annexure|bid\s*form|procedure|instruction)\b', combined):
        return {
            "document_type": "tender_terms",
            "display_label": f"Tender Terms & Conditions ({lang.title()})",
            "language": lang,
            "is_sale_notice": False,
            "is_upside_down": False,
        }

    # 8. Check for Title Deed / Sale Deed
    if re.search(r'\b(sale\s*deed|title\s*deed|conveyance|lease\s*deed|mutation)\b', combined):
        return {
            "document_type": "title_deed",
            "display_label": f"Title / Sale Deed ({lang.title()})",
            "language": lang,
            "is_sale_notice": False,
            "is_upside_down": False,
        }

    # 9. Check for Valuation Report
    if re.search(r'\b(valuation|valuation\s*report|valuer|engineer\s*report)\b', combined):
        return {
            "document_type": "valuation_report",
            "display_label": "Valuation Report",
            "language": lang,
            "is_sale_notice": False,
            "is_upside_down": False,
        }

    # 10. Check for Genuine Sale Notice / Auction Notice / Paper Publication
    if re.search(r'\b(sale\s*notice|auction\s*notice|e\s*[-_]?\s*auction|eauction|paper\s*pub|publication|paper|notice\s*for\s*sale|\bsn\b)\b', combined):
        return {
            "document_type": "sale_notice",
            "display_label": f"Official Sale Notice ({lang.title()})",
            "language": lang,
            "is_sale_notice": True,
            "is_upside_down": False,
        }

    # Default fallback: If notice or tender in text
    if "notice" in combined or "tender" in combined:
        return {
            "document_type": "sale_notice",
            "display_label": f"Auction Sale Notice ({lang.title()})",
            "language": lang,
            "is_sale_notice": True,
            "is_upside_down": False,
        }

    # If completely unrecognized auxiliary document
    return {
        "document_type": "supporting_document",
        "display_label": f"Supporting Auction Document ({lang.title()})",
        "language": lang,
        "is_sale_notice": False,
        "is_upside_down": False,
    }


def select_primary_sale_notice(
    auction_docs: list[dict],
    cdn_base: str = "https://cdn.baanknet.com",
) -> tuple[str | None, DocumentClassification | None]:
    """
    Strictly selects the genuine SARFAESI Sale Notice PDF from a list of attached auction documents.
    Rank order:
    1. Genuine sale_notice in English
    2. Genuine sale_notice in Vernacular / other
    3. Corrigendum / Extension notice
    Returns (None, None) if only auxiliary documents (photos, ROR, terms, deeds) are uploaded.
    Never misclassifies site photographs or land revenue records as a sale notice.
    """
    classified = []
    for doc in auction_docs:
        if not isinstance(doc, dict):
            continue
        fp = doc.get("filepath") or ""
        if not fp:
            continue
        url = fp if fp.startswith("http") else f"{cdn_base}/{fp.lstrip('/')}"
        desc = doc.get("description") or ""
        fn = doc.get("filename") or ""
        c = classify_auction_document(desc, fn)
        classified.append((url, c, desc, fn))

    # Priority 1: Genuine sale_notice in English
    for url, c, desc, fn in classified:
        if c["is_sale_notice"] and c["document_type"] == "sale_notice" and c["language"] == "english":
            return url, c

    # Priority 2: Any genuine sale_notice
    for url, c, desc, fn in classified:
        if c["is_sale_notice"] and c["document_type"] == "sale_notice":
            return url, c

    # Priority 3: Corrigendum
    for url, c, desc, fn in classified:
        if c["document_type"] == "corrigendum":
            return url, c

    return None, None

