import pytest
from app.services.query_understanding import classify_query, QueryIntent


def test_client_substring_bug_fixed():
    # "client" contains "lien", but must NEVER be classified as a lien inquiry
    res = classify_query("Can you share the client details?")
    assert res.intent != QueryIntent.PROPERTY_LIENS_INQUIRY
    assert "as is where is" not in (res.direct_answer or "").lower()

    res2 = classify_query("Who is your primary client?")
    assert res2.intent != QueryIntent.PROPERTY_LIENS_INQUIRY


def test_general_educational_queries_route_to_terminology_without_property():
    for q in [
        "Explain lien priority",
        "What does encumbrance mean?",
        "How do I remove a lien?",
        "Are liens common in foreclosure auctions?",
        "What is an encumbrance certificate?",
    ]:
        res = classify_query(q)
        assert res.intent == QueryIntent.TERMINOLOGY, f"Failed for {q}"
        assert res.direct_answer is not None
        assert res.property_id is None


def test_general_educational_queries_preserve_terminology_even_with_drawer_open():
    # Even when user has Lot 1168 open in the drawer, asking general questions
    # must NOT hijack into an audit of Lot 1168
    for q in [
        "Explain lien priority",
        "What does encumbrance mean?",
        "How do I remove a lien?",
    ]:
        res = classify_query(q, property_id=1168)
        assert res.intent == QueryIntent.TERMINOLOGY, f"Failed for {q}"
        assert res.property_id is None


def test_linguistic_variations_for_property_liens_inquiry(db):
    queries = [
        "Is the property free from encumbrances?",
        "Are there outstanding liabilities?",
        "Does this property have any outstanding charges?",
        "Is the title marketable?",
        "Are there any pending claims against this property?",
        "Is there an existing mortgage?",
        "Are there any dues attached to this asset?",
        "Are there any statutory dues on this property?",
    ]
    for q in queries:
        res = classify_query(q, property_id=1168, db=db)
        assert res.intent == QueryIntent.PROPERTY_LIENS_INQUIRY, f"Failed for query: {q}"
        assert res.property_id == 1168
        assert res.requires_retrieval is True


def test_invalid_explicit_lot_with_active_drawer(db):
    # Asking for nonexistent Lot 999999 while drawer has 1168 open must NOT silently answer for 1168
    res = classify_query("Are there any liens on Lot #999999?", property_id=1168, db=db)
    assert res.property_id is None
    assert "999999" in (res.direct_answer or "")
    assert "not found" in (res.direct_answer or "").lower()


def test_liens_fallback_message_is_nuanced_without_property():
    res = classify_query("Is the property free from encumbrances?")
    assert res.intent == QueryIntent.FOLLOW_UP
    assert res.property_id is None
    assert "Prior Bank Mortgages" in res.direct_answer
    assert "Statutory & Municipal Dues" in res.direct_answer
    assert "Notice Disclosures" in res.direct_answer
