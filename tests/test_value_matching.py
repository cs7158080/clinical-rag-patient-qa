"""
test_value_matching.py — whole-word matching of re-id map values (T3 23b-2).

The sweep and the Pass 2 known-value check share one matcher, `value_regex`:
a value matches only as a whole word, optionally with ONE attached prefix
letter (ו/ה/ב/ל/מ/ש/כ). The prefix letter stays outside the token.
All data is fictitious.
"""

import re

import pytest

from app.deidentification.deid import sweep_reid_values
from app.deidentification.patterns import value_regex
from app.deidentification.reid_map import add_entity, reidentify_text
from app.deidentification.validation import validate_deidentified


def _matches(value: str, text: str) -> "list[str]":
    return [m.group(0) for m in re.finditer(value_regex(value), text)]


# ---------------------------------------------------------------------------
# value_regex
# ---------------------------------------------------------------------------

def test_whole_word_matches():
    assert _matches("שרי", "דיברתי עם שרי אתמול") == ["שרי"]


def test_one_prefix_letter_allowed():
    assert _matches("שרי", "דיברתי עם לשרי") == ["לשרי"]
    assert _matches("שרי", "ושרי הגיעה") == ["ושרי"]


@pytest.mark.parametrize("value, text", [
    ("ליפה", "בשליפה"),                   # fragment inside a word, two letters before it
    ("לוג", "מודעות פונולוגית"),          # fragment in the middle of a word
    ("שרי", "ושבשרי"),                    # two prefix letters
    ("שרי", "שריפה"),                     # value is only the start of a word
])
def test_fragment_inside_word_does_not_match(value, text):
    assert _matches(value, text) == []


def test_accepted_cost_prefix_rule_matches_inside_shlav():
    """N4 (rejected by user): `לב` is also replaced inside `שלב` — accepted cost."""
    assert _matches("לב", "שלב ראשון") == ["שלב"]


def test_multi_word_value():
    assert _matches("אירית וייס", "הגיעה אירית וייס היום") == ["אירית וייס"]
    assert _matches("אירית וייס", "הגיעה באירית וייסמן") == []


def test_punctuation_neighbours_are_boundaries():
    assert _matches("שרי", "(שרי), שרי. שרי\nשרי") == ["שרי", "שרי", "שרי", "שרי"]


def test_value_with_regex_metacharacters():
    assert _matches("א+ב", "הוא א+ב כאן") == ["א+ב"]


# ---------------------------------------------------------------------------
# sweep_reid_values
# ---------------------------------------------------------------------------

def test_sweep_does_not_break_words():
    reid_map: dict = {}
    add_entity(reid_map, "PERSON", "ליפה")
    add_entity(reid_map, "PERSON", "לוג")
    text = "בשליפה ומודעות פונולוגית"
    assert sweep_reid_values(text, reid_map) == text


def test_sweep_replaces_whole_word_and_keeps_prefix_outside_token():
    reid_map: dict = {}
    token = add_entity(reid_map, "PERSON", "שרי")
    swept = sweep_reid_values("אמרתי לשרי וגם שרי הסכימה", reid_map)
    assert swept == f"אמרתי ל{token} וגם {token} הסכימה"
    assert reidentify_text(reid_map, swept) == "אמרתי לשרי וגם שרי הסכימה"


def test_sweep_longer_value_first():
    reid_map: dict = {}
    full = add_entity(reid_map, "PERSON", "אירית וייס")
    add_entity(reid_map, "PERSON", "וייס")
    assert sweep_reid_values("פגשתי את אירית וייס", reid_map) == f"פגשתי את {full}"


# ---------------------------------------------------------------------------
# Pass 2 known-value check — identical matcher
# ---------------------------------------------------------------------------

def test_pass2_does_not_block_fragment_inside_word():
    reid_map: dict = {}
    add_entity(reid_map, "PERSON", "ליפה")
    assert validate_deidentified("התקשתה בשליפה של מילים", reid_map).failure_type != "reid_map"


def test_pass2_blocks_whole_word_and_prefixed_value():
    reid_map: dict = {}
    add_entity(reid_map, "PERSON", "שרי")
    for text in ("דיברתי עם שרי", "דיברתי עם לשרי"):
        result = validate_deidentified(text, reid_map)
        assert result.passed is False
        assert result.failure_type == "reid_map"


def test_sweep_and_pass2_agree():
    """Whatever the sweep leaves behind, Pass 2 must not block on (no gate/sanitizer drift)."""
    reid_map: dict = {}
    for v in ("בש", "שרי", "לב", "ליפה"):
        add_entity(reid_map, "PERSON", v)
    text = "בשליפה, שלב ראשון, עם שרי ולב טוב, בש"
    swept = sweep_reid_values(text, reid_map)
    assert validate_deidentified(swept, reid_map).failure_type != "reid_map"
