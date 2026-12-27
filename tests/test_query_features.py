"""Track B query features — F1 age, F2 goals progress, F3 compare documents, F4 first sessions.

Synthetic data only; no network calls (the LLM and Anthropic client are stubbed).
"""

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.generation import qa
from app.generation.qa import QueryWorkflow, RetrievalResultEvent
from app.prompts import qa as prompts
from app.prompts.extraction import format_extraction_prompt
from app.query import extractor, retrieval
from app.query.age import age_answer, format_age
from app.query.router import route
from app.storage import db
from app.storage.models import (
    DomainFinding,
    FamilyAChunk,
    QueryParams,
    RetrievalResult,
    TreatmentGoalsChunk,
    TreatmentSessionChunk,
)

_PID = "p1"
_TODAY = date(2026, 12, 1)


def _session(db_path, d, text=None):
    db.insert_treatment_session(db_path, TreatmentSessionChunk(
        patient_id=_PID, session_date=d, session_text_deidentified=text or f"מפגש {d}",
        source_file_path="/plan.docx",
    ))


def _goals(db_path, d, text):
    db.insert_treatment_goals(db_path, TreatmentGoalsChunk(
        patient_id=_PID, session_date=d, goals_text_deidentified=text, source_file_path="/plan.docx",
    ))


def _section(db_path, template_type, d, section, text):
    db.insert_family_a_chunk(db_path, FamilyAChunk(
        patient_id=_PID, template_type=template_type, session_date=d, section=section,
        text_deidentified=text, source_file_path=f"/{template_type}-{d}.docx",
    ))


def _domain(db_path, d, name, text):
    db.insert_domain_finding(db_path, DomainFinding(
        patient_id=_PID, session_date=d, domain_name=name, domain_text_deidentified=text,
    ))


def _workflow_with_stub_llm(answer="[[ANSWER]]\nתשובה"):
    config = SimpleNamespace(
        anthropic=SimpleNamespace(
            generation_model="m", temperature_generation=0.2, max_tokens_generation=100),
        anthropic_api_key="test-key",
    )
    wf = QueryWorkflow(config, db_path="", pinecone_index=None, reid_map_path="")
    wf._llm = MagicMock()
    wf._llm.achat = AsyncMock(return_value=SimpleNamespace(
        message=SimpleNamespace(content=answer), raw={"stop_reason": "end_turn"}))
    return wf


def _prompt_sent(params, chunks, source_table):
    wf = _workflow_with_stub_llm()
    ctx = MagicMock()
    ctx.store.get = AsyncMock(return_value="שאלה")
    ev = RetrievalResultEvent(
        result=RetrievalResult(chunks=chunks, source_table=source_table, count=len(chunks)),
        params=params,
    )
    asyncio.run(wf.generate_step(ctx, ev))
    system, user = wf._llm.achat.call_args.args[0]
    return system.content + "\n" + user.content


def test_generation_sends_non_empty_system_message():
    wf = _workflow_with_stub_llm()
    ctx = MagicMock()
    ctx.store.get = AsyncMock(return_value="שאלה")
    ev = RetrievalResultEvent(
        result=RetrievalResult(chunks=["c"], source_table="treatment_goals", count=1),
        params=QueryParams(_PID, "goals_progress"))
    asyncio.run(wf.generate_step(ctx, ev))
    system, user = wf._llm.achat.call_args.args[0]
    assert system.role == "system" and system.content == prompts.QA_SYSTEM_BASE
    assert user.role == "user" and user.content and not user.content.startswith(prompts.QA_SYSTEM_BASE)


# ---------------------------------------------------------------------------
# Routing (F1, F2, F3)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("intent, strategy", [
    ("get_age", "age_sqlite"),
    ("goals_progress", "goals_sqlite"),
    ("compare_documents", "compare_documents_sqlite"),
])
def test_new_intents_route_to_their_strategy(intent, strategy):
    for template_type in (None, "treatment_plan", "diagnosis"):
        params = QueryParams(_PID, intent, template_type=template_type, topic="תחביר")
        assert route(params).strategy == strategy


def test_extraction_prompt_lists_new_intents_and_session_order():
    prompt = format_extraction_prompt("2026-12-01")
    for word in ("get_age", "goals_progress", "compare_documents", '"session_order"'):
        assert word in prompt
    assert 'session_order="first"' in prompt


# ---------------------------------------------------------------------------
# F1 — age
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dob, expected", [
    (date(2023, 8, 1), "הילד בן 3 שנים ו-4 חודשים (תאריך לידה: 01/08/2023)"),
    (date(2023, 12, 1), "הילד בן 3 שנים (תאריך לידה: 01/12/2023)"),
    (date(2023, 12, 2), "הילד בן שנתיים ו-11 חודשים (תאריך לידה: 02/12/2023)"),
    (date(2025, 11, 1), "הילד בן שנה וחודש (תאריך לידה: 01/11/2025)"),
    (date(2024, 10, 1), "הילד בן שנתיים וחודשיים (תאריך לידה: 01/10/2024)"),
    (date(2026, 7, 15), "הילד בן 4 חודשים (תאריך לידה: 15/07/2026)"),
    (date(2026, 11, 20), "הילד בן פחות מחודש (תאריך לידה: 20/11/2026)"),
])
def test_format_age(dob, expected):
    assert format_age(dob, _TODAY) == expected


@pytest.mark.parametrize("dob", [None, "", "not-a-date", "2027-01-01"])
def test_age_answer_without_usable_dob(dob):
    assert age_answer(dob, _TODAY) == prompts.NO_DATE_OF_BIRTH_MESSAGE


def test_age_strategy_reads_metadata_and_returns_text(db_path):
    db.upsert_patient_metadata(db_path, _PID, "date_of_birth", "2022-06-20")
    answer = retrieval._answer_age(db_path, QueryParams(_PID, "get_age"), today=_TODAY)
    assert answer == "הילד בן 4 שנים ו-5 חודשים (תאריך לידה: 20/06/2022)"


def test_age_question_never_calls_the_llm(db_path, monkeypatch):
    db.upsert_patient_metadata(db_path, _PID, "date_of_birth", "2022-06-20")
    monkeypatch.setattr(qa, "extract_query_params",
                        lambda question, patient_id, config: QueryParams(patient_id, "get_age"))
    wf = _workflow_with_stub_llm()
    wf._db_path = db_path

    async def ask():
        return await wf.run(question="מה גיל הילד?", patient_id=_PID)

    answer = asyncio.run(ask())
    assert answer.startswith("הילד בן 4 שנים")
    wf._llm.achat.assert_not_called()


# ---------------------------------------------------------------------------
# F2 — goals progress
# ---------------------------------------------------------------------------

def test_goals_without_goals_records_returns_fixed_message(db_path):
    _session(db_path, "2026-03-05")
    result = retrieval._fetch_goals_progress(db_path, QueryParams(_PID, "goals_progress"))
    assert result == prompts.NO_GOALS_MESSAGE


def test_goals_without_sessions_returns_fixed_message(db_path):
    _goals(db_path, "2026-03-01", "תחביר: משפט מורכב")
    result = retrieval._fetch_goals_progress(db_path, QueryParams(_PID, "goals_progress"))
    assert result == prompts.NO_GOAL_SESSIONS_MESSAGE


def _seed_two_periods(db_path):
    _section(db_path, "treatment_plan", "2026-01-01", "מטרת_על", "שיפור השיח")
    _goals(db_path, "2026-01-10", "תחביר: משפט מורכב")
    _goals(db_path, "2026-03-01", "לקסיקון: שליפה")
    for d in ("2026-01-05", "2026-02-01", "2026-03-01", "2026-04-01"):
        _session(db_path, d)


def test_goals_split_into_periods(db_path):
    _seed_two_periods(db_path)
    result = retrieval._fetch_goals_progress(db_path, QueryParams(_PID, "goals_progress"))
    assert result.source_table == "treatment_goals"
    assert result.chunks == [
        "[מטרת_על מתאריך 1 בינואר 2026]\nשיפור השיח",
        "=== תקופה 1: יעדים מתאריך 10 בינואר 2026 עד היעדים הבאים (1 במרץ 2026) ===",
        "[יעדי טיפול מתאריך 10 בינואר 2026]\nתחביר: משפט מורכב",
        "[טיפול מתאריך 5 בינואר 2026]\nמפגש 2026-01-05",     # before the first goals → period 1
        "[טיפול מתאריך 1 בפברואר 2026]\nמפגש 2026-02-01",
        "=== תקופה 2: יעדים מתאריך 1 במרץ 2026 ועד היום ===",
        "[יעדי טיפול מתאריך 1 במרץ 2026]\nלקסיקון: שליפה",
        "[טיפול מתאריך 1 במרץ 2026]\nמפגש 2026-03-01",     # same day as new goals → new period
        "[טיפול מתאריך 1 באפריל 2026]\nמפגש 2026-04-01",
    ]


def test_goals_date_range_keeps_only_periods_with_sessions(db_path):
    _seed_two_periods(db_path)
    result = retrieval._fetch_goals_progress(
        db_path, QueryParams(_PID, "goals_progress", date_from="2026-03-15"))
    assert "=== תקופה 1: יעדים מתאריך 1 במרץ 2026 ועד היום ===" in result.chunks
    assert not any("2026-01-10" in c for c in result.chunks)
    assert "[טיפול מתאריך 1 במרץ 2026]\nמפגש 2026-03-01" not in result.chunks


def test_goals_answer_uses_goals_prompt():
    prompt = _prompt_sent(QueryParams(_PID, "goals_progress"), ["=== תקופה 1 ==="],
                          "treatment_goals")
    assert "יעד | עדויות מהמפגשים | מצב" in prompt
    assert "אין תיעוד" in prompt and "=== תקופה 1 ===" in prompt


def test_progress_trend_prompt_relates_to_goals():
    prompt = _prompt_sent(QueryParams(_PID, "compare_progress"), ["chunk"], "treatment_sessions")
    assert "relate the progress to those goals" in prompt
    assert "no treatment goals were found" in prompt


# ---------------------------------------------------------------------------
# F3 — compare diagnosis ↔ clinic_visit_summary (+ F3-5 labels)
# ---------------------------------------------------------------------------

def test_compare_documents_both_missing(db_path):
    result = retrieval._fetch_compare_documents(db_path, QueryParams(_PID, "compare_documents"))
    assert result == "לא נמצא אבחון וסיכום טיפול למטופל — אין מול מה להשוות."


def test_compare_documents_summary_missing(db_path):
    _section(db_path, "diagnosis", "2025-01-01", "סיכום_והמלצות", "המלצה לטיפול")
    result = retrieval._fetch_compare_documents(db_path, QueryParams(_PID, "compare_documents"))
    assert result == "לא נמצא סיכום טיפול למטופל — אין מול מה להשוות."


def test_compare_documents_same_date_not_supported(db_path):
    _section(db_path, "diagnosis", "2025-01-01", "סיכום_והמלצות", "א")
    _section(db_path, "clinic_visit_summary", "2025-01-01", "סיכום_והמלצות", "ב")
    result = retrieval._fetch_compare_documents(db_path, QueryParams(_PID, "compare_documents"))
    assert result == prompts.SAME_DATE_DOCUMENTS_MESSAGE.format(date="1 בינואר 2025")


def test_compare_documents_latest_of_each_earlier_first(db_path):
    _section(db_path, "diagnosis", "2024-01-01", "סיכום_והמלצות", "אבחון ישן")
    _section(db_path, "diagnosis", "2025-01-01", "סיכום_והמלצות", "אבחון חדש")
    _domain(db_path, "2025-01-01", "תחביר", "משפטים קצרים")
    _section(db_path, "clinic_visit_summary", "2025-09-01", "סיכום_והמלצות", "סיכום")
    _domain(db_path, "2025-09-01", "תחביר", "משפטים מורכבים")
    result = retrieval._fetch_compare_documents(db_path, QueryParams(_PID, "compare_documents"))
    assert result.source_table == "compare_documents"
    assert result.chunks == [
        "=== מסמך 1: אבחון מתאריך 1 בינואר 2025 ===",
        "[אבחון — סיכום_והמלצות מתאריך 1 בינואר 2025]\nאבחון חדש",
        "[אבחון — תחביר מתאריך 1 בינואר 2025]\nמשפטים קצרים",
        "=== מסמך 2: סיכום טיפול מתאריך 1 בספטמבר 2025 ===",
        "[סיכום טיפול — סיכום_והמלצות מתאריך 1 בספטמבר 2025]\nסיכום",
        "[סיכום טיפול — תחביר מתאריך 1 בספטמבר 2025]\nמשפטים מורכבים",
    ]


def _two_diagnoses_two_summaries(db_path):
    _section(db_path, "diagnosis", "2023-01-01", "סיכום_והמלצות", "אבחון ישן")
    _section(db_path, "clinic_visit_summary", "2023-06-01", "סיכום_והמלצות", "סיכום ישן")
    _section(db_path, "diagnosis", "2025-01-01", "סיכום_והמלצות", "אבחון חדש")
    _section(db_path, "clinic_visit_summary", "2025-06-01", "סיכום_והמלצות", "סיכום חדש")


def test_compare_documents_respects_date_range(db_path):
    _two_diagnoses_two_summaries(db_path)
    result = retrieval._fetch_compare_documents(db_path, QueryParams(
        _PID, "compare_documents", date_from="2023-01-01", date_to="2023-12-31"))
    assert result.chunks[0] == "=== מסמך 1: אבחון מתאריך 1 בינואר 2023 ==="
    assert result.chunks[2] == "=== מסמך 2: סיכום טיפול מתאריך 1 ביוני 2023 ==="


def test_compare_documents_first_uses_earliest_of_each(db_path):
    _two_diagnoses_two_summaries(db_path)
    result = retrieval._fetch_compare_documents(db_path, QueryParams(
        _PID, "compare_documents", session_limit=1, session_order="first"))
    assert "אבחון ישן" in result.chunks[1] and "סיכום ישן" in result.chunks[3]


def test_compare_documents_answer_uses_compare_prompt():
    prompt = _prompt_sent(QueryParams(_PID, "compare_documents"), ["=== מסמך 1 ==="],
                          "compare_documents")
    assert "תחום | אבחון (<date>) | סיכום טיפול (<date>) | שינוי" in prompt


def test_family_a_labels_carry_document_type(db_path):                       # F3-5
    _section(db_path, "diagnosis", "2025-01-01", "סיכום_והמלצות", "המלצה")
    _domain(db_path, "2025-01-01", "לקסיקון", "שליפה איטית")
    latest = retrieval._fetch_family_a(db_path, QueryParams(_PID, "summarize", template_type="diagnosis"))
    ranged = retrieval._fetch_family_a(db_path, QueryParams(
        _PID, "summarize", template_type="diagnosis", date_from="2025-01-01", date_to="2025-01-01"))
    expected = [
        "[אבחון — סיכום_והמלצות מתאריך 1 בינואר 2025]\nהמלצה",
        "[אבחון — לקסיקון מתאריך 1 בינואר 2025]\nשליפה איטית",
    ]
    assert latest.chunks == expected and ranged.chunks == expected


# ---------------------------------------------------------------------------
# F4 — first / oldest + count inside a date range
# ---------------------------------------------------------------------------

def _seed_sessions(db_path):
    for d in ("2025-01-05", "2025-02-05", "2025-03-05", "2026-01-05", "2026-02-05"):
        _session(db_path, d)


def _dates(result):
    return [c.split(" מתאריך ")[1].split("]")[0] for c in result.chunks]


def test_first_session(db_path):
    _seed_sessions(db_path)
    result = retrieval._fetch_treatment_sessions(
        db_path, QueryParams(_PID, "find_specific", session_limit=1, session_order="first"))
    assert _dates(result) == ["5 בינואר 2025"]


def test_first_two_sessions_inside_range(db_path):
    _seed_sessions(db_path)
    result = retrieval._fetch_treatment_sessions(db_path, QueryParams(
        _PID, "find_specific", date_from="2026-01-01", session_limit=2, session_order="first"))
    assert _dates(result) == ["5 בינואר 2026", "5 בפברואר 2026"]


def test_recent_count_respects_range(db_path):                             # F4-3
    _seed_sessions(db_path)
    result = retrieval._fetch_treatment_sessions(db_path, QueryParams(
        _PID, "summarize", date_from="2025-01-01", date_to="2025-12-31", session_limit=2))
    assert _dates(result) == ["5 בפברואר 2025", "5 במרץ 2025"]


def test_recent_is_still_the_default(db_path):
    _seed_sessions(db_path)
    result = retrieval._fetch_treatment_sessions(
        db_path, QueryParams(_PID, "summarize", session_limit=1))
    assert _dates(result) == ["5 בפברואר 2026"]


def test_first_diagnosis_is_the_earliest_document(db_path):               # F4-2
    _section(db_path, "diagnosis", "2023-05-01", "סיכום_והמלצות", "אבחון ראשון")
    _section(db_path, "diagnosis", "2025-05-01", "סיכום_והמלצות", "אבחון חוזר")
    first = retrieval._fetch_family_a(db_path, QueryParams(
        _PID, "find_specific", template_type="diagnosis", session_limit=1, session_order="first"))
    latest = retrieval._fetch_family_a(db_path, QueryParams(
        _PID, "find_specific", template_type="diagnosis", session_limit=1))
    assert first.chunks == ["[אבחון — סיכום_והמלצות מתאריך 1 במאי 2023]\nאבחון ראשון"]
    assert latest.chunks == ["[אבחון — סיכום_והמלצות מתאריך 1 במאי 2025]\nאבחון חוזר"]


def test_pinecone_window_uses_first_dates(db_path, monkeypatch):
    _seed_sessions(db_path)
    seen = {}

    def fake_query(index, vec, pid, top_k, date_from, date_to):
        seen.update(date_from=date_from, date_to=date_to)
        return []

    monkeypatch.setattr(retrieval.pinecone_client, "get_cohere_query_embedding",
                        lambda text, key, model: [0.0])
    monkeypatch.setattr(retrieval.pinecone_client, "query_pinecone", fake_query)
    config = SimpleNamespace(cohere_api_key="", cohere=SimpleNamespace(model=""))
    retrieval._pinecone_retrieve(QueryParams(
        _PID, "find_specific", topic="שיח", session_limit=2, session_order="first"),
        config, db_path, object())
    assert seen == {"date_from": "2025-01-05", "date_to": "2025-02-05"}


@pytest.mark.parametrize("raw, expected", [
    ('"first"', "first"), ('"recent"', "recent"), ("null", "recent"), ('"oldest"', "recent"),
])
def test_extractor_reads_session_order(monkeypatch, raw, expected):
    payload = ('{"date_from": null, "date_to": null, "session_count": 1, '
               f'"session_order": {raw}, "template_type": "treatment_plan", '
               '"topic": null, "intent": "find_specific"}')
    client = MagicMock()
    client.messages.create.return_value = SimpleNamespace(content=[SimpleNamespace(text=payload)])
    monkeypatch.setattr(extractor, "Anthropic", lambda api_key: client)
    config = SimpleNamespace(anthropic_api_key="k", anthropic=SimpleNamespace(
        extraction_model="m", temperature_extraction=0))
    params = extractor.extract_query_params("מה עשינו בפגישה הראשונה?", _PID, config)
    assert params.session_order == expected and params.session_limit == 1


# ---------------------------------------------------------------------------
# Review fixes
# ---------------------------------------------------------------------------

def test_check_domain_chunks_carry_document_type(db_path):                # F3-5
    _section(db_path, "diagnosis", "2024-01-01", "סיכום_והמלצות", "א")
    _section(db_path, "clinic_visit_summary", "2025-01-01", "סיכום_והמלצות", "ב")
    _domain(db_path, "2024-01-01", "תחביר", "משפטים קצרים")
    _domain(db_path, "2025-01-01", "תחביר", "משפטים מורכבים")
    result = retrieval._fetch_domain(
        db_path, QueryParams(_PID, "check_domain", topic="תחביר"), None, None)
    assert result.chunks == [
        "[אבחון — תחביר מתאריך 1 בינואר 2024]\nמשפטים קצרים",
        "[סיכום טיפול — תחביר מתאריך 1 בינואר 2025]\nמשפטים מורכבים",
    ]


def test_age_counts_month_on_last_day_of_shorter_month():
    assert format_age(date(2026, 1, 31), date(2026, 2, 28)).startswith("הילד בן חודש ")


def _extract(monkeypatch, count, order):
    payload = ('{"date_from": null, "date_to": null, '
               f'"session_count": {count}, "session_order": "{order}", '
               '"template_type": "treatment_plan", "topic": null, "intent": "find_specific"}')
    client = MagicMock()
    client.messages.create.return_value = SimpleNamespace(content=[SimpleNamespace(text=payload)])
    monkeypatch.setattr(extractor, "Anthropic", lambda api_key: client)
    config = SimpleNamespace(anthropic_api_key="k", anthropic=SimpleNamespace(
        extraction_model="m", temperature_extraction=0))
    return extractor.extract_query_params("שאלה", _PID, config)


def test_first_without_count_defaults_to_one(monkeypatch):
    assert _extract(monkeypatch, "null", "first").session_limit == 1


@pytest.mark.parametrize("count", ["0", "-1"])
def test_non_positive_count_is_ignored(monkeypatch, count):
    assert _extract(monkeypatch, count, "recent").session_limit is None


def test_extraction_prompt_keeps_goal_listing_out_of_goals_progress():
    assert '"מה היעדים בתוכנית?"' in format_extraction_prompt("2026-12-01")


def test_extraction_prompt_requires_a_date_range_for_any_named_year():
    """"תשווה ... משנת 2025" silently compared 2026 documents: the year was not extracted."""
    from app.prompts.extraction import EXTRACTION_SYSTEM
    assert "always sets date_from and date_to, for\nevery intent" in EXTRACTION_SYSTEM
    assert 'intent="compare_documents", template_type="diagnosis", date_from="2024-01-01"' in EXTRACTION_SYSTEM


def test_hebrew_date():
    """The LLM wrote session 2026-10-07 as 10.07.2026."""
    assert retrieval.hebrew_date("2026-10-07") == "7 באוקטובר 2026"
    assert retrieval.hebrew_date("2026-03-01") == "1 במרץ 2026"
    assert retrieval.hebrew_date("") == "" and retrieval.hebrew_date(None) is None


def test_answer_prompts_tie_quotes_to_their_record_and_cover_the_whole_document():
    from app.prompts import qa
    assert "date from that record's own label" in qa.QA_SYSTEM_BASE
    assert "which document, not which section" in qa.FAMILY_A_PROMPT
