"""
test_ner_guards.py — NER span guards shared by Pass 1 and the Pass 2 re-scan
(T3 part 3: 23b-1 acronym guard, 23c never-replace list + N3, N6, N7).

The NER model is faked: it "finds" the spans each test lists, so only the
guards are under test. All names are fictitious.
"""

import pytest

from app.deidentification import deid, validation
from app.deidentification.patterns import is_never_replaced, kept_entity_spans, never_replace_phrases
from app.ingestion.adapter_a import DOMAIN_HEADERS, DOMAIN_SYNONYMS


def _span(text: str, value: str, label: str = "PER", nth: int = 0) -> dict:
    start = -1
    for _ in range(nth + 1):
        start = text.index(value, start + 1)
    return {"text": value, "label": label, "start": start, "end": start + len(value)}


def _kept(text: str, *values: str) -> "list[str]":
    return [e["text"] for e in kept_entity_spans(text, [_span(text, v) for v in values])]


# ---------------------------------------------------------------------------
# 23b-1 acronym guard
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, value", [
    ('עלות 30 ש"ח לשעה', "ש"),
    ("הגיע עם ג'ינס", "ינס"),
    ("לפי הנחיות מנכ״ל", "מנכ"),
    ("ציון ה׳ בכיתה", "ה"),
])
def test_span_next_to_quote_is_not_a_name(text, value):
    assert _kept(text, value) == []


def test_dot_is_not_an_acronym_guard():
    """N3: the guard is NOT extended to '.' — a name before a full stop stays a name."""
    assert _kept("דיברתי עם שרה.", "שרה") == ["שרה"]


# ---------------------------------------------------------------------------
# 23c never-replace list (by position) + N3 + N6
# ---------------------------------------------------------------------------

def test_never_replace_list_derived_from_code_constants():
    phrases = set(never_replace_phrases())
    assert set(DOMAIN_HEADERS) <= phrases
    assert set(DOMAIN_SYNONYMS) <= phrases
    assert {"אמא", "אח", "ריור", "סגול", "צירה", "לא"} <= phrases
    for excluded in ("אורל", "וייס", "דבדבן", "לימון", "גרין"):
        assert excluded not in phrases


@pytest.mark.parametrize("text, value", [
    ("הגיעה עם אמא שלה", "אמא"),
    ("לאמא אין זמן", "לאמא"),                   # one prefix letter + listed phrase
    ("עבודה על תחביר ומורפולוגיה", "תחביר"),
    ("מטרה: אוצר מילים", "אוצר מילים"),
    ("תנועות סגול וצירה", "סגול"),
    ("כתב לא.א.ג", "לא"),                        # N3
    ("עובד יפה מאוד", "יפה"),
    ("יש שקד שישי מוגדל", "שקד שישי"),
    ("לתת גריה וגרייה על השפתיים", "וגרייה"),
    ('הרחבת אוצ״מ בבית', "אוצ״מ"),
    ("בדיקת א.א.ג. עדכנית", "א.א.ג."),
])
def test_never_replace_phrase_is_skipped(text, value):
    assert _kept(text, value) == []


def test_never_replace_is_by_position_not_by_value():
    """Only the span inside a listed occurrence is skipped; a longer name is kept."""
    assert _kept("פגשתי את אמא רחל", "אמא רחל") == ["אמא רחל"]


def test_full_name_with_a_listed_word_is_kept():
    assert _kept("פגשתי את רבקי יפה", "רבקי יפה") == ["רבקי יפה"]


@pytest.mark.parametrize("value, expected", [
    ("יפה", True), ("וגריה", True), ('אוצ"מ', True), ("א.א.ג.", True),
    ("רבקי יפה", False), ("שקד שישי", True), ("שקד", False), ("צליל", True), ("דבדבן", False), ("שרי", False), ("123456789", False),
])
def test_is_never_replaced(value, expected):
    assert is_never_replaced(value) is expected


def test_span_made_only_of_never_replace_words_is_skipped():
    """N6: `סגול צירה` — every word lies inside a never-replace occurrence."""
    assert _kept("תרגול סגול צירה בהברות", "סגול צירה") == []


# ---------------------------------------------------------------------------
# N7 line-break split
# ---------------------------------------------------------------------------

def test_span_is_split_at_line_breaks_and_each_part_guarded():
    text = "עבודה על אורל מוטור\nטובי הגיעה"
    span = {"text": "מוטור\nטובי", "label": "PER",
            "start": text.index("מוטור"), "end": text.index("טובי") + 4}
    kept = kept_entity_spans(text, [span])
    assert [e["text"] for e in kept] == ["טובי"]    # `מוטור` is inside `אורל מוטור`


def test_overlapping_spans_from_several_views_are_merged():
    text = "פגשתי את רינה לוי היום"
    kept = kept_entity_spans(text, [_span(text, "רינה"), _span(text, "רינה לוי")])
    assert [e["text"] for e in kept] == ["רינה לוי"]


# ---------------------------------------------------------------------------
# Pass 1 and Pass 2 use the same guards
# ---------------------------------------------------------------------------

def _fake_ner(monkeypatch, module, finder):
    from app.deidentification import ner
    monkeypatch.setattr(ner, "is_model_loaded", lambda: True)
    monkeypatch.setattr(ner, "extract_entities", finder)
    if module is deid:
        monkeypatch.setattr(deid, "is_model_loaded", lambda: True)
        monkeypatch.setattr(deid, "extract_entities", finder)


def test_pass1_keeps_family_word_and_acronym(monkeypatch):
    text = 'אמא סיפרה ששילמה 30 ש"ח , רינה שמחה'
    _fake_ner(monkeypatch, deid, lambda t: [_span(t, "אמא"), _span(t, "ש", nth=2), _span(t, "רינה")])
    out = deid.deidentify_text(text, "כהן יוסי", ["כהן יוסי"], {}, "x.docx")
    assert out.startswith("אמא סיפרה")
    assert 'ש"ח' in out
    assert "רינה" not in out


def test_pass2_does_not_block_on_guarded_spans(monkeypatch):
    text = 'אמא סיפרה ששילמה 30 ש"ח, תרגול סגול צירה'
    _fake_ner(monkeypatch, validation,
              lambda t: [_span(t, "אמא"), _span(t, "ש", nth=2), _span(t, "סגול צירה")])
    assert validation.validate_deidentified(text, {}).passed
