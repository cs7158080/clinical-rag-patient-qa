"""
deid.py — Pass 1 de-identification orchestrator.

Public API
----------
deidentify_text(text, patient_folder_name, name_variants, reid_map, source_path) -> str
sweep_reid_values(text, reid_map, skip_values=frozenset()) -> str
collect_name_variants(patient_folder_name, header_name) -> list[str]
name_words(names) -> set[str]
surname_words(patient_folder_name) -> set[str]
"""

import logging
import re

from .reid_map import add_entity
from .ner import extract_entities, is_model_loaded

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Compiled regex patterns for structural PII
# ---------------------------------------------------------------------------

from .patterns import (  # noqa: F401 (re-export)
    EMAIL_REGEX,
    NATIONAL_ID_REGEX,
    PHONE_REGEX,
    TOKEN_REGEX,
    is_matchable_value,
    kept_entity_spans,
    value_pattern,
    value_regex,
)


# ---------------------------------------------------------------------------
# Pass 1 orchestrator
# ---------------------------------------------------------------------------

def deidentify_text(
    text: str,
    patient_folder_name: str,
    name_variants: "list[str]",
    reid_map: dict,
    source_path: str,
    ner_found: "set[str] | None" = None,
) -> str:
    """Apply Pass 1 de-identification to *text*.

    Steps applied in order
    ----------------------
    1. Hebrew NER — detects PER (persons) and ORG (institutions) entities on
       the RAW text, so offsets are valid and the model never sees tokens.
       Skipped if NER model is not loaded.
    2. Patient name replacement — full forms → patient token, each word → own token;
       surname words also inside longer words.
    3. Regex replacement — national ID (9-digit), phone, email.

    Parameters
    ----------
    text:                 Raw document text (after signature-block stripping).
    patient_folder_name:  Canonical patient identifier (the folder name).
    name_variants:        Name forms of this patient (from
                          collect_name_variants).  May include the folder name
                          itself; deduplication is not required here.
    reid_map:             Mutable re-id map dict; updated in-place.
    source_path:          Source file path — used only in log messages (no PII).
    ner_found:            Optional set that collects every NER-found value.

    Returns
    -------
    De-identified text string.
    """
    # ------------------------------------------------------------------
    # Step 1 — Hebrew NER for persons and institutions.
    # Runs FIRST, on the raw text: entity offsets stay valid, and the model
    # never sees replacement tokens (their hex content confuses it).
    # ------------------------------------------------------------------
    patient_token = add_entity(reid_map, "PERSON", patient_folder_name)

    if is_model_loaded():
        try:
            entities = extract_entities(text)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "deidentify_text: NER extraction failed for %s: %s", source_path, exc
            )
            entities = []

        for entity in reversed(kept_entity_spans(text, entities)):
            entity_text = entity["text"]
            entity_label = entity["label"]
            start = entity["start"]
            end = entity["end"]

            if entity_label == "PER":
                token = add_entity(reid_map, "PERSON", entity_text)
                # Warn if this is a person who is NOT the patient
                if token != patient_token:
                    logger.info(
                        "deidentify_text: additional PER entity detected. "
                        "token=%s source=%s",
                        token,
                        source_path,
                    )
            elif entity_label == "ORG":
                token = add_entity(reid_map, "INST", entity_text)
            else:
                continue

            if ner_found is not None:
                ner_found.add(entity_text)
            text = text[:start] + token + text[end:]

    # ------------------------------------------------------------------
    # Step 2 — deterministic patient-name replacement
    # ------------------------------------------------------------------
    forms = [patient_folder_name] + list(name_variants)
    full_forms = sorted(
        {f.strip() for f in forms if f and len(f.split()) >= 2}, key=len, reverse=True
    )
    for form in full_forms:
        text = value_regex(form, own_name=True).sub(lambda m: m.group(1) + patient_token, text)

    # Own token per word so re-identification restores the exact text.
    for word in sorted(name_words(forms), key=len, reverse=True):
        word_token = add_entity(reid_map, "PERSON", word)
        text = value_regex(word, own_name=True).sub(lambda m, t=word_token: m.group(1) + t, text)

    # Surnames also when glued to other letters (more prefixes, a missing space).
    for word in sorted(surname_words(patient_folder_name), key=len, reverse=True):
        text = re.sub(value_pattern(word), add_entity(reid_map, "PERSON", word), text)

    # ------------------------------------------------------------------
    # Step 3 — regex-based PII replacement. Tokens are masked first: their
    # hex holds digit runs the phone / ID regexes would match.
    # ------------------------------------------------------------------
    text, tokens = _mask_tokens(text)

    def _replacer(entity_type: str):
        def _replace(match: re.Match) -> str:
            tokens.append(add_entity(reid_map, entity_type, match.group(0)))
            return chr(_MASK_BASE + len(tokens) - 1)
        return _replace

    text = re.sub(NATIONAL_ID_REGEX, _replacer("ID"), text)
    text = re.sub(PHONE_REGEX, _replacer("PHONE"), text)
    text = re.sub(EMAIL_REGEX, _replacer("EMAIL"), text)

    return _unmask_tokens(text, tokens)


# One Supplementary Private Use Area-A character per masked token.
_MASK_BASE = 0xF0000
_MASK_CHARS = re.compile("[\U000F0000-\U000FFFFD]")
_TOKEN_RE = re.compile(TOKEN_REGEX)


def _mask_tokens(text: str) -> "tuple[str, list[str]]":
    """Replace every token by one mask character; return (text, tokens)."""
    text = _MASK_CHARS.sub("", text)
    tokens: "list[str]" = []

    def _mask(match: re.Match) -> str:
        tokens.append(match.group(0))
        return chr(_MASK_BASE + len(tokens) - 1)

    return _TOKEN_RE.sub(_mask, text), tokens


def _unmask_tokens(text: str, tokens: "list[str]") -> str:
    return _MASK_CHARS.sub(lambda m: tokens[ord(m.group(0)) - _MASK_BASE], text)


def sweep_reid_values(
    text: str, reid_map: dict, skip_values: "frozenset[str] | set[str]" = frozenset()
) -> str:
    """Final deterministic sweep — replace any known re-id map value still
    present in *text* with its token.

    Mirrors the Pass 2 reid_map check exactly (same `value_regex` matcher),
    so a value that would fail validation is replaced instead of blocking the
    file. Handles
    names NER caught in one block but missed in another. Longer values are
    replaced first so full names win over their component words. Values that
    are short or purely ASCII-alphanumeric are skipped
    (`is_matchable_value`): digits/IDs are already handled by the structural
    regexes, and such values could otherwise match inside token hex strings
    and corrupt them.

    *skip_values* (other patients' name words) are left alone; Pass 2 must get
    the same set.

    The PERSON_ prefix is safe for any entity type — re-identification
    resolves tokens by hash, not by prefix.
    """
    for hash_hex, value in sorted(
        reid_map.items(), key=lambda kv: len(kv[1] or ""), reverse=True
    ):
        if not is_matchable_value(value) or value in skip_values:
            continue
        token = f"PERSON_{hash_hex}"
        text = value_regex(value).sub(lambda m: m.group(1) + token, text)
    return text


# ---------------------------------------------------------------------------
# Patient name forms
# ---------------------------------------------------------------------------

def collect_name_variants(patient_folder_name: str, header_name: "str | None") -> "list[str]":
    """Folder name, then the header `שם:` value — both always, never a conflict."""
    if not patient_folder_name or not patient_folder_name.strip():
        return []
    forms = [patient_folder_name.strip()]
    if header_name and header_name.strip() and header_name.strip() not in forms:
        forms.append(header_name.strip())
    return forms


def name_words(names: "list[str] | set[str]") -> "set[str]":
    """Words of at least two characters in the given names."""
    words: "set[str]" = set()
    for name in names:
        for word in (name or "").split():
            word = word.strip(".,;:()-")
            if len(word) >= 2:
                words.add(word)
    return words


_MIN_GLUED_SURNAME = 3  # shorter ones occur inside hundreds of ordinary words


def surname_words(patient_folder_name: str) -> "set[str]":
    """Folder-name words after the first ("first-name surname"), long enough to match inside words."""
    return {
        w for w in name_words([" ".join((patient_folder_name or "").split()[1:])])
        if len(w) >= _MIN_GLUED_SURNAME and is_matchable_value(w)
    }
