"""Records sent to the LLM state their date at both ends and the period they belong to."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.generation.qa import QueryWorkflow, RetrievalResultEvent
from app.generation.records import frame_records
from app.prompts import qa as prompts
from app.storage.models import QueryParams, RetrievalResult

_JUNE = "[טיפול מתאריך 22 ביוני 2026]\nמשפטים פשוטים"
_OCTOBER = "[טיפול מתאריך 8 באוקטובר 2026]\nקושי בשליפה"
_GOALS = "[יעדי טיפול מתאריך 2 באוגוסט 2026]\nתחביר"


def test_session_states_date_at_both_ends_and_its_period():
    assert frame_records([_JUNE], "לפני 1 ביולי 2026") == [
        '<record type="טיפול" date="22 ביוני 2026" period="לפני 1 ביולי 2026">\n'
        "משפטים פשוטים\n</record> (end of the record of 22 ביוני 2026)"
    ]


def test_goals_get_no_period():
    assert "period=" not in frame_records([_GOALS], "לפני 1 ביולי 2026")[0]


def test_goals_period_header_applies_to_the_sessions_after_it():
    header_1, header_2 = "=== תקופה 1: יעדים ===", "=== תקופה 2: יעדים ==="
    framed = frame_records([header_1, _GOALS, _JUNE, header_2, _OCTOBER])
    assert framed[0] == header_1 and framed[3] == header_2
    assert 'period="תקופה 1"' in framed[2] and 'period="תקופה 2"' in framed[4]


def test_quotes_in_a_label_do_not_break_the_tag():
    assert 'type="הערות ש״ע"' in frame_records(['[הערות ש"ע מתאריך 2 באוגוסט 2026]\nא'])[0]


def _messages_sent(chunks, source_table, intent):
    config = SimpleNamespace(
        anthropic=SimpleNamespace(
            generation_model="m", temperature_generation=0.2, max_tokens_generation=100),
        anthropic_api_key="test-key",
    )
    wf = QueryWorkflow(config, db_path="", pinecone_index=None, reid_map_path="")
    wf._llm = MagicMock()
    wf._llm.achat = AsyncMock(return_value=SimpleNamespace(
        message=SimpleNamespace(content="[[ANSWER]]\nתשובה"), raw={"stop_reason": "end_turn"}))
    ctx = MagicMock()
    ctx.store.get = AsyncMock(return_value="שאלה")
    asyncio.run(wf.generate_step(ctx, RetrievalResultEvent(
        result=RetrievalResult(chunks=chunks, source_table=source_table, count=2),
        params=QueryParams("P", intent, date_from="2026-07-01"))))
    system, user = wf._llm.achat.call_args.args[0]
    return system.content, user.content


def test_comparison_marks_each_session_with_its_side():
    system, user = _messages_sent(
        {"before": [_JUNE], "after": [_OCTOBER]}, "treatment_sessions", "compare_progress")
    assert system == prompts.QA_SYSTEM_RECORDS != prompts.QA_SYSTEM_BASE
    assert 'date="22 ביוני 2026" period="לפני 1 ביולי 2026"' in user
    assert 'date="8 באוקטובר 2026" period="אחרי 1 ביולי 2026"' in user


def test_document_comparison_is_unchanged():
    system, user = _messages_sent([_JUNE], "compare_documents", "compare_documents")
    assert system == prompts.QA_SYSTEM_BASE and _JUNE in user


def test_records_prompt_replaces_every_rule():
    system = prompts.QA_SYSTEM_RECORDS
    for old, new in (
        (prompts._DATE_RULE, prompts._RECORD_DATE_RULE),
        (prompts._BULLET_RULE, prompts._RECORD_BULLET_RULE),
        (prompts._LENGTH_RULE, prompts._RECORD_LENGTH_RULE),
    ):
        assert old in prompts.QA_SYSTEM_BASE
        assert old not in system and new in system
