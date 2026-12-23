"""Validation of LLM structured output: query extraction and summary generation."""

import json

import pytest

from app.prompts.generation import (
    DOMAINS_KEY,
    SECTION_KEYS,
    GenerationParseError,
    parse_generated_sections,
    reconcile_with_base,
)
from app.query import extractor
from app.query.extractor import InvalidExtraction, parse_extraction

_PID = "pid_123"


def _raw(**fields) -> str:
    base = {"date_from": None, "date_to": None, "session_count": None,
            "template_type": "treatment_plan", "topic": None, "intent": "find_specific"}
    base.update(fields)
    return json.dumps(base, ensure_ascii=False)


# ---------------------------------------------------------------------------
# parse_extraction
# ---------------------------------------------------------------------------

def test_valid_output_parses():
    p = parse_extraction(_raw(intent="summarize", date_from="2026-01-01",
                              date_to="2026-02-01", session_count=3, topic=" גמגום "), _PID)
    assert (p.intent, p.date_from, p.date_to, p.session_limit, p.topic) == (
        "summarize", "2026-01-01", "2026-02-01", 3, "גמגום")
    assert p.patient_id == _PID


def test_missing_intent_defaults_to_find_specific():
    data = json.loads(_raw())
    del data["intent"]
    assert parse_extraction(json.dumps(data), _PID).intent == "find_specific"


@pytest.mark.parametrize("intent", ["other", "Summarize", 5])
def test_unknown_intent_raises(intent):
    with pytest.raises(InvalidExtraction):
        parse_extraction(_raw(intent=intent), _PID)


def test_non_object_raises():
    with pytest.raises(InvalidExtraction):
        parse_extraction("[1, 2]", _PID)


def test_invalid_json_raises_value_error():
    with pytest.raises(ValueError):
        parse_extraction("not json", _PID)


@pytest.mark.parametrize("value", ["שלוש", "3.5", 2.5, 0, -1, True, [3]])
def test_invalid_session_count_dropped(value):
    assert parse_extraction(_raw(session_count=value), _PID).session_limit is None


@pytest.mark.parametrize("value,expected", [(3, 3), (3.0, 3), ("3", 3), (" 2 ", 2)])
def test_valid_session_count_accepted(value, expected):
    assert parse_extraction(_raw(session_count=value), _PID).session_limit == expected


@pytest.mark.parametrize("value", ["null", "YYYY-MM-DD or null", "01/02/2026", "2026-13-01", 20260101])
def test_invalid_date_dropped(value):
    assert parse_extraction(_raw(date_from=value), _PID).date_from is None


def test_date_from_after_date_to_raises():
    with pytest.raises(InvalidExtraction):
        parse_extraction(_raw(date_from="2026-03-01", date_to="2026-01-01"), _PID)


@pytest.mark.parametrize("value", ["other", "null", None, 1])
def test_unknown_template_type_dropped(value):
    assert parse_extraction(_raw(template_type=value), _PID).template_type is None


def test_non_string_topic_dropped():
    assert parse_extraction(_raw(topic=["a"]), _PID).topic is None


# ---------------------------------------------------------------------------
# extract_query_params retry loop
# ---------------------------------------------------------------------------

class _FakeClient:
    def __init__(self, outputs):
        self._outputs = list(outputs)
        self.messages = self
        self.calls = 0

    def create(self, **_):
        self.calls += 1
        text = self._outputs.pop(0)
        return type("R", (), {"content": [type("C", (), {"text": text})()]})()


def _run(monkeypatch, outputs):
    client = _FakeClient(outputs)
    monkeypatch.setattr(extractor, "Anthropic", lambda api_key: client)
    cfg = type("Cfg", (), {
        "anthropic_api_key": "x",
        "anthropic": type("A", (), {"extraction_model": "m", "temperature_extraction": 0})(),
    })()
    return extractor.extract_query_params("שאלה", _PID, cfg), client


def test_contract_violation_is_retried(monkeypatch):
    params, client = _run(monkeypatch, [_raw(intent="other"), _raw(intent="summarize")])
    assert params.intent == "summarize" and client.calls == 2


def test_bad_session_count_no_longer_crashes(monkeypatch):
    params, client = _run(monkeypatch, [_raw(session_count="שלוש")])
    assert params is not None and params.session_limit is None and client.calls == 1


def test_two_failures_return_none(monkeypatch):
    params, _ = _run(monkeypatch, [_raw(intent="other"), "garbage"])
    assert params is None


# ---------------------------------------------------------------------------
# parse_generated_sections + reconcile_with_base
# ---------------------------------------------------------------------------

_BASE_SECTIONS = {k: f"base {k}" for k in SECTION_KEYS}
_BASE_DOMAINS = {"גמגום": "base stutter", "אוצר מילים": "base vocab"}


def _gen(sections=None, domains=None) -> str:
    data = dict(_BASE_SECTIONS if sections is None else sections)
    data[DOMAINS_KEY] = dict(_BASE_DOMAINS if domains is None else domains)
    return json.dumps(data, ensure_ascii=False)


@pytest.mark.parametrize("bad", [["a", "b"], {"x": 1}, 7])
def test_non_string_section_raises(bad):
    with pytest.raises(GenerationParseError):
        parse_generated_sections(_gen(sections={**_BASE_SECTIONS, SECTION_KEYS[0]: bad}))


def test_non_string_domain_raises():
    with pytest.raises(GenerationParseError):
        parse_generated_sections(_gen(domains={"גמגום": ["x"]}))


def test_missing_section_restored_from_base():
    partial = {k: "new" for k in SECTION_KEYS[1:]}
    sections, domains = parse_generated_sections(_gen(sections=partial))
    fixed, _, warnings = reconcile_with_base(sections, domains, _BASE_SECTIONS, _BASE_DOMAINS)
    assert fixed[SECTION_KEYS[0]] == _BASE_SECTIONS[SECTION_KEYS[0]]
    assert fixed[SECTION_KEYS[1]] == "new"
    assert len(warnings) == 1


def test_empty_section_is_kept_not_restored():
    sections, domains = parse_generated_sections(_gen(sections={**_BASE_SECTIONS, SECTION_KEYS[0]: ""}))
    fixed, _, warnings = reconcile_with_base(sections, domains, _BASE_SECTIONS, _BASE_DOMAINS)
    assert fixed[SECTION_KEYS[0]] == "" and warnings == []


def test_dropped_domain_restored_and_invented_domain_discarded():
    sections, domains = parse_generated_sections(
        _gen(domains={"גמגום": "updated", "תחום מומצא": "x"}))
    _, fixed, warnings = reconcile_with_base(sections, domains, _BASE_SECTIONS, _BASE_DOMAINS)
    assert fixed == {"גמגום": "updated", "אוצר מילים": "base vocab"}
    assert len(warnings) == 2


def test_clean_output_has_no_warnings():
    sections, domains = parse_generated_sections(_gen())
    fixed_s, fixed_d, warnings = reconcile_with_base(sections, domains, _BASE_SECTIONS, _BASE_DOMAINS)
    assert (fixed_s, fixed_d, warnings) == (_BASE_SECTIONS, _BASE_DOMAINS, [])
