"""ask_claude: what is sent to the API and what comes back (no network calls)."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from anthropic import AsyncAnthropic

from app.config import get_config
from app.generation import llm, summary_generator
from app.generation.summary_generator import GenerateSummaryWorkflow, SourcesEvent, TokenizedDocEvent

_CONTENT = [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": " תשובה\n"}]


def _config(model="claude-sonnet-5-6"):
    return SimpleNamespace(
        anthropic=SimpleNamespace(
            generation_model=model, temperature_generation=0.2,
            max_tokens_generation=10000, effort_generation="low"),
        anthropic_api_key="test-key",
    )


@pytest.fixture
def api(monkeypatch):
    """The real SDK client on a fake transport; collects the request bodies."""
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": "m", "content": _CONTENT,
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}})

    monkeypatch.setattr(llm, "AsyncAnthropic", lambda **kwargs: AsyncAnthropic(
        **kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond))))
    return sent


def test_sonnet_gets_effort_and_no_temperature(api):
    asyncio.run(llm.ask_claude(_config(), "שאלה", system="הוראות"))
    assert api == [{
        "model": "claude-sonnet-5-6", "max_tokens": 10000, "system": "הוראות",
        "messages": [{"role": "user", "content": "שאלה"}], "output_config": {"effort": "low"}}]


def test_haiku_gets_temperature_and_no_effort(api):
    asyncio.run(llm.ask_claude(_config("claude-haiku-4-5-20251001"), "שאלה"))
    assert api[0]["temperature"] == 0.2 and "output_config" not in api[0]


def test_empty_system_message_is_not_sent(api):
    asyncio.run(llm.ask_claude(_config(), "שאלה"))
    assert "system" not in api[0]


def test_reply_holds_the_text_without_the_thinking(api):
    assert asyncio.run(llm.ask_claude(_config(), "שאלה")) == ("תשובה", "end_turn")


def test_summary_is_written_through_the_same_call(api, monkeypatch):
    monkeypatch.setattr(summary_generator, "parse_generated_sections", lambda raw: ({"רקע": raw}, {}))
    wf = GenerateSummaryWorkflow(_config(), db_path="", reid_map_path="")
    result = asyncio.run(wf.generate_summary_step(None, SourcesEvent(
        base_sections={}, base_domains={}, base_source_path="", patient_id="p",
        date_from="2026-01-01", date_to="2026-02-01", sessions_text="מפגש", goals_text="")))
    assert isinstance(result, TokenizedDocEvent) and result.sections == {"רקע": "תשובה"}
    assert api[0]["model"] == "claude-sonnet-5-6" and "מפגש" in api[0]["messages"][0]["content"]


@pytest.mark.parametrize("line, expected", [("", "low"), ("  effort_generation: medium\n", "medium")])
def test_effort_is_optional_in_config(tmp_path, line, expected):
    text = open("config.yaml", encoding="utf-8").read()
    text = "".join(l for l in text.splitlines(keepends=True) if "effort_generation" not in l)
    path = tmp_path / "config.yaml"
    path.write_text(text.replace("anthropic:\n", "anthropic:\n" + line), encoding="utf-8")
    assert get_config(str(path)).anthropic.effort_generation == expected
