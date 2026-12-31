"""An account without credit gets its own Hebrew message. API calls are stubbed."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import anthropic
import httpx
import pytest
from cohere.core.api_error import ApiError as CohereApiError

from app.api import actions
from app.billing import credit_message, is_out_of_credit
from app.generation.qa import QueryWorkflow, RetrievalResultEvent
from app.storage.models import QueryParams, RetrievalResult
from tests.test_netfree import ingest  # noqa: F401 (fixture)


def _anthropic(status: int, message: str, **error) -> anthropic.APIStatusError:
    body = {"type": "error", "error": {"message": message, **error}}
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(status, request=request, json=body)
    return anthropic.APIStatusError(f"Error code: {status} - {body}", response=response, body=body)


NO_CREDIT = _anthropic(400, "Your credit balance is too low to access the Anthropic API.")


@pytest.mark.parametrize("exc", [
    NO_CREDIT,
    _anthropic(400, "You have reached your specified API usage limits."),
    _anthropic(429, "limit", details={"error_code": "enforced_spend_limit_reached"}),
    _anthropic(402, "billing"),
    CohereApiError(status_code=402, body="payment required"),
])
def test_out_of_credit_detected(exc):
    assert is_out_of_credit(exc)


@pytest.mark.parametrize("exc", [
    _anthropic(429, "This request would exceed your rate limit."),
    _anthropic(400, "messages: field required"),
    CohereApiError(status_code=500, body="server error"),
    RuntimeError("boom"),
])
def test_other_errors_are_not_out_of_credit(exc):
    assert not is_out_of_credit(exc)


def test_question_that_fails_before_the_answer(monkeypatch):
    monkeypatch.setattr(actions, "run_query", AsyncMock(side_effect=NO_CREDIT))
    ctx = SimpleNamespace(config=None, db_path="", pinecone_index=None, reid_map_path="")
    assert asyncio.run(actions.ask(ctx, "p", "שאלה")) == {
        "ok": False, "answer": credit_message("anthropic")}


def test_question_that_fails_while_writing_the_answer():
    config = SimpleNamespace(
        anthropic=SimpleNamespace(generation_model="m", temperature_generation=0.2,
                                  max_tokens_generation=100),
        anthropic_api_key="test-key",
    )
    wf = QueryWorkflow(config, db_path="", pinecone_index=None, reid_map_path="")
    ctx = MagicMock()
    ctx.store.get = AsyncMock(return_value="שאלה")
    ev = RetrievalResultEvent(
        result=RetrievalResult(chunks=["chunk"], source_table="treatment_sessions", count=1),
        params=QueryParams(patient_id="p", intent="summarize"),
    )
    with patch("app.generation.qa.ask_claude", AsyncMock(side_effect=NO_CREDIT)):
        answer = asyncio.run(wf.generate_step(ctx, ev)).answer
    assert answer == credit_message("anthropic")


def test_load_without_cohere_credit_is_tried_on_the_next_load(ingest):  # noqa: F811
    result, upserted = ingest(CohereApiError(status_code=402, body="payment required"))
    assert result.status == "error" and result.message == credit_message("cohere")
    assert not result.can_retry and upserted == []
    assert ingest(None)[0].status == "ok"
