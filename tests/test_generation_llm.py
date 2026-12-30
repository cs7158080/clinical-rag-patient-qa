"""The answer model's client: which settings reach the API (no network calls)."""

from types import SimpleNamespace

import pytest

from app.config import get_config
from app.generation.llm import make_generation_llm


def _sent(model: str) -> dict:
    config = SimpleNamespace(
        anthropic=SimpleNamespace(
            generation_model=model, temperature_generation=0.2,
            max_tokens_generation=10000, effort_generation="low"),
        anthropic_api_key="test-key",
    )
    llm = make_generation_llm(config)
    assert llm.metadata.context_window > 0      # raises for a model the library does not know
    return llm._get_all_kwargs()


def test_sonnet_gets_effort_and_no_temperature():
    sent = _sent("claude-sonnet-5-6")
    assert sent["output_config"] == {"effort": "low"}
    assert "temperature" not in sent
    assert sent["max_tokens"] == 10000


def test_haiku_gets_temperature_and_no_effort():
    sent = _sent("claude-haiku-4-5-20251001")
    assert sent["temperature"] == 0.2
    assert "output_config" not in sent


@pytest.mark.parametrize("line, expected", [("", "low"), ("  effort_generation: medium\n", "medium")])
def test_effort_is_optional_in_config(tmp_path, line, expected):
    text = open("config.yaml", encoding="utf-8").read()
    text = "".join(l for l in text.splitlines(keepends=True) if "effort_generation" not in l)
    path = tmp_path / "config.yaml"
    path.write_text(text.replace("anthropic:\n", "anthropic:\n" + line), encoding="utf-8")
    assert get_config(str(path)).anthropic.effort_generation == expected
