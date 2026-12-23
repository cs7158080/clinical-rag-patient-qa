"""
extractor.py — LLM-based extraction: Hebrew NL query → structured QueryParams.

Uses Claude (extraction_model from config) with temperature=0.
Performs one application-level retry if the first response is not valid JSON
or violates the contract (unknown intent, date_from after date_to).
If both attempts fail, returns None — the caller is responsible for returning
CANT_UNDERSTAND_MESSAGE to the user.
"""

import json
import logging
from datetime import date

from anthropic import Anthropic

from app.config import AppConfig
from app.prompts.extraction import format_extraction_prompt, format_retry_prompt
from app.storage.models import QueryParams

logger = logging.getLogger(__name__)


def extract_query_params(
    question: str,
    patient_id: str,
    config: AppConfig,
) -> QueryParams | None:
    """Extract structured query parameters from a Hebrew free-text question.

    Parameters
    ----------
    question:   The user's Hebrew free-text question.
    patient_id: The pre-resolved patient ID (sha256 of patient folder name).
                This is merged into the returned QueryParams — never sent to the LLM.
    config:     AppConfig instance providing API key and model settings.

    Returns
    -------
    A QueryParams dataclass on success, or None if extraction fails after two attempts.
    """
    today = date.today().isoformat()
    client = Anthropic(api_key=config.anthropic_api_key)

    logger.info("Extracting query params for question (len=%d)", len(question))

    for attempt in range(2):
        system = format_retry_prompt(today) if attempt == 1 else format_extraction_prompt(today)

        response = client.messages.create(
            model=config.anthropic.extraction_model,
            max_tokens=256,
            temperature=config.anthropic.temperature_extraction,
            system=system,
            messages=[{"role": "user", "content": question}],
        )

        raw = response.content[0].text.strip()
        logger.info(f"Getting response:{raw}")

        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1]
            raw = raw.rsplit("```", 1)[0].strip()

        try:
            params = parse_extraction(raw, patient_id)
            logger.info(
                "Extracted params: intent=%s template=%s topic=%s date_from=%s date_to=%s session_limit=%s",
                params.intent,
                params.template_type,
                params.topic,
                params.date_from,
                params.date_to,
                params.session_limit,
            )
            return params
        except ValueError as e:   # JSONDecodeError and InvalidExtraction both subclass it
            logger.warning(
                "Extraction attempt %d produced invalid output (%s). Raw output: %r",
                attempt + 1,
                e,
                raw[:200],
            )

    logger.error("Both extraction attempts failed — returning None")
    return None


VALID_INTENTS = frozenset({"summarize", "find_specific", "check_domain", "compare_progress"})
VALID_TEMPLATE_TYPES = frozenset({"diagnosis", "clinic_visit_summary", "treatment_plan"})
_NULL_STRINGS = frozenset({"", "null", "none"})


class InvalidExtraction(ValueError):
    """The LLM output is JSON but violates the extraction contract; triggers a retry."""


def parse_extraction(raw: str, patient_id: str) -> QueryParams:
    """Parse and validate the extractor's JSON output into QueryParams.

    Raises ValueError (JSONDecodeError or InvalidExtraction) for output that must be retried.
    Optional slots with an invalid value are dropped to None with a warning.
    """
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise InvalidExtraction(f"expected a JSON object, got {type(data).__name__}")

    intent = data.get("intent") or "find_specific"
    if intent not in VALID_INTENTS:
        raise InvalidExtraction(f"intent {intent!r} is not one of {sorted(VALID_INTENTS)}")

    date_from = _iso_date_or_none(data.get("date_from"), "date_from")
    date_to = _iso_date_or_none(data.get("date_to"), "date_to")
    if date_from and date_to and date_from > date_to:
        raise InvalidExtraction(f"date_from {date_from} is after date_to {date_to}")

    return QueryParams(
        patient_id=patient_id,
        intent=intent,
        date_from=date_from,
        date_to=date_to,
        template_type=_enum_or_none(data.get("template_type"), VALID_TEMPLATE_TYPES, "template_type"),
        topic=_text_or_none(data.get("topic"), "topic"),
        session_limit=_positive_int_or_none(data.get("session_count"), "session_count"),
    )


def _is_null(value) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() in _NULL_STRINGS)


def _iso_date_or_none(value, field: str) -> str | None:
    """Return value as a canonical YYYY-MM-DD string, or None if null/invalid."""
    if _is_null(value):
        return None
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            pass
    logger.warning("Extraction: dropping invalid %s %r", field, value)
    return None


def _enum_or_none(value, allowed: frozenset, field: str) -> str | None:
    if _is_null(value):
        return None
    if isinstance(value, str) and value.strip() in allowed:
        return value.strip()
    logger.warning("Extraction: dropping %s %r outside %s", field, value, sorted(allowed))
    return None


def _text_or_none(value, field: str) -> str | None:
    if _is_null(value):
        return None
    if isinstance(value, str):
        return value.strip()
    logger.warning("Extraction: dropping non-string %s %r", field, value)
    return None


def _positive_int_or_none(value, field: str) -> int | None:
    """Accept 3, 3.0 or "3"; anything else (bools, fractions, words, < 1) → None."""
    if _is_null(value):
        return None
    number = None
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    if number is not None and number >= 1:
        return number
    logger.warning("Extraction: dropping invalid %s %r", field, value)
    return None
