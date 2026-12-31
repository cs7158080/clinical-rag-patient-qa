"""
test_netfree.py — K7: a NetFree filter block (HTTP 418 / blockByNetFree) becomes a Hebrew
W2 message — in ingestion (embed_step) and in Q&A — instead of a generic error.

All API calls are stubbed; the exceptions are the real SDK types, built offline.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import anthropic
import httpx
import pytest
from cohere.core.api_error import ApiError as CohereApiError

from app.generation.qa import QueryWorkflow, RetrievalResultEvent
from app.ingestion import pipeline
from app.netfree import RETRY_LOAD, guess_service, is_netfree_block, netfree_message
from app.storage.models import QueryParams, RetrievalResult
from tests.fixtures.docx_factory import write_docx

_PATIENT = "ישראל ישראלי"
_BLOCK_PAGE = "<html><body>האתר נחסם - blockByNetFree</body></html>"


def _anthropic_418() -> anthropic.APIStatusError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(418, request=request, text=_BLOCK_PAGE)
    return anthropic.APIStatusError("blocked", response=response, body=None)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("exc", [
    CohereApiError(status_code=418, body=_BLOCK_PAGE),
    CohereApiError(status_code=403, body=_BLOCK_PAGE),        # marker in the body is enough
    _anthropic_418(),
    Exception(f"HTTP response body: {_BLOCK_PAGE}"),           # e.g. Pinecone's text-only error
])
def test_netfree_block_detected(exc):
    assert is_netfree_block(exc)


def test_block_found_through_exception_chain():
    try:
        try:
            raise CohereApiError(status_code=418, body="")
        except CohereApiError as inner:
            raise RuntimeError("embedding failed") from inner
    except RuntimeError as outer:
        assert is_netfree_block(outer)
        assert guess_service(outer) == "cohere"


@pytest.mark.parametrize("exc", [
    CohereApiError(status_code=401, body={"message": "invalid api token"}),
    CohereApiError(status_code=500, body="server error"),
    ConnectionError("timed out"),
    ValueError("bad"),
])
def test_other_errors_are_not_netfree(exc):
    assert not is_netfree_block(exc)


def test_guess_service():
    assert guess_service(_anthropic_418()) == "anthropic"
    assert guess_service(CohereApiError(status_code=418, body="")) == "cohere"
    assert guess_service(ValueError("x")) is None


def test_messages_name_the_host_and_the_action():
    msg = netfree_message("cohere", RETRY_LOAD)
    assert "NetFree" in msg and "api.cohere.com" in msg and "טעינה" in msg
    unknown = netfree_message(None)
    for host in ("api.cohere.com", "api.anthropic.com", "pinecone.io"):
        assert host in unknown


# ---------------------------------------------------------------------------
# Ingestion: embed_step
# ---------------------------------------------------------------------------

@pytest.fixture
def ingest(tmp_path, db_path, monkeypatch):
    """Load one synthetic treatment plan; the Cohere stub raises the given error."""
    from app.deidentification import validation

    monkeypatch.setattr(pipeline, "load_ner_model", lambda models_dir: None)
    monkeypatch.setattr(validation, "_ner_rescan", lambda text: (True, []))
    upserted = []
    monkeypatch.setattr(pipeline, "upsert_vectors", lambda idx, v: upserted.extend(v))
    folder = tmp_path / "patients" / _PATIENT
    folder.mkdir(parents=True)
    write_docx(folder / f"תוכנית טיפול {_PATIENT}.docx",
               ['בס"ד', f"שם: {_PATIENT}", "01/03/2026", "מפגש 01/03/2026."])
    config = SimpleNamespace(models_dir="", run_mode="test", data_dir=str(tmp_path),
                             cohere_api_key="", cohere=SimpleNamespace(model=""))

    def run(error: Exception | None, calls: list | None = None, **options):
        def boom(text, key, model):
            if calls is not None:
                calls.append(text)
            if error:
                raise error
            return [0.0]
        monkeypatch.setattr(pipeline, "get_cohere_embedding", boom)
        [(_, result)] = asyncio.run(pipeline.run_ingestion(
            [str(tmp_path / "patients")], config, {}, db_path, None, **options))
        return result, upserted

    return run


def test_embed_netfree_block_gives_hebrew_message(ingest):
    result, upserted = ingest(CohereApiError(status_code=418, body=_BLOCK_PAGE))
    assert result.status == "error"
    assert result.message == netfree_message("cohere", RETRY_LOAD)
    assert upserted == []                                   # nothing stored


_BLOCK = CohereApiError(status_code=418, body=_BLOCK_PAGE)


def test_blocked_file_is_not_sent_again_until_retried(ingest):
    first, _ = ingest(_BLOCK)
    calls = []
    second, _ = ingest(None, calls)
    assert first.can_retry and second.can_retry
    assert second.status == "error" and "נחסם בטעינה קודמת" in second.message
    assert calls == []
    retried, upserted = ingest(None, calls, retry_blocked=True)
    assert retried.status == "ok" and calls and upserted
    assert ingest(None)[0].status == "skipped"


def test_changed_blocked_file_is_loaded(ingest, tmp_path):
    ingest(_BLOCK)
    write_docx(tmp_path / "patients" / _PATIENT / f"תוכנית טיפול {_PATIENT}.docx",
               ['בס"ד', f"שם: {_PATIENT}", "01/03/2026", "מפגש אחר 01/03/2026."])
    assert ingest(None)[0].status == "ok"


def test_retry_that_fails_for_another_reason_is_tried_on_the_next_load(ingest):
    ingest(_BLOCK)
    failed, _ = ingest(CohereApiError(status_code=500, body="server error"), retry_blocked=True)
    assert failed.status == "error" and not failed.can_retry
    assert ingest(None)[0].status == "ok"


def test_embed_other_error_keeps_generic_path(ingest):
    result, _ = ingest(CohereApiError(status_code=500, body="server error"))
    assert result.status == "error"
    assert "NetFree" not in result.message
    assert "embed_step" in result.message


# ---------------------------------------------------------------------------
# Q&A: generate_step
# ---------------------------------------------------------------------------

def test_generate_netfree_block_gives_hebrew_message():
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
    with patch("app.generation.qa.ask_claude", AsyncMock(side_effect=_anthropic_418())):
        answer = asyncio.run(wf.generate_step(ctx, ev)).answer
    assert answer == netfree_message("anthropic")
