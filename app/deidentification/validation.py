"""
validation.py — Pass 2 de-identification validation gate.

Three complementary checks confirm that a piece of text has been fully
de-identified before it is allowed to proceed to external services (Cohere,
Pinecone, Claude).

Public API
----------
validate_deidentified(text, reid_map, skip_values=frozenset(), ner_rescan=True) -> ValidationResult

ValidationResult.passed        — True if all checks passed
ValidationResult.failure_type  — "regex" | "reid_map" | "ner_rescan" | None
ValidationResult.found         — unreplaced NER entities (failure_type "ner_rescan");
                                 the pipeline adds and replaces them (N1, not a block)
                                 and re-checks with ner_rescan=False
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from .patterns import (
    EMAIL_REGEX,
    NATIONAL_ID_REGEX,
    PHONE_REGEX,
    TOKEN_REGEX,
    is_matchable_value,
    kept_entity_spans,
    value_regex,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------

@dataclass
class ValidationResult:
    passed: bool
    failure_type: Optional[str] = None
    found: "list[dict]" = field(default_factory=list)


# ---------------------------------------------------------------------------
# Regex patterns for residual PII detection
# ---------------------------------------------------------------------------

_REGEX_PATTERNS: "dict[str, str]" = {
    "national_id": NATIONAL_ID_REGEX,
    "email":       EMAIL_REGEX,
    "phone":       PHONE_REGEX,
}

# Pattern that a valid de-identified token must match
_TOKEN_PATTERN = re.compile(r"^(PERSON|INST)_[0-9a-f]{64}$")


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def _check_regex_patterns(text: str) -> bool:
    """Return True (clean) if none of the known PII regex patterns match *text*."""
    for name, pattern in _REGEX_PATTERNS.items():
        match = re.search(pattern, text)
        if match:
            logger.warning(
                "validation: regex check failed — pattern '%s' matched %r.", name, match.group(0)
            )
            return False
    return True


def _check_reid_map_values(
    text: str, reid_map: dict, skip_values: "frozenset[str] | set[str]" = frozenset()
) -> bool:
    """Return True (clean) if no value from the re-id map appears in *text*.

    Values the sweep word-matches use the identical matcher (`value_regex`:
    whole word + one optional prefix letter), so the gate never blocks on a
    fragment the sweep correctly left alone. Short / ASCII-alphanumeric values
    (which the sweep skips) are still checked as raw substrings.
    *skip_values* (other patients' single name words, N5) are the values the
    sweep was told to leave alone, so they are not checked here either.
    A hit means a substitution was missed during Pass 1.
    """
    for raw_value in reid_map.values():
        if not raw_value or raw_value in skip_values:
            continue
        if is_matchable_value(raw_value):
            hit = value_regex(raw_value).search(text) is not None
        else:
            hit = raw_value in text
        if hit:
            logger.warning(
                "validation: reid_map check failed — plaintext value %r found in the text.",
                raw_value,
            )
            return False
    return True


def _ner_rescan(text: str) -> "tuple[bool, list[dict]]":
    """(clean, unreplaced entities): NER must find no unreplaced PER/ORG entity.

    When the NER model is not loaded the behavior depends on run_mode:
    production — fail-closed (returns False, the file is blocked);
    test       — skipped with a warning (returns True).
    An entity is acceptable only if its text matches the PERSON_xxx or INST_xxx
    token format — meaning it was already de-identified in Pass 1.
    """
    from .ner import extract_entities, is_model_loaded  # noqa: PLC0415

    if not is_model_loaded():
        from ..config import get_config  # noqa: PLC0415
        if get_config().run_mode == "production":
            logger.error(
                "validation: NER model is not loaded in production mode — "
                "failing validation (fail-closed)."
            )
            return False, []
        logger.warning(
            "validation: NER model not loaded (test mode) — skipping NER re-scan."
        )
        return True, []

    try:
        entities = extract_entities(text)
    except Exception as exc:  # noqa: BLE001
        logger.error("validation: NER re-scan raised an exception: %s", exc)
        # Conservative: if NER fails we cannot confirm safety — treat as failure
        return False, []

    # Same guards as Pass 1 (shared `kept_entity_spans`), so the validator is
    # never stricter than the sanitizer. Tokens are already masked by the caller.
    found = [
        e for e in kept_entity_spans(text, entities)
        if not _TOKEN_PATTERN.match(e["text"])
    ]
    for entity in found:
        logger.warning(
            "validation: NER re-scan found unreplaced %s entity %r.",
            entity["label"],
            entity["text"],
        )
    return not found, found


# ---------------------------------------------------------------------------
# Main gate
# ---------------------------------------------------------------------------

_TOKEN_SCRUB = re.compile(TOKEN_REGEX)


def validate_deidentified(
    text: str,
    reid_map: dict,
    skip_values: "frozenset[str] | set[str]" = frozenset(),
    ner_rescan: bool = True,
) -> ValidationResult:
    """Run all three de-identification validation checks in order.

    Checks are applied in order: regex → reid_map → ner_rescan.
    The first failure short-circuits — subsequent checks are not run.

    Returns a ValidationResult with passed=True only when all three checks
    pass. When the NER model is not loaded, ner_rescan fails in production
    (fail-closed) and is skipped with a warning in test mode.
    """
    # Mask tokens first — they are trusted placeholders, and their 64-char
    # hex content otherwise trips the checks (NER tags hex fragments as PER,
    # and digit-only map values can substring-match inside the hex).
    text = _TOKEN_SCRUB.sub(" ", text)

    if not _check_regex_patterns(text):
        return ValidationResult(passed=False, failure_type="regex")

    if not _check_reid_map_values(text, reid_map, skip_values):
        return ValidationResult(passed=False, failure_type="reid_map")

    if not ner_rescan:
        return ValidationResult(passed=True)

    clean, found = _ner_rescan(text)
    if not clean:
        return ValidationResult(passed=False, failure_type="ner_rescan", found=found)

    return ValidationResult(passed=True)
