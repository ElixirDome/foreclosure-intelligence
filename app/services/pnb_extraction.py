import re
from datetime import datetime
from decimal import Decimal
from app.services.auction_date import extract_latest_auction_date


def _parse_date(text: str):
    # 1. Use authoritative date intelligence distinguishing auction dates from notice/deed dates
    verified_date = extract_latest_auction_date(text)
    if verified_date:
        return verified_date

    # 2. Prefer explicit auction date label
    match = re.search(
        r"(?:Auction\s*Date|Date\s*(?:&|and|/)?\s*Time\s*of\s*(?:E-?)?Auction|Date\s*of\s*Auction)"
        r"\s*[:\-]?\s*(\d{2}[./-]\d{2}[./-]\d{4})",
        text,
        re.IGNORECASE,
    )
    if not match:
        # 3. Date followed by auction hours (e.g. 27/10/2026 From 11AM or @11:00)
        match = re.search(
            r"(\d{2}[./-]\d{2}[./-]\d{4})\s*(?:From|@|Between|to)\s*\d{1,2}(?::\d{2})?\s*(?:AM|PM)",
            text,
            re.IGNORECASE,
        )

    if not match:
        # 4. Fallback: match first date, but skip obvious non-auction dates (sale deeds, demand notices 13(2))
        for m in re.finditer(r"(\d{2}[./-]\d{2}[./-]\d{4})", text):
            prefix = text[max(0, m.start() - 40):m.start()].lower()
            if any(bad in prefix for bad in ("sale deed", "deed no", "13(2)", "demand notice", "registered on")):
                continue
            match = m
            break

    if not match:
        return None

    date_text = match.group(1).replace("/", ".").replace("-", ".")

    try:
        return datetime.strptime(date_text, "%d.%m.%Y").date()
    except ValueError:
        return None


def _parse_area_sqft(text: str):
    # Prefer Super Built-up / Super Area in Sq Mtrs when both Plinth and Super Area are listed
    super_sqm = re.search(
        r"Super\s+(?:Built[\s-]*up\s+)?Area\s*[:\-]?\s*(\d[\d,.]*)\s*(?:[\d:]+\s*[AP]M\s*)?Sq\.?\s*M(?:tr|eter|etre)?",
        text,
        re.IGNORECASE,
    )
    if super_sqm:
        value = float(super_sqm.group(1).replace(",", ""))
        return round(value * 10.7639)

    # Generic Square metres
    match = re.search(
        r"(\d[\d,.]*)\s*Sq\.?\s*M(?:tr|eter|etre)?",
        text,
        re.IGNORECASE,
    )

    if match:
        value = float(match.group(1).replace(",", ""))
        return round(value * 10.7639)

    # Square feet
    match = re.search(
        r"(\d[\d,.]*)\s*Sq\.?\s*(?:Ft|Feet)",
        text,
        re.IGNORECASE,
    )

    if match:
        return round(float(match.group(1).replace(",", "")))

    # Square yards
    match = re.search(
        r"(\d[\d,.]*)\s*(?:Sq\.?\s*Yards?|Square\s*Yards?)",
        text,
        re.IGNORECASE,
    )

    if match:
        value = float(match.group(1).replace(",", ""))
        return round(value * 9)

    # Kanal and Marla (North Indian / Punjab land measurement)
    match = re.search(
        r"(\d+)\s*Kanal(?:s)?(?:\s*(?:and\s*)?(\d+(?:\.\d+)?)\s*Marla(?:s)?)?",
        text,
        re.IGNORECASE,
    )
    if match:
        kanals = float(match.group(1))
        marlas = float(match.group(2)) if match.group(2) else 0.0
        return round((kanals * 20 + marlas) * 272.25)

    match = re.search(
        r"(\d+(?:\.\d+)?)\s*Marla(?:s)?",
        text,
        re.IGNORECASE,
    )
    if match:
        return round(float(match.group(1)) * 272.25)

    return None


def _clean_amount(val_str: str, has_lakh: bool = False, has_crore: bool = False) -> float:
    value = Decimal(val_str.replace(",", ""))
    if has_crore:
        value *= 10000000
    elif has_lakh:
        value *= 100000
    return float(value)


def _parse_price(text: str):
    # 1. Inline Reserve Price: "Reserve Price: Rs. 34,38,000" or "R.P. : Rs. 34,38,000" or "2.66 Cr"
    for match in re.finditer(
        r"(?:Reserve\s*Price|R\.P\.?)[^0-9\n]{0,60}?(?:Rs\.?|₹)?\s*"
        r"(\d[\d,]*(?:\.\d+)?)"
        r"\s*(?:lakh|lac|cr\.?|crores?)?",
        text,
        re.IGNORECASE,
    ):
        full = text[match.start():match.end() + 10]
        if re.search(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", full):
            continue
        matched_str = match.group(0).lower()
        has_crore = bool(re.search(r"\b(?:cr\.?|crores?)\b", matched_str))
        has_lakh = bool(re.search(r"\b(?:lakh|lac)\b", matched_str))
        val = _clean_amount(match.group(1), has_lakh=has_lakh, has_crore=has_crore)
        if has_crore or has_lakh or val >= 10000:
            return val

    # 2. Table formatted: "A)\s*(?:Rs\.?|₹)?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:lakh|lac|cr\.?|crores?)?"
    for match in re.finditer(
        r"A\)\s*(?:(?:Rs\.?|₹)\s*)?(\d[\d,]*(?:\.\d+)?)\s*(?:lakh|lac|cr\.?|crores?)?\s*/?-?",
        text,
        re.IGNORECASE,
    ):
        prefix = text[max(0, match.start() - 40):match.start()]
        if re.search(r"(?:date|notice|u/?s|13\s*\(\s*2\s*\))", prefix, re.IGNORECASE):
            continue
        following = text[match.end():match.end() + 10]
        if re.match(r"^[./-]\d{2,4}\b", following):
            continue

        matched_str = match.group(0).lower()
        following_context = text[match.end():match.end() + 25].lower()
        has_crore = bool(re.search(r"\b(?:cr\.?|crores?)\b", matched_str)) or bool(re.match(r"^\s*(?:cr\.?|crores?)\b", following_context))
        has_lakh = bool(re.search(r"\b(?:lakh|lac)\b", matched_str)) or bool(re.match(r"^\s*(?:lakh|lac)\b", following_context))

        val = _clean_amount(match.group(1), has_lakh=has_lakh, has_crore=has_crore)
        if not has_crore and not has_lakh and val < 10000:
            continue
        return val

    return None


def _parse_opening_bid(text: str):
    """Parse an opening/start bid only when the notice labels it explicitly."""
    match = re.search(
        r"(?:Opening\s+Bid|Starting\s+Bid|Start\s+Price|Initial\s+Bid)"
        r"\s*[:\-]?\s*(?:Rs\.?|₹)?\s*"
        r"([\d,]+(?:\.\d+)?)\s*(?:lakh|lac|cr\.?|crores?)?",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None

    matched_str = match.group(0).lower()
    has_crore = bool(re.search(r"\b(?:cr\.?|crores?)\b", matched_str))
    has_lakh = bool(re.search(r"\b(?:lakh|lac)\b", matched_str))
    return _clean_amount(match.group(1), has_lakh=has_lakh, has_crore=has_crore)


def _parse_emd(text: str, reserve_price: float | None = None):
    # 1. Inline explicit EMD: "EMD : Rs. 3,44,000" or "EMD : 0.266 Cr"
    for match in re.finditer(
        r"(?:EMD|Earnest\s*Money(?:\s*Deposit)?)[^0-9\n]{0,60}?(?:Rs\.?|₹)?\s*"
        r"(\d[\d,]*(?:\.\d+)?)"
        r"\s*(?:lakh|lac|cr\.?|crores?)?",
        text,
        re.IGNORECASE,
    ):
        full = text[match.start():match.end() + 10]
        if re.search(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", full):
            continue
        matched_str = match.group(0).lower()
        has_crore = bool(re.search(r"\b(?:cr\.?|crores?)\b", matched_str))
        has_lakh = bool(re.search(r"\b(?:lakh|lac)\b", matched_str))
        val = _clean_amount(match.group(1), has_lakh=has_lakh, has_crore=has_crore)
        if reserve_price is None or val < reserve_price:
            return val

    # 2. Table formatted: "B)\s*(?:Rs\.?|₹)?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:lakh|lac|cr\.?|crores?)?"
    for match in re.finditer(
        r"B\)\s*(?:(?:Rs\.?|₹)\s*)?(\d[\d,]*(?:\.\d+)?)\s*(?:lakh|lac|cr\.?|crores?)?\s*/?-?",
        text,
        re.IGNORECASE,
    ):
        prefix = text[max(0, match.start() - 60):match.start()]
        if re.search(r"(?:outstanding|dues|amount\s*as\s*on)", prefix, re.IGNORECASE):
            continue
        following = text[match.end():match.end() + 10]
        if re.match(r"^[./-]\d{2,4}\b", following):
            continue

        matched_str = match.group(0).lower()
        following_context = text[match.end():match.end() + 25].lower()
        has_crore = bool(re.search(r"\b(?:cr\.?|crores?)\b", matched_str)) or bool(re.match(r"^\s*(?:cr\.?|crores?)\b", following_context))
        has_lakh = bool(re.search(r"\b(?:lakh|lac)\b", matched_str)) or bool(re.match(r"^\s*(?:lakh|lac)\b", following_context))

        val = _clean_amount(match.group(1), has_lakh=has_lakh, has_crore=has_crore)
        if reserve_price is not None and 0 < val < reserve_price:
            return val
        if reserve_price is None and (has_lakh or has_crore):
            return val

    # 3. Disconnected OCR: Look for B) in auction table block after reserve price
    if reserve_price is not None:
        search_start = 0
        for m_a in re.finditer(r"A\)\s*(?:(?:Rs\.?|₹)\s*)?(\d[\d,]*(?:\.\d+)?)\s*(?:lakh|lac|cr\.?|crores?)?", text, re.IGNORECASE):
            foll = text[m_a.end():m_a.end() + 10]
            if not re.match(r"^[./-]\d{2,4}\b", foll):
                search_start = m_a.end()
                break

        match_b = re.search(r"B\)\s*(?:(?:Rs\.?\s*)?Cr\.?)?", text[search_start:], re.IGNORECASE)
        if match_b:
            window = text[search_start + match_b.end(): search_start + match_b.end() + 300]
            for num_match in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*(?:cr\.?|crores?)?", window, re.IGNORECASE):
                following_char = window[num_match.end():num_match.end() + 1]
                if following_char == ":" or re.match(r"^\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", window[num_match.start():]):
                    continue
                matched_str = num_match.group(0).lower()
                has_crore = bool(re.search(r"\b(?:cr\.?|crores?)\b", matched_str)) or "cr" in match_b.group(0).lower()
                has_lakh = bool(re.search(r"\b(?:lakh|lac)\b", matched_str))
                val = _clean_amount(num_match.group(1), has_lakh=has_lakh, has_crore=has_crore)
                if val < reserve_price and val >= (reserve_price * 0.05):
                    return val

    return None


def _parse_survey_number(text: str):
    match = re.search(
        r"(?:Khasra\s*No\.?|Khasra\s*Number|"
        r"Survey\s*No\.?|Sy\.\s*No\.?|Survey\s*Number|"
        r"Khewat\s*No\.?|Khatauni\s*No\.?)"
        r"\s*[:\-]?\s*([A-Za-z0-9./\-\(\)]+)",
        text,
        re.IGNORECASE,
    )

    if match:
        return match.group(1).rstrip(".,;")

    return None


def _clean_text(t: str) -> str:
    cleaned_lines = []
    for line in t.splitlines():
        line = line.strip()
        # Filter interleaved table column lines (Greek Alpha, A.-D., amounts, possession keywords)
        if re.match(
            r"^(?:[A-Za-z\u0391-\u03a9][.)]|Rs\.?|further|\d{2}[./-]\d{2}[./-]\d{4}|Physical|Symbolic)",
            line,
            re.IGNORECASE,
        ):
            continue
        cleaned_lines.append(line)
    res = " ".join(cleaned_lines)
    res = re.sub(r"andDistt([A-Za-z]+)", r", Distt \1", res)
    res = re.sub(r"HB No\s*(\d+)Tehsil", r"HB No \1, Tehsil", res)
    # Remove interleaved table column amounts, dates, and times
    res = re.sub(r"\s+\d+\.\d+\s+\d+\.\d+\s+\d{2}[./-]\d{2}[./-]\d{4}\b", "", res)
    res = re.sub(r"\s+\d{2,3}\.\d{3}\s+\d{2}:\d{2}\s+[AP]M\b", "", res)
    return re.sub(r"\s+", " ", res).strip(" ,.-")


def _extract_address(text: str):
    # Pattern 1: Flat / Apartment notices
    match = re.search(
        r"(?:All\s+(?:that\s+)?part\s*(?:&|and)\s*parcel\s+of\s+(?:the\s+)?)?"
        r"((?:Flat|Apartment)\s+No\.?.+?)"
        r"(?=\b(?:Total\s+Area|measuring|Bounded|Reserve\s*Price|EMD|in\s+the\s+name\s+of|\(?\s*Symbolic|\(?\s*Physical)\b|\n\s*\d{1,2}\s*[.)]\s+[A-Za-z])",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        return _clean_text(match.group(1))

    # Pattern 6: Commercial office space / shop / property notices
    match = re.search(
        r"(?:Equitable\s+mortgage\s+of\s+)?"
        r"((?:Commercial\s+(?:office(?:\s+space)?|property|building|shop)|Office\s+space|Shop\s+No\.?|Industrial\s+(?:property|plot|shed)).+?)"
        r"(?=\b(?:Bounded|Reserve\s*Price|EMD|Sale\s*deed|North:|South:|Parking\s+Space|A\)\s*|B\)\s*|Date\s*of|\(?\s*Physical|\(?\s*Symbolic)\b|\n\s*\d{1,2}\s*[.)]\s+[A-Za-z])",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        addr = _clean_text(match.group(1))
        addr = re.split(r"\b(?:along\s+with\s+exclusive|in\s+the\s+name\s+of|which\s+is\s+bounded)\b", addr, flags=re.IGNORECASE)[0].strip(" ,.-")
        return addr

    # Pattern 2: "situated at ..." after Residential House / Land / Building
    match = re.search(
        r"(?:Residential\s+(?:House|Property|Flat|Apartment|Building)|Land\s+and\s+Residential\s+House)"
        r".*?\b(?:situated|located|standing)\s+(?:at|on)\s+(.+?)"
        r"(?=\b(?:Bounded|Reserve\s*Price|EMD|Sale\s*deed|North:|South:)\b|\n\s*\d{1,2}\s*[.)]\s+[A-Za-z])",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        addr = _clean_text(match.group(1))
        addr = re.split(
            r"(?i)Comprising|Khewat|Khatauni|Khasra|measuring",
            addr,
        )[0]
        return addr.strip(" ,.-")

    # Pattern 3: Residential Property situated at Plot No. 198...
    match = re.search(
        r"Residential\s+(?:Property|House|Flat|Plot|Land)"
        r"\s+(?:situated|located|standing)"
        r"\s+(?:at|on)\s+(.+?)"
        r"(?:\bMeasuring\b|\bBounded\b|\bReserve\s*Price\b|\bEMD\b|\n\s*\d{1,2}\s*[.)]\s+[A-Za-z])",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        return _clean_text(match.group(1))

    # Pattern 4: All part & parcel of Residential House measuring...
    match = re.search(
        r"(?:All\s+part\s*(?:&|and)\s*parcel\s+of\s+)"
        r"(Residential\s+(?:House|Property).+?)"
        r"(?=\b(?:measuring|Total\s+Area|Bounded)\b)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        return _clean_text(match.group(1))

    # Pattern 5: All that part and parcel of the Residential Property situated...
    match = re.search(
        r"All\s+that\s+part\s+and\s+parcel\s+of\s+the\s+"
        r"(Residential\s+(?:House|Property).+?)"
        r"(?=\bmeasuring\b|\bTotal Area\b)",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        return _clean_text(match.group(1))

    return None
def extract_location(address: str) -> tuple[str | None, str | None]:
    """
    Extract a best-effort city and locality from an Indian property address.

    This is intentionally conservative. If the address does not contain
    enough information, None is returned rather than inventing a location.
    """

    parts = [
        part.strip()
        for part in address.split(",")
        if part.strip()
    ]

    if not parts:
        return None, None

    # Remove PIN-code suffixes such as "- 342014" or "342014".
    parts = [
        re.sub(r"\s*[-–—]?\s*\d{6}\s*$", "", part).strip()
        for part in parts
    ]

    # Filter out housing categories that are not cities
    parts = [
        part for part in parts
        if part and not re.match(r"^\(?\s*(?:M\.?I\.?G\.?|H\.?I\.?G\.?|L\.?I\.?G\.?|E\.?W\.?S\.?)\s*\)?$", part, re.IGNORECASE)
    ]

    if not parts:
        return None, None

    # Common Indian state / UT names and abbreviations.
    state_patterns = [
        r"\bU\.?P\.?\b",
        r"\bUttar Pradesh\b",
        r"\bKarnataka\b",
        r"\bMaharashtra\b",
        r"\bTamil Nadu\b",
        r"\bKerala\b",
        r"\bTelangana\b",
        r"\bAndhra Pradesh\b",
        r"\bRajasthan\b",
        r"\bGujarat\b",
        r"\bHaryana\b",
        r"\bPunjab\b",
        r"\bHimachal Pradesh\b",
        r"\bUttarakhand\b",
        r"\bBihar\b",
        r"\bJharkhand\b",
        r"\bOdisha\b",
        r"\bWest Bengal\b",
        r"\bAssam\b",
        r"\bGoa\b",
        r"\bDelhi\b",
        r"\bNCT of Delhi\b",
        r"\bMadhya Pradesh\b",
        r"\bChhattisgarh\b",
        r"\bChandigarh\b",
    ]

    state_index = None

    for index, part in enumerate(parts):
        if any(
            re.search(pattern, part, re.IGNORECASE)
            for pattern in state_patterns
        ):
            state_index = index
            break

    def _strip_prefix(name: str) -> str:
        s = re.sub(
            r"^(?:Tehsil\s+and\s+)?(?:Distt\.?|District)\s*",
            "",
            name,
            flags=re.IGNORECASE,
        ).strip()
        s = re.sub(r"^Tehsil\s+", "", s, flags=re.IGNORECASE).strip()
        s = re.sub(r"^\d+\.\s*", "", s).strip()
        return s

    # If a state appears at the end, the part immediately before it
    # is usually the city.
    if state_index is not None:
        matched_state = parts[state_index]
        if re.search(r"\b(?:Delhi|New Delhi|Chandigarh)\b", matched_state, re.IGNORECASE):
            city = "Delhi" if re.search(r"\bDelhi\b", matched_state, re.IGNORECASE) else "Chandigarh"
            locality = _strip_prefix(parts[state_index - 1]) if state_index >= 1 else None
            return city, locality
        elif state_index > 0:
            city = _strip_prefix(parts[state_index - 1])
            locality = (
                _strip_prefix(parts[state_index - 2])
                if state_index >= 2
                else None
            )
            return city, locality

    # Otherwise, when no state is explicit, use the final address components.
    if len(parts) >= 2:
        city = _strip_prefix(parts[-1])
        locality = _strip_prefix(parts[-2])

        return city, locality

    return _strip_prefix(parts[0]), None


def extract_pnb_property(text: str) -> dict:
    """
    Extract one property from a PNB section.
    """

    reserve_price = _parse_price(text)
    emd = _parse_emd(text, reserve_price=reserve_price)
    is_comm = bool(re.search(r"\b(?:commercial|office|shop|retail|industrial)\b", text, re.IGNORECASE))
    p_type = "Commercial Property" if is_comm else "Residential Property"

    possession = None
    pos_match = re.search(r"\b(Physical|Symbolic)\s+Possession\b", text, re.IGNORECASE)
    if pos_match:
        possession = pos_match.group(1).capitalize()
    elif "same as lot" in text.lower():
        possession = "Physical"

    return {
        "address": _extract_address(text),
        "area_sqft": _parse_area_sqft(re.split(
            r"\bSchedule\s*[- ]?C\s*[:.]\s*(?:One\s+)?(?:Covered\s+)?Garage\b",
            text, maxsplit=1, flags=re.IGNORECASE,
        )[0]),
        "opening_bid": _parse_opening_bid(text),
        "reserve_price": reserve_price,
        "emd": emd,
        "auction_date": _parse_date(text),
        "property_type": p_type,
        "possession_type": possession,
        "survey_number": _parse_survey_number(text),
    }


def _is_usable_address(addr: str | None) -> bool:
    if not addr or len(addr.strip()) < 15:
        return False
    if re.search(r"\b(?:not\s+known|unknown|n/?a)\b", addr, re.IGNORECASE):
        return False
    return True


_LAKH_PRICE_COLUMN = re.compile(
    r"Reserve\s+Price\s*\(\s*Rs\.?\s*(?:in\s+)?(?:lakhs?|lacs?)\s*\)"
    r"[\s|/;,A-B).:-]{0,24}EMD\b",
    re.IGNORECASE,
)
_LAKH_PRICE_PAIR = re.compile(
    r"\bA\)\s*Rs\.?\s*(\d+(?:\.\d+)?)"
    r"[\s|;,/:-]+B\)\s*Rs\.?\s*(\d+(?:\.\d+)?)(?![\d.,])",
    re.IGNORECASE,
)


def extract_pnb_properties(text: str) -> list[dict]:
    """
    Extract all properties from a PNB auction notice.

    A single PNB document can contain:
    - industrial properties
    - commercial properties
    - agricultural land
    - residential properties
    """

    candidates = []

    # Normalize common OCR confusions in the residential keyword.
    text = re.sub(r"res[i1l]dent[i1l]a[l1]", "Residential", text, flags=re.IGNORECASE)
    text = re.sub(r"residen\s+tial", "Residential", text, flags=re.IGNORECASE)

    schedule_match = re.search(
        r"(?:SCHEDULE\s+OF\s+(?:THE\s+)?SECURED\s+ASSETS|"
        r"Details\s+and\s+full\s+description\s+of\s+the\s+immovable\s+property)",
        text,
        re.IGNORECASE,
    )
    search_text = text[schedule_match.start():] if schedule_match else text
    in_lakh_column = bool(_LAKH_PRICE_COLUMN.search(text))
    global_auction_date = re.search(
        r"\bDate\s*/\s*Time\s+of\s+E[- ]?Auction\s*:\s*(\d{2}\.\d{2}\.\d{4})",
        text,
        re.IGNORECASE,
    )
    auction_date = _parse_date(f"Auction Date: {global_auction_date.group(1)}") if global_auction_date else None

    matches = list(
        re.finditer(
            r"(?:\bResidential\s+(?:Property|House|Flat|Apartment|Building|Plot|Land)\b"
            r"|\b(?:Flat|Apartment)\s+No\.?\b"
            r"|\bCommercial\s+(?:office(?:\s+space)?|property|building|shop)\b"
            r"|\bEquitable\s+mortgage\s+of\b"
            r"|\bEM\s+of\s+(?:Land\s+and\s+)?Residential\b"
            r"|\bAll\s+(?:that\s+)?part\s*(?:&|and)\s*parcel\s+of\s+(?:the\s+)?(?:Flat|Residential))",
            search_text,
            re.IGNORECASE,
        )
    )

    for match in matches:
        # A neighbour named in a boundary description is not an auction asset.
        prefix = search_text[max(0, match.start() - 100):match.start()]
        if re.search(r"\b(?:north|south|east|west)\s*[-:\u2013\u2014]\s*$", prefix, re.IGNORECASE):
            continue
        matched_phrase = match.group(0).lower()
        if not re.search(r"\b(?:equitable|commercial|industrial|residential\s+property)\b", matched_phrase):
            if re.search(r"\b(?:also\s+at|borrower|guarantor|legal\s+heir|proprietor)\b", prefix, re.IGNORECASE):
                continue

        start = match.start()
        remaining_text = search_text[match.end():]

        # Stop at the next numbered lot or major section, NOT sub-fields like A) or B)
        next_match = re.search(
            r"\n\s*(?:Lot|Item|Sr\.?\s*No\.?)\s*\d+[.:)]"
            r"|\n\s*\d+\s*[.)]\s*(?:[A-Z][a-z]+|M/s|Smt|Shri|Sh\b)"
            r"|\bProperty\s*[-#]?\s*\d+\s*:\s*(?=Schedule\b|All\s+that\b)"
            r"|\n\s*(?:TERMS\s+AND\s+CONDITIONS|Appendix\b)",
            remaining_text,
            re.IGNORECASE,
        )

        if next_match:
            end = match.end() + next_match.start()
        else:
            end = min(
                len(search_text),
                match.end() + 3000,
            )

        section = search_text[start:end]
        property_data = extract_pnb_property(section)
        if in_lakh_column:
            pairs = _LAKH_PRICE_PAIR.findall(section)
            if len(pairs) == 1:
                reserve, deposit = (_clean_amount(value, has_lakh=True) for value in pairs[0])
                if 0 < deposit < reserve:
                    property_data.update(reserve_price=reserve, emd=deposit)

        if not property_data["address"]:
            continue

        if _is_usable_address(property_data["address"]):
            if auction_date is not None:
                property_data["auction_date"] = auction_date
            city, locality = extract_location(property_data["address"])
            property_data["city"] = city
            property_data["locality"] = locality
            candidates.append(property_data)

    unit_pat = r"\b(?:dsm|flat|apartment|unit|shop|office|plot|house|shed|khasra|no\.?)\s*[:#-]?\s*(?:[a-zA-Z]+\s+)?(\d+[a-zA-Z]?)\b"

    flat_unit_pattern = re.compile(
        r"\b(?:flat|apartment|unit)\s+(?:no\.?\s*)?[:#]?\s*"
        r"(\d+[a-z]?(?:\s*[-/]\s*[a-z0-9]+)?)\b",
        re.IGNORECASE,
    )

    # Deduplicate and merge candidate properties across pages
    unique_properties = []
    for cand in candidates:
        matched = False
        c_tokens = set(re.findall(r"[a-zA-Z0-9]+", cand["address"].lower()))
        for i, existing in enumerate(unique_properties):
            ex_tokens = set(re.findall(r"[a-zA-Z0-9]+", existing["address"].lower()))
            overlap = len(c_tokens & ex_tokens) / max(1, min(len(c_tokens), len(ex_tokens)))
            if overlap >= 0.65:
                cand_flat = flat_unit_pattern.search(cand["address"])
                existing_flat = flat_unit_pattern.search(existing["address"])
                if cand_flat and existing_flat:
                    cand_unit = re.sub(r"\s+", "", cand_flat.group(1)).lower()
                    existing_unit = re.sub(r"\s+", "", existing_flat.group(1)).lower()
                    if cand_unit != existing_unit:
                        continue
                # Do not merge distinct units in same building/complex
                c_units = set(re.findall(unit_pat, cand["address"], re.IGNORECASE))
                ex_units = set(re.findall(unit_pat, existing["address"], re.IGNORECASE))
                if c_units and ex_units and not (c_units & ex_units):
                    continue

                # Merge: prefer candidate with valid reserve_price or cleaner address
                cand_has_price = cand.get("reserve_price") is not None
                ex_has_price = existing.get("reserve_price") is not None
                if cand_has_price and not ex_has_price:
                    target = cand.copy()
                    source = existing
                    unique_properties[i] = target
                elif ex_has_price and not cand_has_price:
                    target = existing
                    source = cand
                elif len(cand["address"]) > len(existing["address"]):
                    target = cand.copy()
                    source = existing
                    unique_properties[i] = target
                else:
                    target = existing
                    source = cand

                for field in [
                    "opening_bid",
                    "reserve_price",
                    "emd",
                    "auction_date",
                    "area_sqft",
                    "survey_number",
                    "city",
                    "locality",
                    "possession_type",
                ]:
                    if target.get(field) is None and source.get(field) is not None:
                        target[field] = source[field]
                matched = True
                break

        if not matched:
            unique_properties.append(cand.copy())

    return unique_properties
