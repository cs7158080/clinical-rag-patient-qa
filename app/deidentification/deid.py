"""
deid.py — Pass 1 de-identification orchestrator.

Public API
----------
deidentify_text(text, patient_folder_name, name_variants, reid_map, source_path) -> str
sweep_reid_values(text, reid_map, skip_values=frozenset()) -> str
collect_name_variants(patient_folder_name, header_name) -> list[str]
name_words(names) -> set[str]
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
    is_matchable_value,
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
) -> str:
    """Apply Pass 1 de-identification to *text*.

    Steps applied in order
    ----------------------
    1. Hebrew NER — detects PER (persons) and ORG (institutions) entities on
       the RAW text, so offsets are valid and the model never sees tokens.
       Skipped if NER model is not loaded.
    2. Patient name replacement — deterministic: every full form (folder name
       + header name) → the patient token, then each word (≥2 chars) of every
       form → its own token. Whole word + one optional prefix letter
       (`value_regex`), so a name never matches inside another word.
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

        # Sort by start offset descending so replacements don't shift offsets
        entities_sorted = sorted(entities, key=lambda e: e["start"], reverse=True)

        for entity in entities_sorted:
            entity_text = entity["text"]
            entity_label = entity["label"]

            start = entity["start"]
            end = entity["end"]

            # Guard against model noise: a real Hebrew name has at least two
            # characters and at least one Hebrew letter, and is word-aligned —
            # subword fragments (e.g. "רה" inside "ואמרה") mangle regular
            # words when their span is replaced.
            if (
                len(entity_text.strip()) < 2
                or not re.search(r"[֐-׿]", entity_text)
            ):
                continue
            if (start > 0 and text[start - 1].isalpha()) or (
                end < len(text) and text[end].isalpha()
            ):
                continue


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

            # Replace the specific span (offset-based, since we sorted descending)
            text = text[:start] + token + text[end:]

    # ------------------------------------------------------------------
    # Step 2 — deterministic patient-name replacement (item 6)
    # ------------------------------------------------------------------
    forms = [patient_folder_name] + list(name_variants)
    # Full forms (two words or more) → the patient token, longest first.
    full_forms = sorted(
        {f.strip() for f in forms if f and len(f.split()) >= 2}, key=len, reverse=True
    )
    for form in full_forms:
        text = value_regex(form).sub(lambda m: m.group(1) + patient_token, text)

    # Each word of every form (first / last name alone) — clinical notes
    # usually use the first name, which NER catches only sometimes. Each word
    # gets its own token so re-identification restores the exact original
    # text. These words are replaced only in this patient's own files (N5):
    # the global sweep skips other patients' name words.
    for word in sorted(name_words(forms), key=len, reverse=True):
        word_token = add_entity(reid_map, "PERSON", word)
        text = value_regex(word).sub(lambda m, t=word_token: m.group(1) + t, text)

    # ------------------------------------------------------------------
    # Step 3 — regex-based PII replacement
    # ------------------------------------------------------------------
    # National ID (9-digit sequences)
    def _replace_national_id(match: re.Match) -> str:
        return add_entity(reid_map, "ID", match.group(0))

    text = re.sub(NATIONAL_ID_REGEX, _replace_national_id, text)

    # Phone numbers
    def _replace_phone(match: re.Match) -> str:
        return add_entity(reid_map, "PHONE", match.group(0))

    text = re.sub(PHONE_REGEX, _replace_phone, text)

    # Email addresses
    def _replace_email(match: re.Match) -> str:
        return add_entity(reid_map, "EMAIL", match.group(0))

    text = re.sub(EMAIL_REGEX, _replace_email, text)

    return text


def sweep_reid_values(
    text: str, reid_map: dict, skip_values: "frozenset[str] | set[str]" = frozenset()
) -> str:
    """Final deterministic sweep — replace any known re-id map value still
    present in *text* with its token.

    Mirrors the Pass 2 reid_map check exactly (same `value_regex` matcher: a
    whole word with one optional prefix letter, never a fragment inside a
    word), so a value that would fail validation is replaced instead of
    blocking the file. Handles
    names NER caught in one block but missed in another. Longer values are
    replaced first so full names win over their component words. Values that
    are short or purely ASCII-alphanumeric are skipped
    (`is_matchable_value`): digits/IDs are already handled by the structural
    regexes, and such values could otherwise match inside token hex strings
    and corrupt them.

    *skip_values* are left alone: single words of OTHER patients' names (N5) —
    they are replaced only in their own patient's files (`אלי` is also
    "to me"). Pass 2 must get the same set.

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
# Patient name forms (item 6)
# ---------------------------------------------------------------------------

def collect_name_variants(patient_folder_name: str, header_name: "str | None") -> "list[str]":
    """The patient's name forms: the folder name, then the header `שם:` value.

    Both sources are always used, even when they disagree completely — a
    mismatch never blocks the file (item 6: misfiled-document detection is
    dropped on purpose). The filename is not a name source. Deduplicated,
    folder name first; empty list when the folder name is empty.
    """
    if not patient_folder_name or not patient_folder_name.strip():
        return []
    forms = [patient_folder_name.strip()]
    if header_name and header_name.strip() and header_name.strip() not in forms:
        forms.append(header_name.strip())
    return forms


def name_words(names: "list[str] | set[str]") -> "set[str]":
    """Single words (≥2 chars, edge punctuation stripped) of the given name forms."""
    words: "set[str]" = set()
    for name in names:
        for word in (name or "").split():
            word = word.strip(".,;:()-")
            if len(word) >= 2:
                words.add(word)
    return words
