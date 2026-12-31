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
# Digit guards, not \b: an ID glued to a letter must match too.
NATIONAL_ID_REGEX = r"(?<!\d)(?:\d{9}|\d{8}-\d|\d{8})(?!\d)"

EMAIL_REGEX = r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"

TOKEN_REGEX = r"(?:PERSON|INST|ID|PHONE|EMAIL)_[0-9a-f]{64}"

import re
from functools import lru_cache

_PREFIX_LETTERS = "והבלמשכ"
_ONE_PREFIX = f"[{_PREFIX_LETTERS}]?"
_OWN_NAME_PREFIX = f"(?:ו[הבלמשכ]|ש[הבלמכ]|כש|מה|[{_PREFIX_LETTERS}])?"

# Word's smart quotes rewrite the apostrophe of a name.
_QUOTE_CLASSES = ("['’‘׳]", '["”“״]')


def is_matchable_value(value: "str | None") -> bool:
    """True for values matched as whole words; short / ASCII values could match inside token hex."""
    return bool(value) and len(value) >= 2 and not re.fullmatch(r"[0-9A-Za-z_]+", value)


def value_pattern(value: str) -> str:
    """Regex source for *value*; all quote variants are interchangeable."""
    return "".join(
        next((cls for cls in _QUOTE_CLASSES if ch in cls[1:-1]), re.escape(ch))
        for ch in value
    )


@lru_cache(maxsize=4096)
def value_regex(value: str, own_name: bool = False) -> "re.Pattern[str]":
    """*value* as a whole word with an optional prefix (group 1): one letter, up to two for *own_name*."""
    prefix = _OWN_NAME_PREFIX if own_name else _ONE_PREFIX
    return re.compile(rf"(?<!\w)({prefix}){value_pattern(value)}(?!\w)")


_HEBREW_LETTER = re.compile(r"[֐-׿]")
_ACRONYM_QUOTES = "\"'״׳"

_NEVER_REPLACE_FIXED: "tuple[str, ...]" = (
    "אמא", "אבא", "סבא", "סבתא", "אחות", "אח",
    "ריור", "סטופינג", "לטרלי", "מורפו", "מובנות", "פומי", "שורוק", "סגול", "צירה",
    "לא",
    # Ordinary words the NER model tagged as names in the test corpus.
    "יפה", "מתוק", "חולה", "גריה", "גרייה", "צליל", "מוצק", "שקד שישי", "דו", "בש",
    'אוצ"מ', "א.א.ג", "א.א.ג.", "א.ג", 'ח"מ', 'קלת"ק', 'קופ"ח', 'ש"צ',
    "נישט", "פון", "לס", "הער-זי-זיי",
)


@lru_cache(maxsize=1)
def never_replace_phrases() -> "tuple[str, ...]":
    """Fixed phrases + domain names + domain synonyms."""
    from app.ingestion.adapter_a import DOMAIN_HEADERS, DOMAIN_SYNONYMS  # noqa: PLC0415

    phrases = dict.fromkeys(_NEVER_REPLACE_FIXED)
    phrases.update(dict.fromkeys(DOMAIN_HEADERS))
    phrases.update(dict.fromkeys(DOMAIN_SYNONYMS))
    return tuple(phrases)


def never_replace_intervals(text: str) -> "list[tuple[int, int]]":
    return [
        m.span() for phrase in never_replace_phrases()
        for m in value_regex(phrase).finditer(text)
    ]


def is_never_replaced(value: str) -> bool:
    """True when *value* is exactly one never-replace phrase, with an optional prefix letter."""
    return any(value_regex(p).fullmatch(value) for p in never_replace_phrases())


def _inside(s: int, e: int, intervals: "list[tuple[int, int]]") -> bool:
    return any(ps <= s and e <= pe for ps, pe in intervals)


def _keep_part(text: str, s: int, e: int, never: "list[tuple[int, int]]") -> bool:
    part = text[s:e]
    if len(part) < 2 or not _HEBREW_LETTER.search(part):
        return False
    before = text[s - 1] if s > 0 else ""
    after = text[e] if e < len(text) else ""
    if before.isalpha() or after.isalpha():
        return False
    if (before and before in _ACRONYM_QUOTES) or (after and after in _ACRONYM_QUOTES):
        return False
    if _inside(s, e, never):
        return False
    words = [m.span() for m in re.finditer(r"\S+", part)]
    return not all(_inside(s + ws, s + we, never) for ws, we in words)


def kept_entity_spans(text: str, entities: "list[dict]") -> "list[dict]":
    """NER spans split at line breaks, guarded, and merged where they overlap."""
    never = never_replace_intervals(text)
    parts = []
    for ent in entities:
        start, end = ent["start"], ent["end"]
        for m in re.finditer(r"[^\r\n]+", text[start:end]):
            s, e = start + m.start(), start + m.end()
            while s < e and text[s].isspace():
                s += 1
            while e > s and text[e - 1].isspace():
                e -= 1
            if _keep_part(text, s, e, never):
                parts.append((s, e, ent["label"]))

    merged: "list[list]" = []  # [start, end, label, longest part length]
    for s, e, label in sorted(parts):
        if merged and s < merged[-1][1]:
            last = merged[-1]
            if e - s > last[3]:
                last[2], last[3] = label, e - s
            last[1] = max(last[1], e)
        else:
            merged.append([s, e, label, e - s])
    return [
        {"text": text[s:e], "label": label, "start": s, "end": e}
        for s, e, label, _ in merged
    ]
