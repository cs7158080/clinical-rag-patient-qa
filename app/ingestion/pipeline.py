"""
pipeline.py — LlamaIndex Workflow for clinical document ingestion.

Workflow steps
--------------
parse_step         : Classify by filename, check file hash, parse document.
deidentify_step    : Validate name variants, de-identify all text fields, run Pass 2 gate.
blocked_step       : Log blocked files and emit StopEvent.
route_step         : Route de-identified data to the correct storage branch.
store_family_a_step: Store Family A chunks (sections + domain findings) in SQLite.
embed_step         : Embed treatment plan chunks via Cohere.
store_treatment_step: Upsert vectors to Pinecone, store chunks in SQLite.
"""

import hashlib
import logging
import os
import traceback
from datetime import date
from typing import Callable, Optional, Union

from llama_index.core.workflow import (  # type: ignore
    Context,
    Event,
    StartEvent,
    StopEvent,
    Workflow,
    step,
)

from app.deidentification.deid import (
    collect_name_variants,
    deidentify_text,
    name_words,
    surname_words,
    sweep_reid_values,
)
from app.deidentification.ner import load_ner_model
from app.deidentification.reid_map import (
    add_entity,
    save as save_reid_map,
    token_to_hash,
)
from app.deidentification.patterns import is_never_replaced, value_regex
from app.deidentification.validation import validate_deidentified
from app.storage.db import (
    clear_blocked_file,
    delete_rows_for_file,
    get_blocked_hash,
    get_file_hash,
    get_patient_metadata,
    get_pinecone_ids_for_file,
    insert_domain_finding,
    insert_family_a_chunk,
    insert_treatment_goals,
    insert_treatment_session,
    mark_file_blocked,
    mark_file_ingested,
    transaction,
    upsert_patient_metadata,
)
from app.storage.models import (
    DomainFinding,
    FamilyAChunk,
    TreatmentGoalsChunk,
    TreatmentSessionChunk,
)
from app.billing import credit_message, is_out_of_credit
from app.netfree import RETRY_LOAD, is_netfree_block, netfree_message
from app.storage.pinecone_client import delete_vectors, get_cohere_embedding, upsert_vectors
from app.ingestion.adapter_a import parse_family_a
from app.ingestion.classify import TYPE_LABELS, classify_filename
from app.ingestion.adapter_b import parse_treatment_plan
from app.ingestion.dates import DateError, format_date, parse_date, resolve_dates
from app.ingestion.result import IngestResult, ParseBlocked

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Event definitions
# ---------------------------------------------------------------------------

class IngestFileEvent(StartEvent):
    file_path: str


class ParsedEvent(Event):
    template_type: str
    parsed_data: dict


class DeidentifiedEvent(Event):
    template_type: str
    parsed_data: dict


class BlockedEvent(Event):
    reason: str        # code for the log (e.g. "ner_rescan")
    message: str       # Hebrew, shown in the UI
    file_path: str


# Hebrew UI messages. Generic on purpose: the found value goes to the log only
# (written by the Pass 2 checks in validation.py).
_UNKNOWN_TYPE_MSG = (
    "לא זוהה כמסמך קליני ולא נטען. אם זה אבחון, סיכום טיפול או תוכנית טיפול — "
    "יש לכלול זאת בשם הקובץ"
)
_CONFLICTING_TYPE_MSG = "שם הקובץ מתאים לכמה סוגי מסמכים ({labels}) — יש להשאיר בשם רק את הסוג הנכון"
_PRIVACY_SUFFIX = " — הקובץ לא נטען כדי להגן על הפרטיות"
_VALIDATION_MESSAGES = {
    "regex": "נמצא בטקסט פרט מזהה (ת.ז. / טלפון / דוא\"ל) שלא הוסר" + _PRIVACY_SUFFIX,
    "reid_map": "נמצא בטקסט שם או פרט מזהה מוכר שלא הוסר" + _PRIVACY_SUFFIX,
    "ner_rescan": "בדיקת הפרטיות מצאה שם שייתכן שלא הוסר" + _PRIVACY_SUFFIX,
}
_DOB_INVALID_MSG = "תאריך הלידה '{raw}' אינו תאריך לידה תקין — לא נשמר, כדאי לבדוק"
_DOB_CONFLICT_MSG = (
    "תאריך הלידה בקובץ ({new}) שונה מזה שבמסמך אחר של המטופל ({stored}) — "
    "נשמר {stored}, כדאי לבדוק"
)
_BLOCKED_BEFORE_MSG = (
    "נחסם בטעינה קודמת על ידי סינון NetFree, ולכן לא נשלח שוב. "
    'אחרי ש-NetFree יפתחו את החסימה, לחצי על "נסי שוב"'
)
_STORE_FAILED_MSG = "שמירת הנתונים נכשלה — הנתונים הקודמים נשמרו. נסי לטעון שוב"


def normalize_date_of_birth(raw: Optional[str]) -> tuple[Optional[str], list[str]]:
    """A full, real, past date of birth → ISO; anything else → None + warning (T2 28a-2)."""
    if not raw:
        return None, []
    try:
        parsed = parse_date(raw)
        resolved = resolve_dates([parsed]) if parsed and parsed.year else None
    except DateError:
        resolved = None
    if resolved is None or resolved.warnings:      # not a date, no year, impossible, future
        return None, [_DOB_INVALID_MSG.format(raw=raw)]
    return resolved.dates[0].isoformat(), []


def _iso_date(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _other_patient_name_words(file_path: str, patient_folder_name: str) -> "set[str]":
    """Name words of the sibling patient folders (folder names only)."""
    root = os.path.dirname(os.path.dirname(file_path))
    try:
        folders = [
            f for f in os.listdir(root)
            if f != patient_folder_name and os.path.isdir(os.path.join(root, f))
        ]
    except OSError:
        return set()
    return name_words(folders)


def _map_text_fields(data: dict, fn) -> None:
    """Apply *fn* to every de-identified text field of *data*, in place."""
    if "sections" in data:
        data["sections"] = {k: fn(v) for k, v in data["sections"].items()}
    if "domains" in data:
        data["domains"] = {k: fn(v) for k, v in data["domains"].items()}
    if "goals_rows" in data:
        data["goals_rows"] = [{**r, "goals_text": fn(r["goals_text"])} for r in data["goals_rows"]]
    if "session_blocks" in data:
        data["session_blocks"] = [
            {**b, "session_text": fn(b["session_text"])} for b in data["session_blocks"]
        ]


def _all_text_values(data: dict) -> "list[str]":
    """Every non-empty de-identified text field of *data*."""
    texts = (
        list(data.get("sections", {}).values())
        + list(data.get("domains", {}).values())
        + [r["goals_text"] for r in data.get("goals_rows", [])]
        + [b["session_text"] for b in data.get("session_blocks", [])]
    )
    return [t for t in texts if t]


def _joined_text_fields(data: dict) -> str:
    """All text fields joined — what Pass 2 validates."""
    return " ".join(_all_text_values(data))


class FamilyAStoreEvent(Event):
    parsed_data: dict


class TreatmentEmbedEvent(Event):
    parsed_data: dict


class EmbeddedEvent(Event):
    parsed_data: dict
    goals_embedded: list
    sessions_embedded: list


# ---------------------------------------------------------------------------
# Workflow
# ---------------------------------------------------------------------------

class IngestionWorkflow(Workflow):
    """LlamaIndex Workflow that ingests a single .docx file end-to-end."""

    def __init__(
        self,
        config,
        reid_map: dict,
        db_path: str,
        pinecone_index,
        dry_run: bool = False,
        retry_blocked: bool = False,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._config = config
        self._reid_map = reid_map
        self._db_path = db_path
        self._pinecone_index = pinecone_index
        # Dry run: stop after de-id + Pass 2 (route_step). No DB, Cohere or Pinecone access.
        self._dry_run = dry_run
        self._retry_blocked = retry_blocked

    # ------------------------------------------------------------------
    # Step 1: Parse
    # ------------------------------------------------------------------

    @step
    async def parse_step(
        self, ctx: Context, ev: IngestFileEvent
    ) -> Union[ParsedEvent, StopEvent]:
        """Read the file, check its hash, detect template type, and parse."""
        file_path = ev.file_path
        filename = os.path.basename(file_path)
        patient_folder_name = os.path.basename(os.path.dirname(file_path))

        # Document type from the filename only — before reading,
        # so an unrecognised file is never opened.
        matched = classify_filename(filename)
        if not matched:
            logger.info("parse_step: not a recognised document type, ignored: %s", file_path)
            return StopEvent(result=IngestResult("ignored", _UNKNOWN_TYPE_MSG))
        if len(matched) > 1:
            logger.warning("parse_step: filename matches several types %s: %s", matched, file_path)
            labels = ", ".join(TYPE_LABELS[t] for t in matched)
            return StopEvent(result=IngestResult(
                "blocked", _CONFLICTING_TYPE_MSG.format(labels=labels)))
        [template_type] = matched

        # Hash check
        try:
            with open(file_path, "rb") as fh:
                file_bytes = fh.read()
        except OSError as exc:
            logger.error("parse_step: cannot read file %s: %s", file_path, exc)
            return StopEvent(result=IngestResult(
                "error", "לא ניתן לקרוא את הקובץ — ייתכן שהוא פתוח ב-Word. סגרי אותו ונסי שוב"))

        file_hash = hashlib.sha256(file_bytes).hexdigest()

        if not self._dry_run and get_file_hash(self._db_path, file_path) == file_hash:
            logger.info("parse_step: skipping unchanged file: %s", file_path)
            return StopEvent(result=IngestResult("skipped"))

        if not self._dry_run and get_blocked_hash(self._db_path, file_path) == file_hash:
            if not self._retry_blocked:
                logger.info("parse_step: skipping file blocked by NetFree before: %s", file_path)
                return StopEvent(result=IngestResult("error", _BLOCKED_BEFORE_MSG, can_retry=True))
            clear_blocked_file(self._db_path, file_path)

        try:
            if template_type == "treatment_plan":
                parsed_data = parse_treatment_plan(file_path, patient_folder_name)
            else:
                parsed_data = parse_family_a(file_path, patient_folder_name, template_type)

        except (ParseBlocked, DateError) as exc:
            logger.warning("parse_step: blocked %s: %s", file_path, exc)
            return StopEvent(result=IngestResult("blocked", str(exc)))
        except Exception:
            logger.exception("parse_step: parsing failed for %s", file_path)
            return StopEvent(result=IngestResult(
                "error", "שגיאה בקריאת תוכן המסמך — הפרטים נרשמו ביומן"))

        parsed_data["file_hash"] = file_hash

        # Date of birth: a full date → ISO, anything else → warning, not stored
        header = parsed_data["header"]
        header["date_of_birth"], dob_warnings = normalize_date_of_birth(header.get("date_of_birth"))
        parsed_data["warnings"] = parsed_data.get("warnings", []) + dob_warnings

        return ParsedEvent(template_type=template_type, parsed_data=parsed_data)

    # ------------------------------------------------------------------
    # Step 2: De-identify
    # ------------------------------------------------------------------
    @step
    async def deidentify_step(
        self, ctx: Context, ev: ParsedEvent
    ) -> Union[DeidentifiedEvent, BlockedEvent]:
        """Collect name forms, apply Pass 1 de-identification, run Pass 2 gate."""

        patient_folder_name = ev.parsed_data["patient_folder_name"]
        file_path = ev.parsed_data["file_path"]

        header_name = ev.parsed_data.get("header", {}).get("name")
        variants = collect_name_variants(patient_folder_name, header_name)

        # Other patients' name words are replaced only in their own files;
        # never-replace words saved in the map by earlier ingestions are ignored.
        skip_values = (
            _other_patient_name_words(file_path, patient_folder_name)
            | {v for v in self._reid_map.values() if v and is_never_replaced(v)}
        ) - name_words(variants)

        # Ensure the patient entity exists in the re-id map; the patient_id
        # IS the key of the patient's PERSON entry (identity by construction).
        patient_token = add_entity(self._reid_map, "PERSON", patient_folder_name)
        patient_id = token_to_hash(patient_token)

        deid_data = dict(ev.parsed_data)
        ner_found: "set[str]" = set()

        # Apply de-identification to all text fields based on template type.
        # Sections: Family A document sections, or treatment-plan header fields
        deid_data["sections"] = {
            section_key: deidentify_text(
                text, patient_folder_name, variants, self._reid_map, file_path, ner_found
            )
            for section_key, text in deid_data.get("sections", {}).items()
        }

        if ev.template_type in ("diagnosis", "clinic_visit_summary"):
            deid_domains: dict[str, str] = {}
            for domain, text in deid_data.get("domains", {}).items():
                deid_domains[domain] = deidentify_text(
                    text, patient_folder_name, variants, self._reid_map, file_path, ner_found
                )
            deid_data["domains"] = deid_domains

        elif ev.template_type == "treatment_plan":
            deid_goals = []
            for row in deid_data.get("goals_rows", []):
                deid_goals.append({
                    **row,
                    "goals_text": deidentify_text(
                        row["goals_text"],
                        patient_folder_name,
                        variants,
                        self._reid_map,
                        file_path,
                        ner_found,
                    ),
                })
            deid_data["goals_rows"] = deid_goals

            deid_sessions = []
            for block in deid_data.get("session_blocks", []):
                deid_sessions.append({
                    **block,
                    "session_text": deidentify_text(
                        block["session_text"],
                        patient_folder_name,
                        variants,
                        self._reid_map,
                        file_path,
                        ner_found,
                    ),
                })
            deid_data["session_blocks"] = deid_sessions

        skip_values = skip_values - ner_found

        # Final deterministic sweep — the reid map now contains everything
        # discovered in ALL fields of this file (and previous files), so a
        # name NER missed in one block but caught in another is still replaced.
        _map_text_fields(deid_data, lambda t: sweep_reid_values(t, self._reid_map, skip_values))

        validation_result = validate_deidentified(
            _joined_text_fields(deid_data), self._reid_map, skip_values,
            surnames=surname_words(patient_folder_name), own_words=name_words(variants),
        )
        # Re-scan finds are added and replaced, not a block; NER does not run
        # again. A find that occurs in no single field cannot be replaced.
        texts = _all_text_values(deid_data)
        replaceable = [
            e for e in validation_result.found
            if any(value_regex(e["text"]).search(t) for t in texts)
        ]
        if validation_result.found and len(replaceable) == len(validation_result.found):
            for entity in replaceable:
                add_entity(
                    self._reid_map, "PERSON" if entity["label"] == "PER" else "INST",
                    entity["text"],
                )
            logger.info(
                "deidentify_step: Pass 2 re-scan added %d name(s) for %s",
                len(replaceable), file_path,
            )
            rescan_skip = skip_values - {e["text"] for e in replaceable}
            _map_text_fields(
                deid_data, lambda t: sweep_reid_values(t, self._reid_map, rescan_skip)
            )
            validation_result = validate_deidentified(
                _joined_text_fields(deid_data), self._reid_map, rescan_skip, ner_rescan=False,
                surnames=surname_words(patient_folder_name), own_words=name_words(variants),
            )

        if not validation_result.passed:
            logger.error(
                "deidentify_step: Pass 2 validation failed for %s: %s",
                file_path,
                validation_result.failure_type,
            )
            reason = validation_result.failure_type or "validation_failed"
            return BlockedEvent(
                reason=reason,
                message=_VALIDATION_MESSAGES.get(reason, "בדיקת הפרטיות נכשלה" + _PRIVACY_SUFFIX),
                file_path=file_path,
            )

        deid_data["patient_id"] = patient_id
        return DeidentifiedEvent(template_type=ev.template_type, parsed_data=deid_data)

    # ------------------------------------------------------------------
    # Step 3: Handle blocked files
    # ------------------------------------------------------------------

    @step
    async def blocked_step(self, ctx: Context, ev: BlockedEvent) -> StopEvent:
        """Log and terminate processing for a blocked file."""
        logger.error(
            "blocked_step: file blocked from ingestion — path=%s reason=%s",
            ev.file_path,
            ev.reason,
        )
        return StopEvent(result=IngestResult("blocked", ev.message))

    # ------------------------------------------------------------------
    # Step 4: Route
    # ------------------------------------------------------------------

    @step
    async def route_step(
        self, ctx: Context, ev: DeidentifiedEvent
    ) -> Union[FamilyAStoreEvent, TreatmentEmbedEvent, StopEvent]:
        """Route de-identified data to the correct storage branch (dry run: stop here)."""
        if self._dry_run:
            data = ev.parsed_data
            is_family_a = ev.template_type in ("diagnosis", "clinic_visit_summary")
            return StopEvent(result=IngestResult(
                "ok",
                warnings=data.get("warnings", []),
                counts={
                    # non-empty only — what reaches the LLM (T1 6-ב)
                    "sections": sum(1 for t in data.get("sections", {}).values() if t),
                    "domains": sum(1 for t in data.get("domains", {}).values() if t),
                    "goals": len(data.get("goals_rows", [])),
                    "sessions": len(data.get("session_blocks", [])),
                },
                document_date=data["header"]["date"] if is_family_a else "",
            ))
        if ev.template_type in ("diagnosis", "clinic_visit_summary"):
            return FamilyAStoreEvent(parsed_data=ev.parsed_data)
        return TreatmentEmbedEvent(parsed_data=ev.parsed_data)

    # ------------------------------------------------------------------
    # Store helpers (PLAN.md 24a: one SQLite transaction per file)
    # ------------------------------------------------------------------

    def _store_date_of_birth(
        self, patient_id: str, dob: Optional[str], file_path: str, conn=None
    ) -> list[str]:
        """Store the patient's DOB (ISO) unless ANOTHER file already stored a different one.

        The first stored value stays and a differing value from another file is a
        warning; re-ingesting the file the stored value came from replaces it
        . A legacy raw value (stored before T2) is replaced silently.
        """
        if not dob:
            return []
        metadata = get_patient_metadata(self._db_path, patient_id, conn=conn)
        stored = _iso_date(metadata.get("date_of_birth"))
        if stored is not None and metadata.get("date_of_birth_source") != file_path:
            if stored.isoformat() == dob:
                return []
            return [_DOB_CONFLICT_MSG.format(
                new=format_date(date.fromisoformat(dob)), stored=format_date(stored))]
        upsert_patient_metadata(self._db_path, patient_id, "date_of_birth", dob, conn=conn)
        upsert_patient_metadata(
            self._db_path, patient_id, "date_of_birth_source", file_path, conn=conn
        )
        return []

    def _store_patient_metadata(self, data: dict, conn) -> None:
        """Display name, DOB (+ conflict warning into data["warnings"]), HMO, national id."""
        patient_id: str = data["patient_id"]
        header: dict = data.get("header", {})
        data["warnings"] = data.get("warnings", []) + self._store_date_of_birth(
            patient_id, header.get("date_of_birth"), data["file_path"], conn=conn
        )
        for field_name in ("hmo_name", "national_id"):
            if header.get(field_name):
                upsert_patient_metadata(
                    self._db_path, patient_id, field_name, header[field_name], conn=conn
                )
        upsert_patient_metadata(
            self._db_path, patient_id, "display_name", data["patient_folder_name"], conn=conn
        )

    def _finish(self, data: dict, step_name: str) -> StopEvent:
        """After a successful store: save the re-id map, report ok."""
        save_reid_map(
            os.path.join(self._config.data_dir, "reid_map.json"), self._reid_map
        )
        logger.info("%s: ingested %s", step_name, data["file_path"])
        return StopEvent(result=IngestResult("ok", warnings=data.get("warnings", [])))

    # ------------------------------------------------------------------
    # Step 5a: Store Family A (SQLite only — no embeddings)
    # ------------------------------------------------------------------

    @step
    async def store_family_a_step(
        self, ctx: Context, ev: FamilyAStoreEvent
    ) -> StopEvent:
        """Replace the file's Family A sections and domain findings in ONE SQLite transaction."""

        data = ev.parsed_data
        patient_id: str = data["patient_id"]
        template_type: str = data["template_type"]
        session_date: str = data["header"].get("date") or ""
        file_path: str = data["file_path"]
        parent_domains: dict = data.get("parent_domains", {})

        try:
            with transaction(self._db_path) as conn:
                delete_rows_for_file(self._db_path, file_path, conn=conn)
                self._store_patient_metadata(data, conn)

                for section_key, text in data.get("sections", {}).items():
                    insert_family_a_chunk(self._db_path, FamilyAChunk(
                        patient_id=patient_id,
                        template_type=template_type,
                        session_date=session_date,
                        section=section_key,
                        text_deidentified=text,
                        source_file_path=file_path,
                    ), conn=conn)

                for domain_name, domain_text in data.get("domains", {}).items():
                    insert_domain_finding(self._db_path, DomainFinding(
                        patient_id=patient_id,
                        session_date=session_date,
                        domain_name=domain_name,
                        domain_text_deidentified=domain_text,
                        parent_domain=parent_domains.get(domain_name),
                    ), conn=conn)

                mark_file_ingested(self._db_path, file_path, data["file_hash"], conn=conn)
        except Exception:
            logger.exception("store_family_a_step: store failed, previous data kept: %s", file_path)
            return StopEvent(result=IngestResult("error", _STORE_FAILED_MSG))

        return self._finish(data, "store_family_a_step")

    # ------------------------------------------------------------------
    # Step 5b: Embed treatment plan chunks
    # ------------------------------------------------------------------

    @step
    async def embed_step(
        self, ctx: Context, ev: TreatmentEmbedEvent
    ) -> Union[EmbeddedEvent, StopEvent]:
        """Produce Cohere embeddings for all goals rows and session blocks."""
        data = ev.parsed_data
        patient_id: str = data["patient_id"]
        config = self._config

        goals_embedded: list[dict] = []
        sessions_embedded: list[dict] = []
        try:
            for row in data.get("goals_rows", []):
                vector = get_cohere_embedding(
                    row["goals_text"], config.cohere_api_key, config.cohere.model
                )
                pinecone_id = f"{patient_id}_goals_{row['session_date']}"
                goals_embedded.append({
                    "session_date": row["session_date"],
                    "goals_text": row["goals_text"],
                    "vector": vector,
                    "pinecone_id": pinecone_id,
                })

            for block in data.get("session_blocks", []):
                vector = get_cohere_embedding(
                    block["session_text"], config.cohere_api_key, config.cohere.model
                )
                pinecone_id = f"{patient_id}_session_{block['session_date']}"
                sessions_embedded.append({
                    "session_date": block["session_date"],
                    "session_text": block["session_text"],
                    "vector": vector,
                    "pinecone_id": pinecone_id,
                })
        except Exception as exc:
            # K7: NetFree filter block → W2 Hebrew message (the report line names the file).
            # Anything else keeps the generic "unexpected error" path in run_ingestion.
            if is_out_of_credit(exc) and not is_netfree_block(exc):
                logger.error("embed_step: Cohere account out of credit: %s", exc)
                return StopEvent(result=IngestResult("error", credit_message("cohere")))
            if not is_netfree_block(exc):
                raise
            logger.error("embed_step: Cohere blocked by NetFree for %s: %s", data["file_path"], exc)
            mark_file_blocked(self._db_path, data["file_path"], data["file_hash"])
            return StopEvent(result=IngestResult(
                "error", netfree_message("cohere", RETRY_LOAD), can_retry=True))

        return EmbeddedEvent(
            parsed_data=data,
            goals_embedded=goals_embedded,
            sessions_embedded=sessions_embedded,
        )

    # ------------------------------------------------------------------
    # Step 5c: Store treatment plan (Pinecone + SQLite)
    # ------------------------------------------------------------------

    @step
    async def store_treatment_step(
        self, ctx: Context, ev: EmbeddedEvent
    ) -> StopEvent:
        """Safe store order (24a): upsert new vectors → ONE SQLite transaction
        (old rows out, new rows in) → prune old vector ids not overwritten."""
        data = ev.parsed_data
        patient_id: str = data["patient_id"]
        file_path: str = data["file_path"]

        # Build Pinecone vector list
        pinecone_vectors: list[dict] = []
        for item in ev.goals_embedded:
            pinecone_vectors.append({
                "id": item["pinecone_id"],
                "values": item["vector"],
                "metadata": {
                    "patient_id": patient_id,
                    "session_date": item["session_date"],
                    "session_date_num": int(item["session_date"].replace("-", "")),
                    "chunk_type": "goals_row",
                },
            })
        for item in ev.sessions_embedded:
            pinecone_vectors.append({
                "id": item["pinecone_id"],
                "values": item["vector"],
                "metadata": {
                    "patient_id": patient_id,
                    "session_date": item["session_date"],
                    "session_date_num": int(item["session_date"].replace("-", "")),
                    "chunk_type": "session_summary",
                },
            })

        try:
            old_ids = set(get_pinecone_ids_for_file(self._db_path, file_path))

            # 1. New vectors first — a failure here leaves SQLite untouched.
            if pinecone_vectors:
                upsert_vectors(self._pinecone_index, pinecone_vectors)

            # 2. Old rows out, new rows in, file marked ingested — all or nothing.
            with transaction(self._db_path) as conn:
                delete_rows_for_file(self._db_path, file_path, conn=conn)
                self._store_patient_metadata(data, conn)

                for item in ev.goals_embedded:
                    insert_treatment_goals(self._db_path, TreatmentGoalsChunk(
                        patient_id=patient_id,
                        session_date=item["session_date"],
                        goals_text_deidentified=item["goals_text"],
                        pinecone_id=item["pinecone_id"],
                        source_file_path=file_path,
                    ), conn=conn)

                for item in ev.sessions_embedded:
                    insert_treatment_session(self._db_path, TreatmentSessionChunk(
                        patient_id=patient_id,
                        session_date=item["session_date"],
                        session_text_deidentified=item["session_text"],
                        pinecone_id=item["pinecone_id"],
                        source_file_path=file_path,
                    ), conn=conn)

                # Plan header fields (19a, O4.1) — document_sections rows, one date (T2 5-ג)
                for section_key, text in data.get("sections", {}).items():
                    insert_family_a_chunk(self._db_path, FamilyAChunk(
                        patient_id=patient_id,
                        template_type="treatment_plan",
                        session_date=data["sections_date"],
                        section=section_key,
                        text_deidentified=text,
                        source_file_path=file_path,
                    ), conn=conn)

                mark_file_ingested(self._db_path, file_path, data["file_hash"], conn=conn)
        except Exception:
            logger.exception("store_treatment_step: store failed, previous data kept: %s", file_path)
            return StopEvent(result=IngestResult("error", _STORE_FAILED_MSG))

        # 3. Prune old vectors the new ones did not overwrite. A failure only leaves
        #    orphan vectors — they resolve to no SQLite row (T2 6-ד): log only.
        stale_ids = sorted(old_ids - {v["id"] for v in pinecone_vectors})
        if stale_ids:
            try:
                delete_vectors(self._pinecone_index, stale_ids)
            except Exception as exc:
                logger.warning(
                    "store_treatment_step: %d old vector(s) left in Pinecone for %s: %s",
                    len(stale_ids), file_path, exc,
                )

        return self._finish(data, "store_treatment_step")


# ---------------------------------------------------------------------------
# Module-level entry point
# ---------------------------------------------------------------------------

def _failed_step(exc: BaseException) -> str:
    """Name of the workflow step the exception came from (last *_step frame), or 'unknown'."""
    names = [f.name for f in traceback.extract_tb(exc.__traceback__) if f.name.endswith("_step")]
    return names[-1] if names else "unknown"


def _docx_files(patients_roots: list) -> "list[str]":
    """Every .docx in every patient folder, without Word temp/lock files (~)."""
    files = []
    for patients_root in patients_roots:
        for patient_folder in os.listdir(patients_root):
            patient_path = os.path.join(patients_root, patient_folder)
            if os.path.isdir(patient_path):
                files += [
                    os.path.join(patient_path, name) for name in os.listdir(patient_path)
                    if name.endswith(".docx") and not name.startswith("~")
                ]
    return files


async def run_ingestion(
    patients_roots: list,
    config,
    reid_map: dict,
    db_path: str,
    pinecone_index,
    dry_run: bool = False,
    retry_blocked: bool = False,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> list:
    """Walk every patients root directory and ingest every .docx file found.

    For each patient sub-folder, every .docx file is submitted to
    IngestionWorkflow.  Files whose SHA-256 hash is unchanged are skipped
    automatically by parse_step.  A patient folder with the same name in
    more than one root is treated as the same patient.

    Parameters
    ----------
    patients_roots:
        List of root directories, each containing one sub-folder per patient.
    config:
        Application config object (AppConfig or equivalent).
    reid_map:
        Mutable re-identification map dict (loaded from disk before calling).
    db_path:
        Absolute path to the SQLite database file.
    pinecone_index:
        Initialised Pinecone Index object (from init_pinecone).
    dry_run:
        Stop after de-identification + Pass 2; nothing is stored or sent to
        Cohere / Pinecone, and the file hash is not checked (scripts/diagnose_ingestion.py).
    retry_blocked:
        Also load files that NetFree blocked before and that have not changed since.
    on_progress:
        Called before each file with (file number from 1, number of files, file name).

    Returns
    -------
    list of (file_path, IngestResult) tuples — one per .docx file processed.
    """
    # De-id gate: the NER model is mandatory in production (fail-closed).
    try:
        load_ner_model(config.models_dir)
    except Exception as exc:
        if config.run_mode == "production":
            logger.error("run_ingestion: NER model failed to load: %s", exc)
            raise RuntimeError(
                "מודל ה-NER אינו זמין — טעינת קבצים חסומה במצב production. "
                "יש להעתיק את תיקיית models מקובץ ה-ZIP של הגרסה לתיקיית המערכת."
            ) from exc
        logger.warning(
            "run_ingestion: run_mode=test — NER model unavailable (%s). "
            "Proceeding WITHOUT NER de-identification!",
            exc,
        )

    workflow = IngestionWorkflow(
        config=config,
        reid_map=reid_map,
        db_path=db_path,
        pinecone_index=pinecone_index,
        dry_run=dry_run,
        retry_blocked=retry_blocked,
        timeout=300,
    )

    results: list = []

    files = _docx_files(patients_roots)
    for number, file_path in enumerate(files, start=1):
        if on_progress:
            on_progress(number, len(files), os.path.basename(file_path))
        try:
            result = await workflow.run(file_path=file_path)
            logger.info("run_ingestion: %s → %s", file_path, result)
        except Exception as exc:
            step_name = _failed_step(exc)
            logger.exception(
                "run_ingestion: unhandled error in %s for %s", step_name, file_path
            )
            result = IngestResult(
                "error", f"שגיאה לא צפויה (שלב: {step_name}) — הפרטים נרשמו ביומן"
            )
        results.append((file_path, result))

    return results
