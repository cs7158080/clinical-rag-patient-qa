"""
retrieval.py — Retrieval layer: SQLite + Pinecone fetch functions.

Accepts a RouteDecision and returns either a RetrievalResult (on success)
or a str (a user-facing Hebrew message when no data is found or an edge
case is hit before the LLM is called).

The caller (generation/qa.py RetrieveStep) must handle both return types:
- RetrievalResult → proceed to LLM generation
- str             → return directly to the user (no LLM call)
"""

import logging
from datetime import date

from app.config import AppConfig
from app.ingestion.adapter_a import PARENT_ONLY_DOMAINS
from app.ingestion.classify import TYPE_LABELS
from app.prompts.qa import (
    MISSING_DOCUMENT_FOR_COMPARE,
    NO_GOAL_SESSIONS_MESSAGE,
    NO_GOALS_MESSAGE,
    NO_RESULTS_MESSAGE,
    NO_SESSIONS_AFTER,
    NO_SESSIONS_BEFORE,
    SAME_DATE_DOCUMENTS_MESSAGE,
)
from app.query.age import age_answer
from app.query.router import RouteDecision
from app.storage import db, pinecone_client
from app.storage.models import QueryParams, RetrievalResult

logger = logging.getLogger(__name__)


_HEBREW_MONTHS = (
    "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
    "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר",
)


def hebrew_date(iso_date: str) -> str:
    """'2026-10-07' → '7 באוקטובר 2026'; the LLM swapped day and month of ISO dates."""
    try:
        parsed = date.fromisoformat(iso_date)
    except (TypeError, ValueError):
        return iso_date
    return f"{parsed.day} ב{_HEBREW_MONTHS[parsed.month - 1]} {parsed.year}"


def _dated_chunk(label: str, session_date: str, text: str) -> str:
    """Prefix chunk text with a Hebrew date header so dates reach the LLM."""
    return f"[{label} מתאריך {hebrew_date(session_date)}]\n{text}"


def _family_a_label(template_type: str | None, label: str) -> str:
    """Prefix a Family A section/domain label with its document type (F3-5): 'אבחון — <label>'."""
    type_label = TYPE_LABELS.get(template_type or "")
    return f"{type_label} — {label}" if type_label else label


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def retrieve(
    decision: RouteDecision,
    config: AppConfig,
    db_path: str,
    pinecone_index,
) -> RetrievalResult | str:
    """Dispatch retrieval based on *decision.strategy*.

    Parameters
    ----------
    decision:       RouteDecision produced by router.route().
    config:         AppConfig (needed for Cohere API key and model name).
    db_path:        Absolute path to the SQLite database file.
    pinecone_index: An initialised Pinecone Index object, or None if unavailable.

    Returns
    -------
    RetrievalResult on success, or a Hebrew user-facing str when no results
    are found or an edge case short-circuits before the LLM.
    """
    params = decision.params
    strategy = decision.strategy

    # Error decision — return the pre-set message immediately
    if strategy == 'error':
        return decision.error_message  # type: ignore[return-value]

    # -- family_a_sqlite -----------------------------------------------------
    if strategy == 'family_a_sqlite':
        return _fetch_family_a(db_path, params)

    # -- treatment_sessions_sqlite -------------------------------------------
    if strategy == 'treatment_sessions_sqlite':
        return _fetch_treatment_sessions(db_path, params)

    # -- domain_sqlite -------------------------------------------------------
    if strategy == 'domain_sqlite':
        return _fetch_domain(db_path, params, config, pinecone_index)

    # -- compare_sqlite ------------------------------------------------------
    if strategy == 'compare_sqlite':
        return _fetch_compare(db_path, params)

    # -- pinecone ------------------------------------------------------------
    if strategy == 'pinecone':
        return _pinecone_retrieve(params, config, db_path, pinecone_index)

    # -- age_sqlite (F1) — answered in code, returned as a str (no LLM) -----
    if strategy == 'age_sqlite':
        return _answer_age(db_path, params)

    # -- goals_sqlite (F2) ---------------------------------------------------
    if strategy == 'goals_sqlite':
        return _fetch_goals_progress(db_path, params)

    # -- compare_documents_sqlite (F3) ---------------------------------------
    if strategy == 'compare_documents_sqlite':
        return _fetch_compare_documents(db_path, params)

    # Unknown strategy — defensive fallback
    logger.error("Unknown retrieval strategy: %s", strategy)
    return NO_RESULTS_MESSAGE


# ---------------------------------------------------------------------------
# Strategy implementations
# ---------------------------------------------------------------------------

def _domain_chunks(
    db_path: str, patient_id: str, session_date: str, template_type: str | None = None
) -> list[str]:
    """Domain findings for a document's date, as dated chunks.

    The ממצאי_האבחון section row holds only the intro line — the real findings
    live in domain_findings and must be merged into any full-document fetch.
    *template_type* adds the document type to each label (F3-5).
    """
    findings = db.fetch_domain_findings_for_date(db_path, patient_id, session_date)
    return [
        _dated_chunk(
            _family_a_label(template_type, f.domain_name), f.session_date, f.domain_text_deidentified
        )
        for f in findings
        if f.domain_text_deidentified
    ]


def _family_a_doc_chunks(db_path: str, patient_id: str, template_type: str, doc: dict) -> list[str]:
    """All sections + domain findings of one Family A document, labelled with its type."""
    texts = [
        _dated_chunk(_family_a_label(template_type, section), doc['session_date'], text)
        for section, text in doc['sections'].items()
        if text
    ]
    return texts + _domain_chunks(db_path, patient_id, doc['session_date'], template_type)


def _whole_document(db_path: str, patient_id: str, template_type: str | None, doc: dict) -> list[str]:
    """One document as a single chunk; split into chunks, the LLM answered from the first section only."""
    findings = db.fetch_domain_findings_for_date(db_path, patient_id, doc['session_date'])
    sections = list(doc['sections'].items()) + [
        (f.domain_name, f.domain_text_deidentified) for f in findings
    ]
    parts = [f"[{name}]\n{text}" for name, text in sections if text]
    if not parts:
        return []
    type_label = TYPE_LABELS.get(template_type or "", "מסמך")
    header = f"=== {type_label} מתאריך {hebrew_date(doc['session_date'])} ==="
    return ["\n\n".join([header, *parts])]


def _plan_context_chunks(db_path: str, patient_id: str) -> list[str]:
    """Treatment-plan header fields (מטרת על, הערות, …), then every goals record, as dated chunks.

    Prepended to the context of every answer built from treatment-plan data
    (PLAN.md O4.2, T2 5-ו / 5-ז) — only when that answer has results of its own —
    so a question like "were the goals met?" sees the goals tables next to the sessions.
    """
    goals = [
        _dated_chunk('יעדי טיפול', g.session_date, g.goals_text_deidentified)
        for g in db.fetch_treatment_goals_in_range(db_path, patient_id, "0000-01-01", "9999-12-31")
        if g.goals_text_deidentified
    ]
    return _plan_header_chunks(db_path, patient_id) + goals


def _goals_chunks_around(
    db_path: str, patient_id: str, date_ref: str
) -> tuple[list[str], list[str]]:
    """Goals records as dated chunks: (set before *date_ref*, set on it or later)."""
    before, after = [], []
    for g in db.fetch_treatment_goals_in_range(db_path, patient_id, "0000-01-01", "9999-12-31"):
        if g.goals_text_deidentified:
            side = before if g.session_date < date_ref else after
            side.append(_dated_chunk('יעדי טיפול', g.session_date, g.goals_text_deidentified))
    return before, after


def _plan_header_chunks(db_path: str, patient_id: str) -> list[str]:
    """Treatment-plan header fields (מטרת על, הערות, …) as dated chunks."""
    return [
        _dated_chunk(c.section, c.session_date, c.text_deidentified)
        for c in db.fetch_document_sections(db_path, patient_id, "treatment_plan")
        if c.text_deidentified
    ]


def _fetch_family_a(db_path: str, params: QueryParams) -> RetrievalResult | str:
    """Fetch from document_sections, applying date resolution per Step 6."""
    # date resolution: "first" → the earliest document (F4-2); a count, or no date_from
    # → the latest document. Both inside the optional date range (F4-3).
    if (
        params.session_order == 'first'
        or params.session_limit is not None
        or params.date_from is None
    ):
        fetch_doc = (
            db.fetch_earliest_family_a_doc
            if params.session_order == 'first'
            else db.fetch_latest_family_a_doc
        )
        doc = fetch_doc(
            db_path, params.patient_id, params.template_type, params.date_from, params.date_to
        )
        texts = _whole_document(db_path, params.patient_id, params.template_type, doc) if doc else []
    else:
        chunks = db.fetch_document_sections(
            db_path,
            params.patient_id,
            params.template_type,
            params.date_from,
            params.date_to,
        )
        texts = []
        for doc_date in sorted({c.session_date for c in chunks}):
            sections = {c.section: c.text_deidentified for c in chunks if c.session_date == doc_date}
            texts += _whole_document(
                db_path, params.patient_id, params.template_type,
                {'session_date': doc_date, 'sections': sections},
            )

    if not texts:
        return NO_RESULTS_MESSAGE

    logger.info(
        "family_a_sqlite: retrieved %d chunk(s) for patient=%s template=%s",
        len(texts),
        params.patient_id,
        params.template_type,
    )
    return RetrievalResult(chunks=texts, source_table='document_sections', count=len(texts))


def _fetch_treatment_sessions(db_path: str, params: QueryParams) -> RetrievalResult | str:
    """Fetch from treatment_sessions with optional date filter or session limit."""
    if params.session_limit is not None:
        # "first N" / "last N", inside the optional date range (F4-1, F4-3)
        fetch_n = (
            db.fetch_first_n_treatment_sessions
            if params.session_order == 'first'
            else db.fetch_latest_n_treatment_sessions
        )
        sessions = fetch_n(
            db_path, params.patient_id, params.session_limit, params.date_from, params.date_to
        )
    else:
        sessions = db.fetch_treatment_sessions(
            db_path, params.patient_id, params.date_from, params.date_to
        )
    texts = [
        _dated_chunk('טיפול', s.session_date, s.session_text_deidentified)
        for s in sessions
        if s.session_text_deidentified
    ]
    if not texts:
        return NO_RESULTS_MESSAGE
    texts = _plan_context_chunks(db_path, params.patient_id) + texts

    logger.info(
        "treatment_sessions_sqlite: retrieved %d chunk(s) for patient=%s",
        len(texts),
        params.patient_id,
    )
    return RetrievalResult(chunks=texts, source_table='treatment_sessions', count=len(texts))


def _fetch_domain(
    db_path: str,
    params: QueryParams,
    config: AppConfig,
    pinecone_index,
) -> RetrievalResult | str:
    """Fetch from domain_findings; handle parent domains; fall back to Pinecone if no rows found."""
    if params.topic in PARENT_ONLY_DOMAINS:
        # Parent category (e.g. הבעת שפה) — return all child domains' findings
        findings = db.fetch_domain_by_parent(db_path, params.patient_id, params.topic)
    else:
        findings = db.fetch_domain_finding(db_path, params.patient_id, params.topic)

    if findings:
        # F3-5: domain_findings has no type column — the type comes from the Family A
        # document of the same date (a same-date diagnosis + summary stays unlabelled).
        types_by_date = db.fetch_family_a_types_by_date(db_path, params.patient_id)
        texts = [
            _dated_chunk(
                _family_a_label(types_by_date.get(f.session_date), f.domain_name),
                f.session_date,
                f.domain_text_deidentified,
            )
            for f in findings
            if f.domain_text_deidentified
        ]
        if texts:
            logger.info(
                "domain_sqlite: retrieved %d finding(s) for patient=%s domain=%s (exact + parent)",
                len(texts),
                params.patient_id,
                params.topic,
            )
            return RetrievalResult(chunks=texts, source_table='domain_findings', count=len(texts))

    # No domain rows (exact or parent) — fall back to Pinecone semantic search
    logger.info(
        "domain_sqlite: no findings for domain=%s — falling back to Pinecone", params.topic
    )
    return _pinecone_retrieve(params, config, db_path, pinecone_index)


def _fetch_compare(db_path: str, params: QueryParams) -> RetrievalResult | str:
    """Fetch sessions before/after date_from for compare_progress intent.

    Edge cases (from Step 6):
    - date_from is None → cannot determine reference date → return NO_RESULTS_MESSAGE
    - No sessions before → NO_SESSIONS_BEFORE
    - No sessions after  → NO_SESSIONS_AFTER
    - No sessions on either side → NO_RESULTS_MESSAGE
    LLM is invoked only when both sides are non-empty.
    """
    if params.date_from is None:
        logger.warning("compare_sqlite: date_from is None — cannot compare without reference date")
        return NO_RESULTS_MESSAGE

    before = db.fetch_treatment_sessions_before(db_path, params.patient_id, params.date_from)
    after = db.fetch_treatment_sessions_after(db_path, params.patient_id, params.date_from)

    if not before and not after:
        return NO_RESULTS_MESSAGE
    if not before:
        return NO_SESSIONS_BEFORE
    if not after:
        return NO_SESSIONS_AFTER

    # Plan header fields first in "before" — set at treatment start (T2 5-ו/5-ז);
    # goals go to the side of the date they were set on.
    goals_before, goals_after = _goals_chunks_around(db_path, params.patient_id, params.date_from)
    before_texts = _plan_header_chunks(db_path, params.patient_id) + goals_before + [
        _dated_chunk('טיפול', s.session_date, s.session_text_deidentified)
        for s in before
        if s.session_text_deidentified
    ]
    after_texts = goals_after + [
        _dated_chunk('טיפול', s.session_date, s.session_text_deidentified)
        for s in after
        if s.session_text_deidentified
    ]

    logger.info(
        "compare_sqlite: %d before / %d after sessions for patient=%s date_ref=%s",
        len(before_texts),
        len(after_texts),
        params.patient_id,
        params.date_from,
    )

    # chunks is a dict to allow the GenerateStep to build the comparison prompt
    return RetrievalResult(
        chunks={'before': before_texts, 'after': after_texts},
        source_table='treatment_sessions',
        count=len(before_texts) + len(after_texts),
    )


def _answer_age(db_path: str, params: QueryParams, today: date | None = None) -> str:
    """F1: the age answer, computed in code from patient_metadata.date_of_birth.

    Returned as a str, so the workflow shows it as-is — no LLM call, the DOB never leaves
    the machine.
    """
    metadata = db.get_patient_metadata(db_path, params.patient_id)
    logger.info("age_sqlite: patient=%s has_dob=%s", params.patient_id,
                bool(metadata.get('date_of_birth')))
    return age_answer(metadata.get('date_of_birth'), today or date.today())


def _goal_periods(goals: list, sessions: list) -> list[tuple]:
    """Split sessions into goals periods (F2-2): (goals_record, next_goals_date | None, sessions).

    Period i runs from goals i's date up to (not including) goals i+1's date. Sessions dated
    before the first goals record belong to the first period.
    """
    periods = []
    for i, goal in enumerate(goals):
        start = goal.session_date if i > 0 else None
        end = goals[i + 1].session_date if i + 1 < len(goals) else None
        own = [
            s for s in sessions
            if (start is None or s.session_date >= start)
            and (end is None or s.session_date < end)
        ]
        periods.append((goal, end, own))
    return periods


def _fetch_goals_progress(db_path: str, params: QueryParams) -> RetrievalResult | str:
    """F2: plan header, then per goals period — the goals record and that period's sessions.

    No goals → NO_GOALS_MESSAGE; no session to assess against → NO_GOAL_SESSIONS_MESSAGE
    (both without an LLM call). A date range keeps only periods with sessions in the range.
    """
    goals = [
        g for g in db.fetch_treatment_goals_in_range(
            db_path, params.patient_id, "0000-01-01", "9999-12-31")
        if g.goals_text_deidentified
    ]
    if not goals:
        return NO_GOALS_MESSAGE

    sessions = [
        s for s in db.fetch_treatment_sessions(
            db_path, params.patient_id, params.date_from, params.date_to)
        if s.session_text_deidentified
    ]
    periods = _goal_periods(goals, sessions)
    if not sessions:
        return NO_GOAL_SESSIONS_MESSAGE
    if params.date_from is not None or params.date_to is not None:
        periods = [p for p in periods if p[2]]

    texts = _plan_header_chunks(db_path, params.patient_id)
    for n, (goal, end, own) in enumerate(periods, 1):
        until = f"עד היעדים הבאים ({hebrew_date(end)})" if end else "ועד היום"
        texts.append(f"=== תקופה {n}: יעדים מתאריך {hebrew_date(goal.session_date)} {until} ===")
        texts.append(_dated_chunk('יעדי טיפול', goal.session_date, goal.goals_text_deidentified))
        texts += [_dated_chunk('טיפול', s.session_date, s.session_text_deidentified) for s in own]

    logger.info(
        "goals_sqlite: %d period(s), %d session(s) for patient=%s",
        len(periods), len(sessions), params.patient_id,
    )
    return RetrievalResult(chunks=texts, source_table='treatment_goals', count=len(texts))


def _fetch_compare_documents(db_path: str, params: QueryParams) -> RetrievalResult | str:
    """F3: the latest (or, for "first", earliest) diagnosis and clinic_visit_summary inside
    the optional date range, earlier document first.

    A missing document or a same-date pair → a fixed Hebrew message, no LLM (F3-3).
    """
    fetch_doc = (
        db.fetch_earliest_family_a_doc
        if params.session_order == 'first'
        else db.fetch_latest_family_a_doc
    )
    docs = {
        template_type: fetch_doc(
            db_path, params.patient_id, template_type, params.date_from, params.date_to)
        for template_type in ('diagnosis', 'clinic_visit_summary')
    }
    missing = [TYPE_LABELS[t] for t, doc in docs.items() if doc is None]
    if missing:
        return MISSING_DOCUMENT_FOR_COMPARE.format(document=" ו".join(missing))
    if docs['diagnosis']['session_date'] == docs['clinic_visit_summary']['session_date']:
        return SAME_DATE_DOCUMENTS_MESSAGE.format(
            date=hebrew_date(docs['diagnosis']['session_date']))

    texts = []
    ordered = sorted(docs.items(), key=lambda item: item[1]['session_date'])
    for n, (template_type, doc) in enumerate(ordered, 1):
        texts.append(f"=== מסמך {n}: {TYPE_LABELS[template_type]} מתאריך {hebrew_date(doc['session_date'])} ===")
        texts += _family_a_doc_chunks(db_path, params.patient_id, template_type, doc)

    logger.info(
        "compare_documents_sqlite: diagnosis=%s summary=%s, %d chunk(s) for patient=%s",
        docs['diagnosis']['session_date'], docs['clinic_visit_summary']['session_date'],
        len(texts), params.patient_id,
    )
    return RetrievalResult(chunks=texts, source_table='compare_documents', count=len(texts))


# ---------------------------------------------------------------------------
# Pinecone retrieval (shared helper)
# ---------------------------------------------------------------------------

def _pinecone_retrieve(
    params: QueryParams,
    config: AppConfig,
    db_path: str,
    pinecone_index,
) -> RetrievalResult | str:
    """Perform semantic search via Pinecone.

    Falls back to SQLite fetch-all when Pinecone is unavailable or raises an
    exception. Returns NO_RESULTS_MESSAGE if the query succeeds but returns
    zero matches (no SQLite fallback in the zero-results case per Step 6).

    Parameters
    ----------
    params:         QueryParams (patient_id, topic, date filters).
    config:         AppConfig for Cohere credentials and model name.
    db_path:        Path to SQLite DB (needed for the exception fallback).
    pinecone_index: Initialised Pinecone Index, or None if unavailable.
    """
    if pinecone_index is None:
        logger.warning(
            "Pinecone index is None — falling back to SQLite fetch-all for patient=%s",
            params.patient_id,
        )
        return _sqlite_fallback(db_path, params)

    date_from = params.date_from
    date_to = params.date_to
    if params.session_limit is not None:
        # newest first; keep only dates inside the optional range (F4-3)
        all_dates = [
            d for d in db.get_treatment_session_dates(db_path, params.patient_id)
            if (params.date_from is None or d >= params.date_from)
            and (params.date_to is None or d <= params.date_to)
        ]
        if params.session_order == 'first':
            recent = all_dates[-params.session_limit:] if params.session_limit > 0 else []
        else:
            recent = all_dates[: params.session_limit]
        if recent:
            date_from = min(recent)
            date_to = max(recent)
            logger.info(
                "session_limit=%d (%s) resolved to date_from=%s date_to=%s for patient=%s",
                params.session_limit,
                params.session_order,
                date_from,
                date_to,
                params.patient_id,
            )

    query_text = params.topic or ''
    try:
        query_vec = pinecone_client.get_cohere_query_embedding(
            query_text, config.cohere_api_key, config.cohere.model
        )
        matches = pinecone_client.query_pinecone(
            pinecone_index,
            query_vec,
            params.patient_id,
            top_k=10,
            date_from=date_from,
            date_to=date_to,
        )
    except Exception as exc:
        logger.warning(
            "Pinecone query failed (%s) — falling back to SQLite fetch-all for patient=%s",
            exc,
            params.patient_id,
        )
        return _sqlite_fallback(db_path, params)

    if not matches:
        logger.info(
            "Pinecone returned 0 matches for patient=%s topic=%s",
            params.patient_id,
            query_text,
        )
        return NO_RESULTS_MESSAGE

    # Pinecone only stores (patient_id, session_date, chunk_type) — fetch the actual text from SQLite
    texts = []
    for m in matches:
        meta = m.get('metadata', {})
        pid = meta.get('patient_id', '')
        sdate = meta.get('session_date', '')
        chunk_type = meta.get('chunk_type', '')

        if chunk_type == 'session_summary':
            rows = db.fetch_treatment_sessions(db_path, pid, sdate, sdate)
            if rows:
                texts.append(_dated_chunk('טיפול', sdate, rows[0].session_text_deidentified))
        elif chunk_type == 'goals_row':
            goal = db.fetch_latest_treatment_goals(db_path, pid, sdate)
            if goal:
                texts.append(_dated_chunk('יעדי טיפול', sdate, goal.goals_text_deidentified))

    if not texts:
        return NO_RESULTS_MESSAGE
    texts = _plan_context_chunks(db_path, params.patient_id) + texts

    logger.info(
        "Pinecone returned %d match(es), resolved %d text(s) from SQLite for patient=%s",
        len(matches),
        len(texts),
        params.patient_id,
    )
    return RetrievalResult(chunks=texts, source_table='pinecone', count=len(texts))


def _sqlite_fallback(db_path: str, params: QueryParams) -> RetrievalResult | str:
    """Fetch all treatment sessions from SQLite as a fallback when Pinecone is unavailable."""
    sessions = db.fetch_treatment_sessions(
        db_path, params.patient_id, params.date_from, params.date_to
    )
    texts = [
        _dated_chunk('טיפול', s.session_date, s.session_text_deidentified)
        for s in sessions
        if s.session_text_deidentified
    ]
    if not texts:
        return NO_RESULTS_MESSAGE
    texts = _plan_context_chunks(db_path, params.patient_id) + texts

    logger.info(
        "SQLite fallback: retrieved %d chunk(s) for patient=%s", len(texts), params.patient_id
    )
    return RetrievalResult(
        chunks=texts, source_table='treatment_sessions_fallback', count=len(texts)
    )
