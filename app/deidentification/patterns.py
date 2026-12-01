"""
patterns.py — shared PII regex patterns.

Single source of truth for both Pass 1 (deid.py) and Pass 2 (validation.py),
so the two passes can never drift apart.
"""

# Israeli phone: contiguous, hyphen/space-segmented, and +972 forms.
# Digit-lookaround guards instead of \b (which fails around '+').
PHONE_REGEX = r"(?<!\d)(?:\+972[\s-]?|0)[1-9]\d?[\s-]?\d{3}[\s-]?\d{4}(?!\d)"

# National ID: 9 contiguous digits, hyphenated 8+1 (12345678-9), or bare
# 8 digits. Alternation order matters — longest form first.
NATIONAL_ID_REGEX = r"\b\d{9}\b|\b\d{8}-\d\b|\b\d{8}\b"

EMAIL_REGEX = r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"

# ---------------------------------------------------------------------------
# Whole-word matching of re-id map values (T3, 23b-2)
# ---------------------------------------------------------------------------

import re
from functools import lru_cache

# One-letter Hebrew prefixes that may be attached to a word: ו ה ב ל מ ש כ.
_PREFIX_LETTERS = "והבלמשכ"


def is_matchable_value(value: "str | None") -> bool:
    """True for values matched as whole words (sweep + Pass 2).

    Values shorter than two characters or purely ASCII alphanumeric (digits /
    IDs, already covered by the structural regexes, and able to match inside
    token hex strings) are not word-matched; Pass 2 still checks them as raw
    substrings.
    """
    return bool(value) and len(value) >= 2 and not re.fullmatch(r"[0-9A-Za-z_]+", value)


@lru_cache(maxsize=4096)
def value_regex(value: str) -> "re.Pattern[str]":
    """Compiled matcher for *value* as a whole word, with ONE optional prefix letter.

    Group 1 is the attached prefix letter (possibly empty), so a replacement
    keeps it outside the token: ``pattern.sub(lambda m: m.group(1) + token, text)``.
    The sweep and the Pass 2 known-value check both use this, so they can never
    disagree about what counts as "the value is still in the text".
    """
    return re.compile(rf"(?<!\w)([{_PREFIX_LETTERS}]?){re.escape(value)}(?!\w)")
