"""
extractor.py — LLM-based extraction: Hebrew NL query → structured QueryParams.

Uses Claude (extraction_model from config) with temperature=0.
Performs one application-level retry if the first response is not valid JSON.
If the last reply is not JSON at all, raises ExtractionBlocked (the reply did not come
from the model as instructed); if it is JSON with unusable values, returns None.
"""

import json
import logging
from datetime import date

from anthropic import Anthropic

from app.config import AppConfig
from app.prompts.extraction import (
    format_extraction_prompt, format_extraction_user_message, format_retry_prompt,
)
from app.storage.models import QueryParams

logger = logging.getLogger(__name__)


class ExtractionBlocked(Exception):
    """The extraction reply was not JSON — likely replaced by a network filter."""

    def __init__(self, raw: str):
        super().__init__("extraction reply was not JSON")
        self.raw = raw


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
    A QueryParams dataclass on success, or None if both attempts return unusable JSON.
    Raises ExtractionBlocked when the last reply is not JSON.
    """
    today = date.today().isoformat()
    client = Anthropic(api_key=config.anthropic_api_key)

    logger.info("Extracting query params for question (len=%d)", len(question))

    not_json = False
    for attempt in range(2):
        system = format_retry_prompt(today) if attempt == 1 else format_extraction_prompt(today)

        response = client.messages.create(
            model=config.anthropic.extraction_model,
            max_tokens=256,
            temperature=config.anthropic.temperature_extraction,
            system=system,
            messages=[{"role": "user", "content": format_extraction_user_message(question)}],
        )

        raw = response.content[0].text.strip()
        logger.info(f"Getting response:{raw}")

        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1]
            raw = raw.rsplit("```", 1)[0].strip()

        try:
            data = json.loads(raw)
            raw_count = data.get("session_count")
            session_order = "first" if data.get("session_order") == "first" else "recent"
            session_limit = int(raw_count) if raw_count else None
            if session_limit is not None and session_limit < 1:
                session_limit = None
            if session_order == "first" and session_limit is None:
                session_limit = 1      # "first" always counts from the start (F4)
            params = QueryParams(
                patient_id=patient_id,
                date_from=data.get("date_from") or None,
                date_to=data.get("date_to") or None,
                template_type=data.get("template_type") or None,
                topic=data.get("topic") or None,
                intent=data.get("intent", "find_specific"),
                session_limit=session_limit,
                session_order=session_order,
            )
            logger.info(
                "Extracted params: intent=%s template=%s topic=%s date_from=%s date_to=%s "
                "session_limit=%s session_order=%s",
                params.intent,
                params.template_type,
                params.topic,
                params.date_from,
                params.date_to,
                params.session_limit,
                params.session_order,
            )
            return params
        except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError) as e:
            # Not a JSON object at all (AttributeError: JSON but not a dict) → treat as blocked.
            not_json = isinstance(e, (json.JSONDecodeError, AttributeError))
            logger.warning(
                "Extraction attempt %d produced invalid JSON. Raw output: %r",
                attempt + 1,
                raw[:200],
            )

    if not_json:
        logger.error("Both extraction attempts failed — last reply was not JSON")
        raise ExtractionBlocked(raw)
    logger.error("Both extraction attempts failed — returning None")
    return None
