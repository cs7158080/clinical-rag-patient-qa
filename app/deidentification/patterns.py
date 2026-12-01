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

# A de-identification token: TYPE_<64 lowercase hex>. Pass 1 masks tokens
# before its regex steps and Pass 2 scrubs them before its checks — the hex
# content otherwise contains digit runs that PHONE / ID regexes match (K5).
TOKEN_REGEX = r"(?:PERSON|INST|ID|PHONE|EMAIL)_[0-9a-f]{64}"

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


# ---------------------------------------------------------------------------
# NER span guards — shared by Pass 1 and the Pass 2 re-scan (T3 part 3)
# ---------------------------------------------------------------------------

_HEBREW_LETTER = re.compile(r"[֐-׿]")

# 23b-1: a span next to a quote mark is an acronym part (ש"ח, ג'), not a name.
# The dot is deliberately NOT a guard character (N3).
_ACRONYM_QUOTES = "\"'״׳"  # " ' ״ ׳

# 23c: phrases NER must never replace, matched by position (+ one prefix letter).
# Domains and domain synonyms are added from the adapter constants at first use.
_NEVER_REPLACE_FIXED: "tuple[str, ...]" = (
    # (1) family members
    "אמא", "אבא", "סבא", "סבתא", "אחות", "אח",
    # (4) clinical terms the model tags as names
    "ריור", "סטופינג", "לטרלי", "מורפו", "מובנות", "פומי", "שורוק", "סגול", "צירה",
    # (5) N3: `לא` is cut out of the dot acronym `לא.א.ג`
    "לא",
)


@lru_cache(maxsize=1)
def never_replace_phrases() -> "tuple[str, ...]":
    """The 23c list: fixed phrases + the 14 domains + every domain synonym."""
    from app.ingestion.adapter_a import DOMAIN_HEADERS, DOMAIN_SYNONYMS  # noqa: PLC0415

    phrases = dict.fromkeys(_NEVER_REPLACE_FIXED)
    phrases.update(dict.fromkeys(DOMAIN_HEADERS))
    phrases.update(dict.fromkeys(DOMAIN_SYNONYMS))
    return tuple(phrases)


def never_replace_intervals(text: str) -> "list[tuple[int, int]]":
    """[start, end) of every never-replace occurrence in *text* (prefix letter included)."""
    return [
        m.span() for phrase in never_replace_phrases()
        for m in value_regex(phrase).finditer(text)
    ]


def _inside(s: int, e: int, intervals: "list[tuple[int, int]]") -> bool:
    return any(ps <= s and e <= pe for ps, pe in intervals)


def _keep_part(text: str, s: int, e: int, never: "list[tuple[int, int]]") -> bool:
    part = text[s:e]
    if len(part) < 2 or not _HEBREW_LETTER.search(part):
        return False
    before = text[s - 1] if s > 0 else ""
    after = text[e] if e < len(text) else ""
    # Word-aligned: a subword fragment ("רה" in "ואמרה") is model noise.
    if before.isalpha() or after.isalpha():
        return False
    if (before and before in _ACRONYM_QUOTES) or (after and after in _ACRONYM_QUOTES):
        return False
    if _inside(s, e, never):
        return False
    # N6: every word of the span lies inside never-replace occurrences (`סגול צירה`).
    words = [m.span() for m in re.finditer(r"\S+", part)]
    return not all(_inside(s + ws, s + we, never) for ws, we in words)


def kept_entity_spans(text: str, entities: "list[dict]") -> "list[dict]":
    """Apply the NER guards to *entities* found in *text*.

    Each span is first split at line breaks (N7) and trimmed; every part is
    kept only if it has ≥2 chars, a Hebrew letter, is word-aligned, is not
    next to a quote mark (23b-1) and is not covered by the never-replace list
    (23c, N6). Overlapping kept parts (several NER views) are merged into one
    span; the label of its longest part wins. Returns non-overlapping
    ``{"text", "label", "start", "end"}`` dicts sorted by start.
    """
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
