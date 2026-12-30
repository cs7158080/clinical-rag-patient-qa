"""
test_blocked_reply.py — replies replaced by a network filter are shown as such (stubbed LLM).
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.generation.qa import QueryStartEvent, QueryWorkflow, RetrievalResultEvent
from app.prompts import qa as prompts
from app.query import extractor
from app.storage.models import QueryParams, RetrievalResult

_VALID_JSON = ('{"date_from": null, "date_to": null, "session_count": null, '
               '"session_order": "recent", "template_type": null, "topic": null, '
               '"intent": "summarize"}')
_FILTER_TEXT = "I can only help with programming questions."


def _config():
    return SimpleNamespace(
        anthropic_api_key="k",
        anthropic=SimpleNamespace(
            extraction_model="m", temperature_extraction=0,
            generation_model="m", temperature_generation=0.2, max_tokens_generation=100),
    )


def _stub_extraction(monkeypatch, *replies):
    client = MagicMock()
    client.messages.create.side_effect = [
        SimpleNamespace(content=[SimpleNamespace(text=r)]) for r in replies]
    monkeypatch.setattr(extractor, "Anthropic", lambda api_key: client)
    return client


def _generate(answer):
    wf = QueryWorkflow(_config(), db_path="", pinecone_index=None, reid_map_path="")
    wf._llm = MagicMock()
    wf._llm.achat = AsyncMock(return_value=SimpleNamespace(
        message=SimpleNamespace(content=answer), raw={"stop_reason": "end_turn"}))
    ctx = MagicMock()
    ctx.store.get = AsyncMock(return_value="שאלה")
    ev = RetrievalResultEvent(
        result=RetrievalResult(chunks=["c"], source_table="treatment_sessions", count=1),
        params=QueryParams(patient_id="p", intent="summarize"))
    return wf, asyncio.run(wf.generate_step(ctx, ev)).answer


# ---------------------------------------------------------------------------
# Extraction

def test_extraction_user_message_has_lead_in_json_reminder_and_question(monkeypatch):
    client = _stub_extraction(monkeypatch, _VALID_JSON)
    extractor.extract_query_params("מה עשינו?", "p", _config())
    kwargs = client.messages.create.call_args.kwargs
    assert kwargs["system"]
    assert kwargs["messages"] == [{"role": "user", "content": (
        "שאלה של קלינאית תקשורת על תיק מטופל בקליניקה. החזר JSON בלבד לפי הסכמה. "
        "השאלה: מה עשינו?")}]


def test_extraction_non_json_twice_raises_blocked_with_raw_text(monkeypatch):
    _stub_extraction(monkeypatch, _FILTER_TEXT, _FILTER_TEXT)
    with pytest.raises(extractor.ExtractionBlocked) as exc:
        extractor.extract_query_params("שאלה", "p", _config())
    assert exc.value.raw == _FILTER_TEXT


def test_extraction_json_that_is_not_an_object_counts_as_blocked(monkeypatch):
    _stub_extraction(monkeypatch, '"text"', '"text"')
    with pytest.raises(extractor.ExtractionBlocked):
        extractor.extract_query_params("שאלה", "p", _config())


def test_extraction_recovers_when_retry_returns_json(monkeypatch):
    _stub_extraction(monkeypatch, _FILTER_TEXT, _VALID_JSON)
    assert extractor.extract_query_params("שאלה", "p", _config()).intent == "summarize"


def test_extraction_bad_values_still_return_none(monkeypatch):
    bad = _VALID_JSON.replace('"session_count": null', '"session_count": [1]')
    _stub_extraction(monkeypatch, bad, bad)
    assert extractor.extract_query_params("שאלה", "p", _config()) is None


def test_workflow_shows_blocked_message_when_extraction_is_blocked(monkeypatch):
    _stub_extraction(monkeypatch, _FILTER_TEXT, _FILTER_TEXT)
    wf = QueryWorkflow(_config(), db_path="", pinecone_index=None, reid_map_path="")
    ev = QueryStartEvent(question="שאלה", patient_id="p")
    result = asyncio.run(wf.extract_step(MagicMock(), ev)).result
    assert result == prompts.BLOCKED_REPLY_MESSAGE.format(raw=_FILTER_TEXT)
    assert result != prompts.CANT_UNDERSTAND_MESSAGE


# ---------------------------------------------------------------------------
# Generation

def test_generation_user_message_has_lead_in_and_reminder():
    wf, _ = _generate("[[ANSWER]]\nתשובה")
    system, user = wf._llm.achat.call_args.args[0]
    assert system.content == prompts.QA_SYSTEM_RECORDS and "[[ANSWER]]" in system.content
    assert user.content.startswith(prompts.QA_USER_LEAD_IN)
    assert user.content.endswith(prompts.QA_USER_REMINDER)


def test_generation_strips_marker():
    _, answer = _generate("[[ANSWER]]\n**שפה**\n\n- תשובה")
    assert answer == "**שפה**\n\n- תשובה"


def test_generation_missing_marker_shows_blocked_message_with_raw_text():
    _, answer = _generate(_FILTER_TEXT)
    assert answer == prompts.BLOCKED_REPLY_MESSAGE.format(raw=_FILTER_TEXT)


def test_generation_marker_not_at_start_counts_as_blocked():
    echoed = "You asked: Start the answer with [[ANSWER]]. " + _FILTER_TEXT
    _, answer = _generate(echoed)
    assert answer == prompts.BLOCKED_REPLY_MESSAGE.format(raw=echoed)


def test_extraction_non_numeric_count_returns_none(monkeypatch):
    bad = _VALID_JSON.replace('"session_count": null', '"session_count": "three"')
    _stub_extraction(monkeypatch, bad, bad)
    assert extractor.extract_query_params("שאלה", "p", _config()) is None


def test_generation_marker_only_is_an_error():
    _, answer = _generate("[[ANSWER]]")
    assert answer == prompts.ERROR_MESSAGE
