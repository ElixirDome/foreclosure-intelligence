"""
Query Understanding, Intent Classification, and Conversational State Resolution.

Provides early-stage disambiguation, negative constraint enforcement, terminology
education, and conversation routing before initiating costly corpus retrieval.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import Property
from app.services.embeddings import cosine_similarity, hashed_embedding
from app.services.security_guardrails import validate_query_security, DEFAULT_GUARDRAIL_REFUSAL


class QueryIntent(str, Enum):
    SECURITY_VIOLATION = "security_violation"
    AMBIGUOUS_CLARIFICATION = "ambiguous_clarification"
    GREETING = "greeting"
    TERMINOLOGY = "terminology"
    CONFIDENTIAL_REFUSAL = "confidential_refusal"
    ONBOARDING_GUIDE = "onboarding_guide"
    REPRESENTATIVE_INQUIRY = "representative_inquiry"
    VALUATION_EXPLANATION = "valuation_explanation"
    VALIDITY_VERIFICATION = "validity_verification"
    STATUS_INQUIRY = "status_inquiry"
    AUCTION_PARTICIPATION = "auction_participation"
    DOCUMENT_RETRIEVAL = "document_retrieval"
    INVENTORY_DISCOVERY = "inventory_discovery"
    FOLLOW_UP = "follow_up"
    INVESTIGATIVE_UNDERWRITING = "investigative_underwriting"
    PROPERTY_DEAL_INQUIRY = "property_deal_inquiry"
    PROPERTY_POSSESSION_INQUIRY = "property_possession_inquiry"
    PROPERTY_LIENS_INQUIRY = "property_liens_inquiry"
    PROPERTY_ADDRESS_INQUIRY = "property_address_inquiry"
    BATCH_PROPERTY_INQUIRY = "batch_property_inquiry"
    PROPERTY_QA = "property_qa"


class SemanticQueryAnalysis(BaseModel):
    """Structured output from Semantic Intent Routing (Step 3)."""
    intent: QueryIntent = Field(..., description="The primary classified intent")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Confidence score between 0.0 and 1.0")
    referenced_lots: list[int] = Field(default_factory=list, description="Explicit lot/property IDs identified in query")
    is_educational_only: bool = Field(default=False, description="True if query is a general legal, definitional or procedural query")
    requires_retrieval: bool = Field(default=True, description="Whether authentic corpus document chunks must be retrieved")
    temporal_aspect: str = Field(default="current", description="Temporal scope: current, historical, or timeline_reconciliation")
    primary_topic: str = Field(default="general", description="Primary topic: liens, possession, valuation, status, contact, document, inventory, validity, general")
    clarification_needed: bool = Field(default=False, description="Whether the query is too ambiguous and needs clarification")
    rationale: str = Field(default="", description="Explanation of the semantic classification")


@dataclass
class ConversationState:
    """Session dialogue state and coreference tracking (Step 4)."""
    active_property_id: int | None = None
    property_history: list[int] = field(default_factory=list)
    last_user_intent: QueryIntent | None = None
    last_topic: str | None = None
    is_anaphoric: bool = False
    anaphora_type: str | None = None
    disambiguation_needed: bool = False
    disambiguation_candidates: list[int] = field(default_factory=list)


@dataclass
class QueryUnderstandingResult:
    intent: QueryIntent
    cleaned_query: str
    property_id: int | None
    property_ids: list[int] = field(default_factory=list)
    clarification_message: str | None = None
    direct_answer: str | None = None
    citations: list[Any] = field(default_factory=list)
    action_links: list[dict[str, str]] = field(default_factory=list)
    requires_retrieval: bool = True
    semantic_analysis: SemanticQueryAnalysis | None = None
    conversation_state: ConversationState | None = None


CLARIFICATION_PROMPT = (
    "Could you clarify what you'd like to know? I can help explain an auction notice, "
    "check reserve price or EMD, compare a property's price with market evidence, "
    "or identify due-diligence risks."
)

GREETING_MESSAGE = (
    "Hello! I am your Foreclosure Research Analyst. I can help evaluate auction properties, "
    "explain reserve prices and EMD requirements, review title and encumbrance risks, "
    "or guide you through connecting bank auction portals."
)

HOW_ARE_YOU_MESSAGE = (
    "I'm doing well, thank you! I am your Foreclosure Research Analyst. "
    "I can help evaluate auction properties, explain reserve prices and EMD requirements, "
    "review title and encumbrance risks, or guide you through connecting bank auction portals."
)

DEFAULT_SUGGESTED_ACTIONS = [
    {"title": "Explore Dashboard Auctions", "url": "/dashboard"},
    {"title": "Connect a Bank Source", "url": "/admin/import"},
]

CHECK_IN_REGEX = re.compile(
    r"^(?:(?:hi|hello|hey|greetings)[\s,!.]*)?(?:how\s+(?:are\s+you(?:\s+doing)?|is\s+it\s+going|do\s+you\s+do)|how['’]?s\s+it\s+going)[\s!.,?:;]*$",
    re.IGNORECASE,
)

GREETING_PATTERNS = [
    r"(?:hi|hello|hey|greetings|howdy|sup|yo|namaste)(?:\s+(?:there|analyst|bot|assistant))?",
    r"good\s+(?:morning|afternoon|evening|day)",
    r"(?:(?:hi|hello|hey|greetings)[\s,!.]*)?(?:how\s+(?:are\s+you(?:\s+doing)?|is\s+it\s+going|do\s+you\s+do)|how['’]?s\s+it\s+going)",
    r"(?:who\s+are\s+you|what\s+can\s+you\s+do|what\s+are\s+you|tell\s+me\s+about\s+yourself|can\s+you\s+help\s+me)",
]

GREETING_COMBINED_REGEX = re.compile(
    r"^(?:" + "|".join(GREETING_PATTERNS) + r")[\s!.,?:;]*$",
    re.IGNORECASE,
)

RETRY_PATTERNS = [
    r"^(?:please\s+)?(?:try\s+again|retry|repeat|can\s+you\s+(?:try\s+again|retry))",
    r"^(?:please\s+)?(?:try\s+again\s+to\s+)?(?:answer|re-?answer)\s+(?:the|that|my|teh)\s+(?:question|inquiry|query)",
    r"^(?:what\s+(?:did\s+i|was\s+my)|repeat\s+my)\s+(?:previous|earlier|first|last)\s+question",
    r"^(?:answer\s+again|try\s+answering\s+again)",
    r"try\s+again\s+to\s+answer",
    r"answer\s+(?:the|that|teh)\s+question\s+(?:i\s+asked|asked\s+earlier)",
]

RETRY_COMBINED_REGEX = re.compile(
    r"(?:" + "|".join(RETRY_PATTERNS) + r")",
    re.IGNORECASE,
)

GIBBERISH_PATTERNS = {
    "asdf", "asdfg", "asdfgh", "qwerty", "zxcv", "zxcvb", "test", "testing",
    "abc", "abcd", "xyz", "foo", "bar", "baz", "blah",
}

TERMINOLOGY_KNOWLEDGE: dict[str, dict[str, Any]] = {
    "sarfaesi": {
        "title": "SARFAESI Act, 2002 Framework",
        "statute_title": "SARFAESI Act, 2002 (Act 54 of 2002)",
        "citation": "Securitisation and Reconstruction of Financial Assets and Enforcement of Security Interest Act, 2002. Governs non-court recovery of secured loans through sale of mortgaged assets under Section 13.",
        "answer": (
            "### SARFAESI Act, 2002 Overview\n\n"
            "The **Securitisation and Reconstruction of Financial Assets and Enforcement of Security Interest Act, 2002** enables Indian banks and financial institutions to recover non-performing assets (NPAs) through the auction of secured properties without prior civil court intervention.\n\n"
            "**Key Underwriting Stages:**\n"
            "- **Section 13(2)**: 60-day demand notice issued to borrower/guarantor demanding repayment.\n"
            "- **Section 13(4)**: Secured creditor takes constructive/symbolic possession and publishes sale notice.\n"
            "- **Section 14**: Bank petitions the District Magistrate (DM) or Chief Metropolitan Magistrate (CMM) for physical possession.\n"
            "- **Security Interest (Enforcement) Rules, 2002**: Mandates 30-day (or 15-day subsequent) public notice with verified Reserve Price and EMD."
        ),
    },
    "emd": {
        "title": "Earnest Money Deposit (EMD) Standards",
        "statute_title": "Security Interest (Enforcement) Rules, 2002 (Rules 8 & 9)",
        "citation": "Rules 8 & 9 govern auction bidding. Earnest Money Deposit is typically fixed at 10% of Reserve Price, payable by RTGS/NEFT before the bidding cutoff.",
        "answer": (
            "### Earnest Money Deposit (EMD) in Foreclosure Auctions\n\n"
            "**Earnest Money Deposit (EMD)** is a mandatory security deposit submitted by participating bidders prior to e-auction bidding to establish bid commitment.\n\n"
            "**Key Rules & Timelines:**\n"
            "- **Standard Amount**: Fixed at **10% of the bank's Reserve Price**.\n"
            "- **Submission Deadline**: Must be deposited via RTGS/NEFT/Demand Draft before the published cutoff date/time.\n"
            "- **Auction Day**: The successful highest bidder must immediately deposit an additional **15% (to total 25%)** on the auction day or next working day.\n"
            "- **Balance 75%**: Must be paid within **15 days** of confirmation, or as agreed in writing (up to 90 days maximum).\n"
            "- **Refunds**: Unsuccessful bidders receive full EMD refunds directly to their registered source bank accounts without interest."
        ),
    },
    "possession": {
        "title": "Symbolic vs. Physical Possession in SARFAESI",
        "statute_title": "SARFAESI Act Sections 13(4) & 14",
        "citation": "Symbolic possession under Section 13(4) gives legal enforcement rights while borrower or occupants may physically remain; physical possession under Section 14 involves obtaining actual physical vacant custody via District Magistrate assistance. Underwriters recommend verifying whether the bank has obtained physical vacant possession or only symbolic possession before bidding.",
        "answer": (
            "### Symbolic Possession vs. Physical Possession\n\n"
            "Understanding possession status is the **#1 due diligence factor** before bidding on SARFAESI foreclosure properties:\n\n"
            "1. **Symbolic (Constructive) Possession (Section 13(4))**:\n"
            "   - The bank has legal rights to auction the property and has served notices.\n"
            "   - **Critical Risk**: The borrower, relatives, or tenants may still physically reside or operate on the premises.\n"
            "   - The winning bidder may inherit the burden or timeline of obtaining physical possession post-sale.\n\n"
            "2. **Physical (Actual) Possession (Section 14)**:\n"
            "   - The secured creditor has obtained physical custody, often executed with police assistance via District Magistrate (DM) or Chief Metropolitan Magistrate (CMM) orders.\n"
            "   - The property is vacant or sealed by bank locks; handover to the buyer is straightforward.\n\n"
            "⚠️ **Underwriter Recommendation**: Always confirm with the Authorized Officer whether the bank has obtained physical vacant possession or only symbolic possession before bidding."
        ),
    },
    "reserve_price": {
        "title": "Reserve Price Definition & Pricing Benchmark",
        "statute_title": "Security Interest (Enforcement) Rules, Rule 8(5)",
        "citation": "Rule 8(5) requires an approved bank valuer to assess valuation before fixing minimum reserve threshold. Reserve Price does not equal independent market valuation; it reflects conservative distress liquidation benchmarks. Foreclosure Intelligence independently computes comparable market valuations from registered registry transactions.",
        "answer": (
            "### Reserve Price in SARFAESI Foreclosures\n\n"
            "The **Reserve Price** is the minimum threshold price established by the secured creditor below which the auction property cannot be sold under Rule 8(5) of the Security Interest (Enforcement) Rules.\n\n"
            "**Important Underwriting Distinction:**\n"
            "- **Reserve Price ≠ Independent Market Valuation**: Bank reserve prices reflect conservative distress/liquidation benchmarks determined by approved bank valuers.\n"
            "- Foreclosure Intelligence independently computes comparable market valuations from registered registry transactions to highlight market discounts and potential spreads.\n"
            "- **Increment Amount**: Bids during the live auction must increase by a predetermined minimum increment (e.g. ₹10,000 to ₹50,000)."
        ),
    },
    "encumbrance": {
        "title": "Encumbrances and Title Search (EC)",
        "statute_title": "Transfer of Property Act, 1882 & Registration Act, 1908",
        "citation": "Transfer of Property Act, 1882 & Registration Act, 1908. An encumbrance is any legal claim, financial liability, or charge held by a third party against a property restricting ownership transfer. Under Rule 8(6) of Security Interest Rules, banks must disclose all known encumbrances. Buyers must verify Sub-Registrar Form 15 Encumbrance Certificate (EC) or Form 16 Nil Encumbrance over a 30-year search period.",
        "answer": (
            "### Encumbrances & Encumbrance Certificates (EC)\n\n"
            "An **encumbrance** is any legal claim, financial liability, or charge held by a third party against a property that restricts or burdens its title (e.g. mortgages, court attachment orders, tax liens, leasehold rights, or maintenance arrears).\n\n"
            "**Key Underwriting Rules in Foreclosures:**\n"
            "- **Bank Disclosure Obligation**: Under Rule 8(6) of the Security Interest (Enforcement) Rules, the bank is legally required to disclose all encumbrances known to it in the public sale notice.\n"
            "- **Encumbrance Certificate (EC)**: Buyers must independently apply for Form 15 at the local Sub-Registrar's Office (SRO) covering 30 years to verify the unbroken chain of registered title and rule out private alienation or court decrees.\n"
            "- **Form 16 (Nil Encumbrance)**: Issued when no registered transactions exist during the inspected search period."
        ),
    },
    "lien_priority": {
        "title": "Lien Priority & Charge Hierarchy in Bank Auctions",
        "statute_title": "SARFAESI Act, 2002 (Sec 26E) & RDDBFI Act, 1993 (Sec 31B)",
        "citation": "Section 26E accords first charge statutory priority to registered secured creditors in CERSAI over all other debts and crown/government revenues. Consensual junior mortgages are extinguished upon Sale Certificate (Rule 9(9)). Municipal and utility arrears attach under local regulations. Sale certificate registered at Sub-Registrar with NOC.",
        "answer": (
            "### Lien Priority & Charge Hierarchy in Bank Auctions\n\n"
            "A **lien** is a legal right or security interest granted over a property to secure the payment of a debt or performance of an obligation.\n\n"
            "**Hierarchy of Priority:**\n"
            "1. **First Charge Secured Creditor**: Under Section 26E of the SARFAESI Act and Section 31B of the RDDBFI Act, registered bank mortgages registered in CERSAI hold absolute first charge priority over all other debts, claims, and crown/government revenues.\n"
            "2. **Junior & Secondary Mortgages**: Consensual subsequent mortgages created without the first lender's consent are legally extinguished upon the issuance of the Sale Certificate free of encumbrance (Rule 9(9)).\n"
            "3. **Statutory Municipal & Utility Dues**: Arrears for municipal property tax, electricity, and water often attach to the property under local authority supply regulations and generally transfer to the auction purchaser.\n\n"
            "**How Liens are Discharged:**\n"
            "- The authorized officer delivers a **Sale Certificate** free of the mortgage charge.\n"
            "- The purchaser registers the Sale Certificate at the Sub-Registrar's Office, settles disclosed municipal/utility arrears to obtain No-Objection Certificates (NOC), and applies for revenue mutation (Khata transfer)."
        ),
    },
    "discharge_encumbrance": {
        "title": "Discharging Encumbrances and Clear Title Conveyance",
        "statute_title": "Transfer of Property Act, 1882 (Sec 60) & Registration Act, 1908",
        "citation": "Discharging registered encumbrances requires obtaining a No Dues Certificate, registered Deeds of Release presented to the Sub-Registrar, followed by CERSAI satisfaction filings within 30 days.",
        "answer": (
            "### How to Discharge or Remove an Encumbrance on a Property\n\n"
            "Discharging or clearing an encumbrance requires a verified legal procedure depending on the nature of the charge:\n\n"
            "1. **Secured Bank Charges**: Obtain a formal **No Dues Certificate (NDC)** and a registered Deed of Release / Reconveyance from the secured creditor. Ensure the lender files Form CERSAI-I in CERSAI to formally record satisfaction of charge.\n"
            "2. **Sub-Registrar Mutation**: Present the registered release deed or Bank Sale Certificate to the local Sub-Registrar's Office (SRO) or Sub-Registrar to extinguish the encumbrance entry on the Index-II register.\n"
            "3. **Statutory & Utility Arrears**: Clear outstanding municipal property taxes and electricity/water board arrears to obtain No-Objection Certificates (NOC) and fresh service connection sanction.\n"
            "4. **Encumbrance Certificate Verification**: Apply for an updated **Form 15 Non-Encumbrance Certificate** covering 30 years to verify that the property title reflects nil surviving charges."
        ),
    },
    "statutory_dues": {
        "title": "Statutory Taxes and Utility Dues under SARFAESI",
        "statute_title": "SARFAESI Act, Sec 26E & RDDBFI Act, Sec 31B",
        "citation": "Under Section 26E of the SARFAESI Act, secured creditors registered in CERSAI hold statutory priority over Central and State government tax claims. Under Rule 8(6), banks disclose known encumbrances. However, municipal property taxes and utility connection arrears often attach to the property.",
        "answer": (
            "### Statutory Taxes and Utility Dues in Foreclosure Auctions\n\n"
            "Under Section 26E of the SARFAESI Act and Section 31B of the RDDBFI Act, secured debts registered with CERSAI have overriding priority over unsecured liabilities and government/municipal revenues.\n\n"
            "**Key Principles:**\n"
            "- **Tax Liabilities**: Central and state tax departments cannot enforce recovery against the property in priority to the first charge secured lender.\n"
            "- **Municipal & Utility Arrears**: Local municipal corporations and electricity/water supply boards often enforce statutory charges running with the land or require arrears clearance as a mandatory precondition for utility reconnection.\n"
            "- **Buyer Due Diligence**: Prospective bidders must inspect the Rule 8(6) notice disclosures and independently verify municipal and utility dues at local offices before bidding."
        ),
    },
}


def is_gibberish(text: str) -> bool:
    """Detects meaningless keystrokes, repetitive chars, or single non-words."""
    t = text.lower().strip()
    if not t:
        return True
    if len(t) <= 1:
        return True
    if t in GIBBERISH_PATTERNS:
        return True
    # Pure punctuation or non-alphanumeric
    if not re.search(r"[a-zA-Z0-9]", t):
        return True
    # All consonants of length >= 4 (e.g. "zxcvb", "sdfgh")
    if len(t) >= 4 and not re.search(r"[aeiouy]", t) and not any(c.isdigit() for c in t):
        return True
    # Excessive repeated single character (e.g. "aaaaa", ".....")
    if len(set(t)) == 1:
        return True
    return False


def extract_referenced_lots(query: str) -> list[int]:
    """
    Extracts individual lot numbers or expanded ranges from query text.
    Examples:
    - 'list properties from 1004 through to 1006' -> [1004, 1005, 1006]
    - 'list details lot number 1004 through to 1006' -> [1004, 1005, 1006]
    - 'properties from 1004 to 1006' -> [1004, 1005, 1006]
    - 'show me lots 1004 to 1006' -> [1004, 1005, 1006]
    - 'lots 1004, 1005, and 1006' -> [1004, 1005, 1006]
    - 'lot #1004 and lot #1006' -> [1004, 1006]
    - 'what is the reserve price for lot number 1006' -> [1006]
    - 'details of property #1004' -> [1004]
    """
    q_lower = query.lower()

    # 1a. Between range: 'between [lots] 1004 and 1006'
    between_match = re.search(
        r"\bbetween\s+(?:(?:lots?|properties|property)\s+)?(?:numbers?|nos?|#)?\s*#?(\d+)\s+and\s+(?:(?:lots?|properties|property|numbers?|nos?|#)\s*)?#?(\d+)\b",
        q_lower,
    )
    if between_match:
        s = int(between_match.group(1))
        e = int(between_match.group(2))
        if s > e:
            s, e = e, s
        return list(range(s, min(e, s + 30) + 1))

    # 1b. Standard range expressions:
    # Handles:
    # - "properties from 1004 through to 1006", "list properties from 1004 to 1006"
    # - "lot number 1004 through to 1006", "lots 1004 to 1006"
    # - "from lot 1004 to 1006", "properties 1004 - 1006"
    range_match = re.search(
        r"\b(?:(?:lots?|properties|property)\s+(?:from\s+)?|from\s+(?:(?:lots?|properties|property)\s+)?)(?:numbers?|nos?|#)?\s*#?(\d+)\s*(?:through(?:\s+to)?|to|-|\.\.)\s*(?:(?:lots?|properties|property|numbers?|nos?|#)\s*)?#?(\d+)\b",
        q_lower,
    )
    if not range_match:
        range_match = re.search(
            r"\b(?:lots?|properties|property)\s*(?:from\s+)?(?:numbers?|nos?|#)?\s*#?(\d+)\s*(?:through(?:\s+to)?|to|-|\.\.)\s*(?:(?:lots?|properties|property|numbers?|nos?|#)\s*)?#?(\d+)\b",
            q_lower,
        )
    if not range_match:
        range_match = re.search(
            r"\b(?:list|show|get|display|check|find|view)\s+(?:all\s+)?(?:the\s+)?(?:from\s+)?#?(\d+)\s*(?:through(?:\s+to)?|to|-|\.\.)\s*#?(\d+)\b",
            q_lower,
        )

    if range_match:
        s = int(range_match.group(1))
        e = int(range_match.group(2))
        if s > e:
            s, e = e, s
        return list(range(s, min(e, s + 30) + 1))

    # 2. List match: 'lots 1004, 1005, and 1006', 'properties from 1004, 1005'
    list_match = re.search(
        r"\b(?:lots?|properties)\s*(?:from\s+)?(?:numbers?|nos?|#)?\s*(?:#?\d+[\s,;&]+)+(?:and|&)?\s*#?\d+\b",
        q_lower,
    )
    if list_match:
        ids = [int(x) for x in re.findall(r"\b\d+\b", list_match.group(0))]
        return list(dict.fromkeys(ids))

    # 3. Repeated individual lot mentions: e.g. 'lot #1004 and lot #1006', 'show me lot 806 and lot 807'
    repeated = [
        int(m)
        for m in re.findall(
            r"\b(?:lots?|properties|property)\s*(?:numbers?|nos?|#)?\s*#?(\d+)\b",
            q_lower,
        )
    ]
    if repeated:
        return list(dict.fromkeys(repeated))

    # 4. Single match by hash: '#806', '#1004'
    single_match = re.search(r"#(\d+)\b", q_lower)
    if single_match:
        return [int(single_match.group(1))]

    return []


# -----------------------------------------------------------------------------
# Dialogue State Tracking (DST) & Coreference Resolution (Step 4)
# -----------------------------------------------------------------------------
ANAPHORA_PATTERNS = [
    (r"\b(?:the\s+previous\s+(?:property|lot|unit|one)|previous\s+(?:property|lot|unit|one)|prior\s+(?:property|lot|unit|one))\b", "relative_previous"),
    (r"\b(?:its|it)\b", "pronoun"),
    (r"\b(?:this\s+(?:property|lot|unit|asset|flat|house|premises)|the\s+(?:property|lot|unit|asset|flat|house|premises))\b", "demonstrative"),
    (r"\b(?:that\s+(?:property|lot|unit|one)|that\s+one)\b", "demonstrative"),
]


def analyze_anaphora(query: str) -> tuple[bool, str | None]:
    """Detects whether a query contains an anaphoric or coreferential reference."""
    q_lower = query.lower()
    for pattern, a_type in ANAPHORA_PATTERNS:
        if re.search(pattern, q_lower):
            return True, a_type
    return False, None


def resolve_dialogue_state(
    query: str,
    property_id: int | None = None,
    conversation_history: list[dict[str, Any]] | None = None,
    db: Session | None = None,
) -> tuple[int | None, list[int], ConversationState]:
    """
    Step 4: Dialogue State Tracking (DST) & Property Resolution.
    Reconstructs session conversation history, resolves coreferences and anaphora,
    and returns (resolved_primary_lot, all_resolved_lots, conversation_state).
    """
    q_clean = query.strip()

    # 1. Reconstruct historical lot stack from conversation history
    property_history: list[int] = []
    if conversation_history:
        for turn in conversation_history:
            t_prop = turn.get("property_id")
            if t_prop and isinstance(t_prop, int) and t_prop not in property_history:
                property_history.append(t_prop)
            t_text = (turn.get("text") or turn.get("content") or "").strip()
            if t_text:
                for lid in extract_referenced_lots(t_text):
                    if lid not in property_history:
                        property_history.append(lid)

    if property_id and property_id not in property_history:
        property_history.append(property_id)

    # 2. Check for explicit lot mentions in query (explicit lot ALWAYS overrides everything)
    explicit_lots = extract_referenced_lots(q_clean)
    if explicit_lots:
        resolved_lots: list[int] = []
        if db:
            valid_set = {
                row[0]
                for row in db.query(Property.id).filter(Property.id.in_(explicit_lots)).all()
            }
            resolved_lots = [pid for pid in explicit_lots if pid in valid_set]
            invalid_lots = [pid for pid in explicit_lots if pid not in valid_set]
            if invalid_lots and not resolved_lots:
                # Explicit invalid lot requested (e.g. Lot #999999)
                state = ConversationState(
                    active_property_id=None,
                    property_history=property_history,
                )
                return None, [], state
        else:
            resolved_lots = explicit_lots

        if len(resolved_lots) > 1:
            state = ConversationState(
                active_property_id=None,
                property_history=property_history + resolved_lots,
            )
            return None, resolved_lots, state
        elif len(resolved_lots) == 1:
            chosen = resolved_lots[0]
            if chosen not in property_history:
                property_history.append(chosen)
            state = ConversationState(
                active_property_id=chosen,
                property_history=property_history,
            )
            return chosen, [chosen], state

    # 3. Detect anaphora and pronoun coreference
    is_anaphoric, anaphora_type = analyze_anaphora(q_clean)

    resolved_prop_id: int | None = None
    if is_anaphoric:
        if anaphora_type == "relative_previous" and len(property_history) >= 2:
            resolved_prop_id = property_history[-2]
        elif property_id:
            resolved_prop_id = property_id
        elif property_history:
            resolved_prop_id = property_history[-1]
    else:
        # No anaphora, no explicit lot in query: maintain drawer property_id if provided
        resolved_prop_id = property_id

    state = ConversationState(
        active_property_id=resolved_prop_id,
        property_history=property_history,
        is_anaphoric=is_anaphoric,
        anaphora_type=anaphora_type,
    )
    all_lots = [resolved_prop_id] if resolved_prop_id else []
    return resolved_prop_id, all_lots, state


SEMANTIC_INTENT_ANCHORS: dict[QueryIntent, list[str]] = {
    QueryIntent.PROPERTY_LIENS_INQUIRY: [
        "is the property free from encumbrances, liens, charges, or liabilities",
        "are there outstanding liabilities, pending claims, or charges against this property",
        "is the title marketable and clear",
        "are there any dues or existing mortgages attached to this asset",
        "are there any statutory dues or taxes on this property",
        "are there any pending condominium dues or maintenance arrears",
        "what are the liens on Lot 1168",
        "what is the outstanding debt against this property and are there conflicting figures",
        "what document discloses the maintenance dues",
        "disclose known encumbrances under Rule 8(6) or second mortgages",
    ],
    QueryIntent.PROPERTY_POSSESSION_INQUIRY: [
        "what is the possession status of the property",
        "is it symbolic possession or physical possession under SARFAESI",
        "has the bank secured physical vacant custody under Section 14",
        "does the borrower or tenant still occupy the premises",
        "has the District Magistrate issued an eviction and handover order",
    ],
    QueryIntent.VALUATION_EXPLANATION: [
        "how was the property value or reserve price calculated",
        "what is the reserve price compared to estimated market value",
        "what is the reserve price, and how does it compare with the estimated market value",
        "is there a valuation report or comparable sales evidence",
        "what is the circle rate, guidance value, or rate per sqft",
        "what is the reserve price and has it changed across notices",
        "what is the reserve price for lot, and has it changed across notices",
        "has the reserve price been changed across notices",
        "has the reserve price been reduced in re-auction",
    ],
    QueryIntent.STATUS_INQUIRY: [
        "what is the auction date, EMD amount, and current foreclosure status",
        "what are its EMD and reserve price and current status",
        "what are its EMD and reserve price and scheduled date",
        "when is the e-auction date and submission deadline",
        "when is the auction date for Lot",
        "is the auction scheduled, stayed, or postponed",
        "what is its reserve price",
        "what is the reserve price for lot",
    ],
    QueryIntent.REPRESENTATIVE_INQUIRY: [
        "who is the representative or authorized officer for this property",
        "what are the contact details, phone number, and email of the bank manager",
        "how can I contact the nodal branch or recovery officer",
        "can you share the client details or bank officer contact",
        "where in the official notice are the authorized officer details stated",
    ],
    QueryIntent.DOCUMENT_RETRIEVAL: [
        "show me the original auction notice document",
        "view or download the e-auction sale notice pdf",
        "where is the official notification published by the bank",
    ],
    QueryIntent.INVENTORY_DISCOVERY: [
        "show the latest residential auctions in Gurdaspur",
        "list available commercial properties in Delhi",
        "search upcoming bank auction listings by location and property type",
        "find auctions in Pathankot",
    ],
    QueryIntent.TERMINOLOGY: [
        "what does encumbrance mean, definition of encumbrance under SARFAESI",
        "explain lien priority and charge hierarchy in bank auctions",
        "what is the difference between symbolic and physical possession",
        "how do I remove or discharge an encumbrance on a property",
        "are statutory taxes and utility bills surviving the auction under SARFAESI",
        "are liens common in bank foreclosure auctions",
    ],
    QueryIntent.VALIDITY_VERIFICATION: [
        "has the borrower obtained a stay order from the DRT",
        "is this auction notice legally valid or challenged in court",
        "are there any pending high court writ petitions or injunctions",
        "has the borrower obtained a secret stay order from the DRT",
    ],
    QueryIntent.ONBOARDING_GUIDE: [
        "how do I connect a foreclosure source or bank portal",
        "how to import e-auction notices into the system",
        "how do I connect a foreclosure source to Foreclosure Intelligence",
    ],
}

_ANCHOR_EMBEDDINGS = {
    intent: [hashed_embedding(phrase) for phrase in phrases]
    for intent, phrases in SEMANTIC_INTENT_ANCHORS.items()
}


BIDDING_EXTENSION_QUERY = re.compile(
    r"\b(?:bidding\s+extensions?|bid\s+extensions?|auto[- ]?extensions?|extend\w*\s+(?:the\s+)?(?:auction|bidding))\b",
    re.IGNORECASE,
)


def classify_intent_semantic(query: str) -> tuple[QueryIntent, float, str]:
    q_vec = hashed_embedding(query)
    best_intent = QueryIntent.INVESTIGATIVE_UNDERWRITING
    best_score = -1.0

    for intent, vecs in _ANCHOR_EMBEDDINGS.items():
        scores = [cosine_similarity(q_vec, v) for v in vecs]
        max_score = max(scores) if scores else 0.0
        if max_score > best_score:
            best_score = max_score
            best_intent = intent

    confidence = round(max(0.0, min(1.0, best_score)), 4)
    rationale = f"Local intent match against '{best_intent.value}' prototype cluster ({confidence:.3f})"
    return best_intent, confidence, rationale


def _resolve_glossary_term_key(q_lower: str) -> str | None:
    """
    Resolve a query to a known legal glossary entry ONLY when the query explicitly
    asks about a recognized statutory/foreclosure term. Never defaults unknown terms
    (e.g. 'plinth area', 'pleated area') to a generic SARFAESI overview.
    """
    if bool(re.search(r"\b(?:liens?|lien\s+priority|charge\s+hierarchy)\b", q_lower)):
        if bool(re.search(r"\b(?:remove|clear|discharge|extinguish|cancel)\b", q_lower)):
            return "discharge_encumbrance"
        return "lien_priority"
    if bool(re.search(r"\b(?:remove|clear|discharge|extinguish|cancel)\b", q_lower)) and bool(
        re.search(r"\b(?:encumbrances?|charges?|mortgages?)\b", q_lower)
    ):
        return "discharge_encumbrance"
    if bool(re.search(r"\b(?:statutory|utility|taxes?|power\s+bills?)\b", q_lower)):
        return "statutory_dues"
    if bool(re.search(r"\b(?:encumbrances?|encumbrance\s+certificate|\bec\b)\b", q_lower)):
        return "encumbrance"
    if bool(re.search(r"\b(?:possession|symbolic|physical)\b", q_lower)):
        return "possession"
    if bool(re.search(r"\b(?:reserve\s+price|minimum\s+bid)\b", q_lower)):
        return "reserve_price"
    if bool(re.search(r"\b(?:emd|earnest\s+money)\b", q_lower)):
        return "emd"
    if bool(re.search(r"\bsarfaesi\b", q_lower)):
        return "sarfaesi"
    return None


def _is_explicit_inventory_discovery(q_lower: str) -> bool:
    """
    True ONLY when the user explicitly requests searching/browsing multiple listings
    across a city, state, or portfolio — never for singular attribute questions like
    'is this a commercial property or residential one?'.
    """
    # Singular property scope questions are NEVER portfolio discovery
    if re.search(
        r"\b(?:is\s+this|is\s+it|is\s+lot\s*#?\d+|is\s+property\s*#?\d+|this\s+(?:property|lot|unit|asset|one))\b",
        q_lower,
    ):
        return False

    return bool(
        re.search(
            r"\b(?:show|find|list|search|browse|get|what\s+are)\b.{0,40}\b(?:auctions?|listings?|properties|deals?|opportunities)\b"
            r"|\b(?:available|latest|upcoming|active|new)\s+(?:residential|commercial|industrial|bank|foreclosure)?\s*(?:auctions?|listings?|properties)\b"
            r"|\bauctions?\s+in\s+[a-z]{3,}\b"
            r"|\bproperties\s+in\s+[a-z]{3,}\b",
            q_lower,
        )
    )


def _passes_specialized_handler_gate(intent: QueryIntent, q_lower: str) -> bool:
    """
    Prevent forced-choice semantic argmax from hijacking open-ended property questions
    (e.g. 'is lot 1168 a commercial property?', 'what does plinth area mean... how is it 1253 sq ft?')
    into rigid canned templates. Only dispatch to a narrow deterministic handler when the query's
    actual domain vocabulary aligns with that handler.
    """
    # Multi-part area/measurement/definition questions belong in open-world PROPERTY_QA
    if re.search(r"\b(?:plinth|pleated|carpet|super\s+area|sq\.?\s*m(?:tr|eter|etre)?s?|built[\s-]*up)\b", q_lower):
        return False

    # Property type / classification questions ("is this commercial or residential?") belong in PROPERTY_QA
    if re.search(
        r"\b(?:is\s+(?:this|it|lot\s*#?\d+|property\s*#?\d+).{0,25}(?:commercial|residential|industrial|agricultural|office|flat|shop|plot)"
        r"|(?:commercial|residential)\s+(?:property|proerty|asset|one)\s+or\s+(?:commercial|residential))\b",
        q_lower,
    ):
        return False

    if intent == QueryIntent.PROPERTY_LIENS_INQUIRY:
        return bool(
            re.search(
                r"\b(?:liens?|encumbrances?|dues|liabilities|liability|charges?|mortgages?|claims?|marketable|"
                r"(?:clear|marketable)\s+title|title\s+(?:clear|marketable)|debt|maintenance|arrears|taxes?|utility)\b",
                q_lower,
            )
        )
    if intent == QueryIntent.VALUATION_EXPLANATION:
        return bool(
            re.search(
                r"\b(?:valuation|value|market\s+value|comparable|discount|calculat(?:ed|ion)|"
                r"compare|price\s+changed|changed\s+across|re-?auction|fair\s+price|worth)\b",
                q_lower,
            )
        )
    if intent == QueryIntent.PROPERTY_POSSESSION_INQUIRY:
        return bool(
            re.search(
                r"\b(?:possession|symbolic|physical|vacant|occupant|occupied|tenant|section\s*14|dm\s+order|custody|evict)\b",
                q_lower,
            )
        )
    if intent == QueryIntent.STATUS_INQUIRY:
        return bool(requested_auction_facts(q_lower)) and not re.search(r"\bmarket\s+(?:value|price|rate)\b", q_lower)
    if intent == QueryIntent.REPRESENTATIVE_INQUIRY:
        return bool(
            re.search(
                r"\b(?:representative|authorized\s+officer|authorised\s+officer|contact|phone|mobile|email|"
                r"branch|manager|client\s+details|who\s+is\s+the\s+officer|call|nodal)\b",
                q_lower,
            )
        )
    if intent == QueryIntent.DOCUMENT_RETRIEVAL:
        return bool(
            re.search(
                r"\b(?:original\s+(?:auction\s+)?notice|download|pdf|show\s+me\s+the\s+(?:sale\s+)?notice|"
                r"document\s+link|view\s+notice|official\s+notification)\b",
                q_lower,
            )
        )
    if intent == QueryIntent.VALIDITY_VERIFICATION:
        return bool(
            re.search(
                r"\b(?:drt|stay\s+order|injunction|writ|high\s+court|tribunal|litigation|legal\s+challenge|valid(?:ity)?)\b",
                q_lower,
            )
        )
    if intent == QueryIntent.PROPERTY_DEAL_INQUIRY:
        return bool(
            re.search(
                r"\b(?:good\s+deal|good\s+investment|should\s+i\s+bid|worth\s+buying|underwrite|deal\s+analysis|risks?\s+and\s+strengths?)\b",
                q_lower,
            )
        )
    if intent == QueryIntent.PROPERTY_ADDRESS_INQUIRY:
        return bool(
            re.search(
                r"\b(?:address|where\s+is\s+(?:this|the)\s+property|location|boundaries|bounded\s+by|survey\s+no|khasra)\b",
                q_lower,
            )
        )
    return True


AUCTION_FACT_PATTERNS = {
    "reserve_price": r"\breserve(?:\s+price)?\b",
    "reserve_rate": r"\b(?:(?:reserve\s+)?(?:rate|price)\s+(?:per|/)\s*(?:sq(?:uare)?[. ]*(?:ft|foot|feet)|sqft)|reserve\s+rate)\b",
    "area_sqft": r"\b(?:(?:property|plot|land)\s+(?:area|size)|how\s+(?:large|big)|how\s+many\s+(?:sq[. ]*ft|square\s+(?:feet|foot)))\b",
    "opening_bid": r"\b(?:opening|starting)\s+bid\b",
    "emd": r"\b(?:emd|earnest\s+money)(?!\s+(?:deadline|due|cutoff|percentage|percent)\b)\b",
    "emd_deadline": r"\b(?:emd|earnest\s+money)(?:\s+deposit)?\s+(?:deadline|due|cutoff)\b",
    "emd_percentage": r"\b(?:emd|earnest\s+money)\s+(?:percentage|percent)\b",
    "auction_start": r"\b(?:auction\s+(?:date|time|starts?|start\s+time)|when\s+(?:is|does)\s+(?:the\s+)?auction)\b",
    "auction_end": r"\bauction\s+(?:ends?|closes?|closing\s+time)\b",
    "increment_amount": r"\b(?:bid\s+increment|increment\s+amount)\b",
    "foreclosure_status": r"\b(?:auction\s+status|foreclosure\s+status|current\s+status|status\s+of)\b",
}


def requested_auction_facts(question: str) -> list[str]:
    return [field for field, pattern in AUCTION_FACT_PATTERNS.items() if re.search(pattern, question, re.I)]


def analyze_query_semantics(
    query: str,
    property_id: int | None = None,
    db: Session | None = None,
    is_anaphoric: bool = False,
) -> SemanticQueryAnalysis:
    q_clean = query.strip()
    q_lower = q_clean.lower()

    # 1. Detect explicit lots
    explicit_lots = extract_referenced_lots(q_clean)

    # 2. Detect property-contextual references (including deictic 'this', 'here', 'the sale notice')
    has_property_reference = (
        is_anaphoric
        or bool(explicit_lots)
        or bool(re.search(r"\b(?:this|that|the)\s+(?:property|proerty|lot|unit|asset|flat|house|premises|sale\s+notice|notice|document)\b", q_lower))
        or bool(re.search(r"\b(?:its|it)\b", q_lower))
        or (
            property_id is not None
            and bool(re.search(r"\b(?:this|here|in\s+this|sale\s+notice|property\s+area|field)\b", q_lower))
        )
    )

    matched_glossary_key = _resolve_glossary_term_key(q_lower)
    auction_facts = requested_auction_facts(q_clean)
    asks_for_auction_value = bool(auction_facts) and (
        any(field != "emd" for field in auction_facts)
        or bool(re.search(r"\b(?:amount|how\s+much|deposit\s+for)\b", q_lower))
        or (property_id is not None and bool(re.fullmatch(r"(?:what(?:'s| is) (?:the )?)?emd[?. ]*", q_lower)))
    )

    is_educational_only = (
        not has_property_reference
        and not asks_for_auction_value
        and matched_glossary_key is not None
        and (
            bool(re.search(r"^(?:explain|define|meaning\s+of)\b", q_lower))
            or bool(re.search(r"^(?:what\s+(?:does|is|are)\s+(?:a\s+|an\s+)?(?:encumbrance|lien|sarfaesi|emd|symbolic|physical))\b", q_lower))
            or bool(re.search(r"^(?:what\s+(?:is|are)\s+(?:the\s+)?difference\s+between)\b", q_lower))
            or bool(re.search(r"^(?:what\s+does\s+[\w\s]+\s+mean)\b", q_lower))
            or bool(re.search(r"^(?:how\s+(?:do\s+i|can\s+(?:one|i)|to)|steps\s+to)\s+(?:remove|clear|discharge|extinguish|dispute)\b", q_lower))
            or bool(re.search(r"\b(?:are\s+liens\s+common|how\s+common\s+are\s+liens|do\s+all\s+foreclosures\s+have\s+liens|statutory\s+taxes\s+and\s+utility\s+bills\s+surviving)\b", q_lower))
            or bool(re.search(r"^(?:explain|describe)\s+lien\s+priority\b", q_lower))
            or ("difference between" in q_lower)
            or ("vs" in q_lower and not ("lot" in q_lower or "property" in q_lower))
        )
    )

    # 3. Detect temporal reconciliation triggers
    has_temporal_trigger = bool(re.search(
        r"\b(?:conflicting|across\s+notices|changed|previous\s+notice|earlier\s+notice|prior\s+notice|re-?auction|reduced|escalated|timeline|difference\s+between\s+notices|differing\s+figures)\b",
        q_lower
    ))
    temporal_aspect = "timeline_reconciliation" if has_temporal_trigger else "current"

    # 4. Dense semantic classification
    if property_id is None and not is_educational_only and _is_explicit_inventory_discovery(q_lower):
        sem_intent, confidence, rationale = QueryIntent.INVENTORY_DISCOVERY, 1.0, "Explicit property search"
    elif (
        auction_facts
        and not is_educational_only
        and not has_temporal_trigger
        and not re.search(
            r"\b(?:why|risk|compare|calculat\w*|valuation|market\s+(?:value|price|rate)|refund\w*|pay(?:ment|ing)?|"
            r"forfeit\w*|possession|liens?|encumbrances?|title|document|notice|worth|deal|discount|"
            r"confirm|verify|cancel\w*|invest\w*|responsible|liable)\b",
            q_lower,
        )
    ):
        sem_intent, confidence, rationale = QueryIntent.STATUS_INQUIRY, 1.0, "Explicit auction field request"
    elif property_id is not None and BIDDING_EXTENSION_QUERY.search(q_clean):
        sem_intent, confidence, rationale = QueryIntent.PROPERTY_QA, 1.0, "Bidding extensions require linked notice text"
    elif not is_educational_only and _passes_specialized_handler_gate(QueryIntent.PROPERTY_LIENS_INQUIRY, q_lower):
        sem_intent, confidence, rationale = QueryIntent.PROPERTY_LIENS_INQUIRY, 1.0, "Explicit title or encumbrance question"
    else:
        sem_intent, confidence, rationale = classify_intent_semantic(q_clean)

    # 5. Intent post-processing with open-world safety gates
    if is_educational_only:
        sem_intent = QueryIntent.TERMINOLOGY
        confidence = max(confidence, 0.85)
        rationale = f"General educational query matching glossary term '{matched_glossary_key}'"
    elif len(explicit_lots) > 1:
        sem_intent = QueryIntent.BATCH_PROPERTY_INQUIRY
        confidence = 1.0
        rationale = f"Multi-lot range detected: {explicit_lots}"
    elif sem_intent == QueryIntent.INVENTORY_DISCOVERY and not _is_explicit_inventory_discovery(q_lower):
        # Never hijack singular property questions into portfolio inventory search
        sem_intent = QueryIntent.PROPERTY_QA if property_id is not None else QueryIntent.INVESTIGATIVE_UNDERWRITING
        rationale = "Blocked false inventory_discovery hijack; routed to open-world grounded Q&A"
    elif sem_intent == QueryIntent.TERMINOLOGY and matched_glossary_key is None:
        # Never fall back unknown terms (like 'pleated area' or 'plinth area') to SARFAESI overview
        sem_intent = QueryIntent.PROPERTY_QA if property_id is not None else QueryIntent.INVESTIGATIVE_UNDERWRITING
        rationale = "Unrecognized terminology term; routed to grounded Q&A instead of generic fallback"
    elif property_id is not None and not _passes_specialized_handler_gate(sem_intent, q_lower):
        # Prevent forced-choice template hijacking on open-ended / attribute / math / typo queries
        sem_intent = QueryIntent.PROPERTY_QA
        rationale = "Open-world property question routed to grounded Property Q&A synthesizer"

    topic_map = {
        QueryIntent.PROPERTY_LIENS_INQUIRY: "liens",
        QueryIntent.PROPERTY_POSSESSION_INQUIRY: "possession",
        QueryIntent.VALUATION_EXPLANATION: "valuation",
        QueryIntent.STATUS_INQUIRY: "status",
        QueryIntent.REPRESENTATIVE_INQUIRY: "representative",
        QueryIntent.DOCUMENT_RETRIEVAL: "document",
        QueryIntent.INVENTORY_DISCOVERY: "inventory",
        QueryIntent.VALIDITY_VERIFICATION: "validity",
        QueryIntent.TERMINOLOGY: "legal_education",
        QueryIntent.ONBOARDING_GUIDE: "onboarding",
        QueryIntent.PROPERTY_QA: "property_qa",
    }
    primary_topic = topic_map.get(sem_intent, "general")

    requires_retrieval = sem_intent not in {
        QueryIntent.GREETING,
        QueryIntent.AMBIGUOUS_CLARIFICATION,
        QueryIntent.TERMINOLOGY,
        QueryIntent.CONFIDENTIAL_REFUSAL,
        QueryIntent.BATCH_PROPERTY_INQUIRY,
    }

    return SemanticQueryAnalysis(
        intent=sem_intent,
        confidence=confidence,
        referenced_lots=explicit_lots,
        is_educational_only=is_educational_only,
        requires_retrieval=requires_retrieval,
        temporal_aspect=temporal_aspect,
        primary_topic=primary_topic,
        clarification_needed=(confidence < 0.40 and not is_educational_only and not explicit_lots),
        rationale=rationale,
    )


AUCTION_PARTICIPATION_QUERY = re.compile(
    r"\b(?:int(?:e)?rested\s+in\s+(?:buying|bidding)|(?:want|would\s+like)\s+to\s+(?:buy|bid|participate)"
    r"|(?:how|where)\s+(?:(?:do|can|should)\s+i\s+|to\s+)(?:bid|participate|register\s+to\s+bid)"
    r"|(?:official\s+)?(?:auction|bidding)\s+(?:link|url)|(?:link|url)\s+(?:to|for)\s+the\s+(?:official\s+)?auction)\b",
    re.IGNORECASE,
)


def classify_query(
    query: str,
    property_id: int | None = None,
    db: Session | None = None,
    conversation_history: list[dict[str, Any]] | None = None,
) -> QueryUnderstandingResult:
    """
    Analyzes intent, verifies conversation context, extracts referenced lot numbers,
    and returns routing directives without invoking search on malformed input.
    """
    q_clean = query.strip()
    q_lower = q_clean.lower()
    base_state = ConversationState(active_property_id=property_id)

    # 0. Prompt-injection and security guardrail evaluation
    guard_res = validate_query_security(q_clean)
    if not guard_res.is_safe:
        return QueryUnderstandingResult(
            intent=QueryIntent.SECURITY_VIOLATION,
            cleaned_query=guard_res.sanitized_query,
            property_id=property_id,
            direct_answer=guard_res.rejection_message or DEFAULT_GUARDRAIL_REFUSAL,
            clarification_message=guard_res.rejection_message or DEFAULT_GUARDRAIL_REFUSAL,
            action_links=[],
            requires_retrieval=False,
            conversation_state=base_state,
            semantic_analysis=SemanticQueryAnalysis(
                intent=QueryIntent.SECURITY_VIOLATION,
                confidence=guard_res.risk_score,
                referenced_lots=[],
                is_educational_only=False,
                requires_retrieval=False,
                primary_topic="security",
                clarification_needed=False,
                rationale=f"Security violation detected: {guard_res.violation_category.value if guard_res.violation_category else 'attack'}",
            ),
        )

    number_reply = re.fullmatch(r"(?:lot(?:\s+number)?\s+)?#?\s*([0-9]{1,10})", q_clean, re.IGNORECASE)
    if number_reply:
        lot_id = int(number_reply.group(1))
        if lot_id < 1 or lot_id > 2_147_483_647 or (db is not None and db.get(Property, lot_id) is None):
            return QueryUnderstandingResult(
                intent=QueryIntent.FOLLOW_UP,
                cleaned_query=q_clean,
                property_id=None,
                direct_answer=f"Lot {lot_id} was not found. Enter another lot number or choose a listing on the dashboard.",
                action_links=list(DEFAULT_SUGGESTED_ACTIONS),
                requires_retrieval=False,
                conversation_state=base_state,
            )

        history = conversation_history or []
        if history and history[-1].get("role") == "assistant":
            text = history[-1].get("text") or history[-1].get("content") or ""
            if re.search(r"(?:specify|provide|enter).{0,55}lot number", text, re.IGNORECASE):
                previous = next((
                    turn.get("text") or turn.get("content") or ""
                    for turn in reversed(history[:-1]) if turn.get("role") == "user"
                ), "")
                if requested_auction_facts(previous) or AUCTION_PARTICIPATION_QUERY.search(previous):
                    return classify_query(f"{previous.rstrip(' ?.!')} for lot {lot_id}?", property_id=lot_id, db=db)

        return QueryUnderstandingResult(
            intent=QueryIntent.STATUS_INQUIRY,
            cleaned_query=f"Lot {lot_id}",
            property_id=lot_id,
            property_ids=[lot_id],
            requires_retrieval=False,
            conversation_state=ConversationState(active_property_id=lot_id),
        )

    # 1. Ambiguous, Empty, Single-character, or Gibberish check
    if len(q_clean) <= 1 or is_gibberish(q_clean):
        return QueryUnderstandingResult(
            intent=QueryIntent.AMBIGUOUS_CLARIFICATION,
            cleaned_query=q_clean,
            property_id=property_id,
            clarification_message=CLARIFICATION_PROMPT,
            action_links=list(DEFAULT_SUGGESTED_ACTIONS),
            requires_retrieval=False,
            conversation_state=base_state,
        )

    # 2. Greeting & Conversational Check-In check (bypasses retrieval entirely)
    if GREETING_COMBINED_REGEX.match(q_clean.strip()):
        answer_text = (
            HOW_ARE_YOU_MESSAGE
            if CHECK_IN_REGEX.match(q_clean.strip())
            else GREETING_MESSAGE
        )
        return QueryUnderstandingResult(
            intent=QueryIntent.GREETING,
            cleaned_query=q_clean,
            property_id=property_id,
            direct_answer=answer_text,
            action_links=list(DEFAULT_SUGGESTED_ACTIONS),
            requires_retrieval=False,
            conversation_state=base_state,
        )

    # 3. Meta-reference / Retry resolution (e.g., "try again to answer the question i asked earlier")
    if RETRY_COMBINED_REGEX.search(q_clean):
        prior_user_question: str | None = None
        prior_property_id: int | None = property_id
        if conversation_history:
            for turn in reversed(conversation_history):
                role = turn.get("role")
                text = (turn.get("text") or turn.get("content") or "").strip()
                if (
                    role == "user"
                    and text
                    and not RETRY_COMBINED_REGEX.search(text)
                    and not GREETING_COMBINED_REGEX.match(text)
                ):
                    prior_user_question = text
                    if not prior_property_id and turn.get("property_id"):
                        prior_property_id = turn.get("property_id")
                    break

        if prior_user_question:
            return classify_query(
                prior_user_question,
                property_id=prior_property_id,
                db=db,
                conversation_history=None,
            )

        return QueryUnderstandingResult(
            intent=QueryIntent.FOLLOW_UP,
            cleaned_query=q_clean,
            property_id=property_id,
            direct_answer=(
                "I couldn't locate your previous question in our current session history. "
                "Could you please specify which property lot number, auction notice, or topic you would like me to analyze?"
            ),
            action_links=list(DEFAULT_SUGGESTED_ACTIONS),
            requires_retrieval=False,
            conversation_state=base_state,
        )

    # 4. Confidential Banking & Private Settlement Guardrail
    if re.search(r"\b(?:settlements?|ots|compromise amount|borrower concession)\b", q_lower):
        return QueryUnderstandingResult(
            intent=QueryIntent.CONFIDENTIAL_REFUSAL,
            cleaned_query=q_clean,
            property_id=property_id,
            requires_retrieval=False,
            conversation_state=base_state,
        )

    # 4. Dialogue State Tracking (DST) & Coreference Resolution (Step 4)
    resolved_prop_id, resolved_prop_ids, dst_state = resolve_dialogue_state(
        q_clean,
        property_id=property_id,
        conversation_history=conversation_history,
        db=db,
    )

    # 4a. If user explicitly queried invalid lot(s) not in database (e.g. Lot #999999)
    explicit_lots = extract_referenced_lots(q_clean)
    if explicit_lots and db and not resolved_prop_ids and not resolved_prop_id:
        lot_str = ", ".join(str(lid) for lid in explicit_lots)
        return QueryUnderstandingResult(
            intent=QueryIntent.FOLLOW_UP,
            cleaned_query=q_clean,
            property_id=None,
            direct_answer=(
                f"Property {lot_str} was not found in the auction database. "
                "Please verify the lot number or explore available listings on the dashboard."
            ),
            action_links=list(DEFAULT_SUGGESTED_ACTIONS),
            requires_retrieval=False,
            conversation_state=dst_state,
        )

    # 4b. Multiple properties requested explicitly: batch inquiry
    if len(resolved_prop_ids) > 1:
        return QueryUnderstandingResult(
            intent=QueryIntent.BATCH_PROPERTY_INQUIRY,
            cleaned_query=q_clean,
            property_id=None,
            property_ids=resolved_prop_ids,
            requires_retrieval=False,
            conversation_state=dst_state,
        )

    # Keep explicit purchase evaluations in the deal-analysis route.
    worth_buying = bool(re.search(r"\bworth\s+buying\b", q_lower))
    if resolved_prop_id and worth_buying:
        return QueryUnderstandingResult(
            intent=QueryIntent.PROPERTY_DEAL_INQUIRY,
            cleaned_query=q_clean,
            property_id=resolved_prop_id,
            requires_retrieval=False,
            conversation_state=dst_state,
        )
    if not worth_buying and AUCTION_PARTICIPATION_QUERY.search(q_clean):
        if resolved_prop_id is None and dst_state.property_history:
            resolved_prop_id = dst_state.property_history[-1]
        return QueryUnderstandingResult(
            intent=QueryIntent.AUCTION_PARTICIPATION,
            cleaned_query=q_clean,
            property_id=resolved_prop_id,
            requires_retrieval=False,
            conversation_state=dst_state,
        )

    # 5. Semantic Intent Analysis & Structured Routing (Step 3)
    analysis = analyze_query_semantics(
        q_clean,
        property_id=resolved_prop_id,
        db=db,
        is_anaphoric=dst_state.is_anaphoric,
    )

    # 5a. General Educational & Definitional Inquiries (ONLY for recognized glossary terms)
    if analysis.is_educational_only:
        term_key = _resolve_glossary_term_key(q_lower)
        if term_key and term_key in TERMINOLOGY_KNOWLEDGE:
            info = TERMINOLOGY_KNOWLEDGE[term_key]
            return QueryUnderstandingResult(
                intent=QueryIntent.TERMINOLOGY,
                cleaned_query=q_clean,
                property_id=None,
                direct_answer=info["answer"],
                action_links=list(DEFAULT_SUGGESTED_ACTIONS),
                requires_retrieval=False,
                semantic_analysis=analysis,
                conversation_state=dst_state,
            )

    # 5b. Source Onboarding Desk Guidance
    if analysis.intent == QueryIntent.ONBOARDING_GUIDE and not resolved_prop_id:
        return QueryUnderstandingResult(
            intent=QueryIntent.ONBOARDING_GUIDE,
            cleaned_query=q_clean,
            property_id=None,
            requires_retrieval=False,
            semantic_analysis=analysis,
            conversation_state=dst_state,
        )

    # 5c. Inventory Discovery by Location / City (strictly gated)
    if analysis.intent == QueryIntent.INVENTORY_DISCOVERY and _is_explicit_inventory_discovery(q_lower):
        return QueryUnderstandingResult(
            intent=QueryIntent.INVENTORY_DISCOVERY,
            cleaned_query=q_clean,
            property_id=None,
            requires_retrieval=True,
            semantic_analysis=analysis,
            conversation_state=dst_state,
        )

    # 5d. Representative / Contact Inquiry
    if analysis.intent == QueryIntent.REPRESENTATIVE_INQUIRY:
        return QueryUnderstandingResult(
            intent=QueryIntent.REPRESENTATIVE_INQUIRY,
            cleaned_query=q_clean,
            property_id=resolved_prop_id,
            requires_retrieval=False,
            semantic_analysis=analysis,
            conversation_state=dst_state,
        )

    # 5e. Property-Specific Semantic Intents & Open-World Property Q&A
    if resolved_prop_id:
        if analysis.intent in {
            QueryIntent.PROPERTY_QA,
            QueryIntent.VALUATION_EXPLANATION,
            QueryIntent.STATUS_INQUIRY,
            QueryIntent.PROPERTY_POSSESSION_INQUIRY,
            QueryIntent.PROPERTY_LIENS_INQUIRY,
            QueryIntent.VALIDITY_VERIFICATION,
            QueryIntent.DOCUMENT_RETRIEVAL,
            QueryIntent.PROPERTY_DEAL_INQUIRY,
            QueryIntent.PROPERTY_ADDRESS_INQUIRY,
        }:
            return QueryUnderstandingResult(
                intent=analysis.intent,
                cleaned_query=q_clean,
                property_id=resolved_prop_id,
                requires_retrieval=analysis.requires_retrieval,
                semantic_analysis=analysis,
                conversation_state=dst_state,
            )

    # 5f. Follow-up resolution when property_id is missing for property-scoped questions
    if resolved_prop_id is None:
        if analysis.intent == QueryIntent.PROPERTY_LIENS_INQUIRY:
            return QueryUnderstandingResult(
                intent=QueryIntent.FOLLOW_UP,
                cleaned_query=q_clean,
                property_id=None,
                direct_answer=(
                    "In bank auctions (including SARFAESI foreclosures), properties are auctioned on an "
                    "'As is where is, As is what is, and Whatever there is' basis. However, legal liability "
                    "depends on the nature of the claim:\n\n"
                    "• **Prior Bank Mortgages**: A sale by a first-charge secured creditor generally extinguishes "
                    "subsequent unconsented consensual mortgages upon issuance of the Sale Certificate (SARFAESI Rule 9).\n"
                    "• **Statutory & Municipal Dues**: Unpaid property taxes, electricity arrears, or local authority charges "
                    "often attach to the property under local regulations and may transfer to the purchaser.\n"
                    "• **Notice Disclosures**: Banks are legally required to disclose known encumbrances in the published sale notice.\n\n"
                    "To audit specific disclosed encumbrances, condominium dues, or tax arrears for a listing, "
                    "please specify the property lot number (e.g. *'Are there any liens on Lot 1168?'*)."
                ),
                action_links=list(DEFAULT_SUGGESTED_ACTIONS),
                requires_retrieval=False,
                semantic_analysis=analysis,
                conversation_state=dst_state,
            )
        if analysis.intent in {
            QueryIntent.VALUATION_EXPLANATION,
            QueryIntent.STATUS_INQUIRY,
            QueryIntent.PROPERTY_POSSESSION_INQUIRY,
            QueryIntent.VALIDITY_VERIFICATION,
            QueryIntent.PROPERTY_DEAL_INQUIRY,
            QueryIntent.PROPERTY_ADDRESS_INQUIRY,
        }:
            return QueryUnderstandingResult(
                intent=QueryIntent.FOLLOW_UP,
                cleaned_query=q_clean,
                property_id=None,
                direct_answer=(
                    "Enter a lot number, such as 2231, or choose a listing on the dashboard."
                ),
                action_links=list(DEFAULT_SUGGESTED_ACTIONS),
                requires_retrieval=False,
                semantic_analysis=analysis,
                conversation_state=dst_state,
            )

    # 5g. Default General Investigative Underwriting
    return QueryUnderstandingResult(
        intent=QueryIntent.INVESTIGATIVE_UNDERWRITING,
        cleaned_query=q_clean,
        property_id=resolved_prop_id,
        requires_retrieval=True,
        semantic_analysis=analysis,
        conversation_state=dst_state,
    )
