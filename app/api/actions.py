"""UI actions behind the HTTP API.

All clinical logic lives in the engine modules called here.
"""
import asyncio
import json
import logging
import os
import threading
from dataclasses import dataclass
from typing import Any

from app.billing import credit_message, is_out_of_credit
from app.config import AppConfig
from app.deidentification.reid_map import (
    add_entity,
    load as load_reid_map,
    save as save_reid_map,
    token_to_hash,
)
from app.generation.qa import run_query
from app.ingestion.pipeline import run_ingestion
from app.ingestion.result import format_report
from app.netfree import guess_service, is_netfree_block, netfree_message
from app.reminder import marker_path, write_last_load
from app.storage import db
from app.ui.patient_files import list_patient_files

logger = logging.getLogger(__name__)

MSG_EMPTY_QUESTION = "אנא הקלידי שאלה"
MSG_NO_PATIENT = "אנא בחרי מטופל/ת תחילה"
MSG_QUERY_ERROR = "אירעה שגיאה. נסי שוב."
MSG_NO_DOCX = "לא נמצאו קבצי docx בתיקיית המטופלים."
MSG_LOAD_RUNNING = "טעינה כבר מתבצעת. המתיני לסיומה."


@dataclass
class ActionContext:
    config: AppConfig
    db_path: str
    pinecone_index: Any
    reid_map_path: str


_load_lock = asyncio.Lock()
_progress: dict | None = None  # the file being loaded now
_map_lock = threading.Lock()  # one reader-writer of the re-id map at a time


def _sync_patients(ctx: ActionContext) -> None:
    reid_map = load_reid_map(ctx.reid_map_path)
    entries_before = len(reid_map)
    for root in ctx.config.patients_roots:
        if not os.path.isdir(root):
            logger.warning("patients root does not exist: %s", root)
            continue
        try:
            folders = [entry for entry in os.scandir(root) if entry.is_dir()]
        except OSError as e:
            logger.error("Cannot read patients root %s: %s", root, e)
            continue
        for entry in folders:
            patient_id = token_to_hash(add_entity(reid_map, "PERSON", entry.name))
            db.upsert_patient_metadata(ctx.db_path, patient_id, "display_name", entry.name)
    # IDs are random, so a new folder's ID must be saved or it is lost.
    if len(reid_map) != entries_before:
        save_reid_map(ctx.reid_map_path, reid_map)


def list_patients(ctx: ActionContext) -> list[dict]:
    # A running load holds its own copy of the map and would overwrite IDs saved now.
    # Checked inside _map_lock: a load that starts after the check waits, then reads the saved map.
    with _map_lock:
        if not _load_lock.locked():
            _sync_patients(ctx)
    return [{"id": p["patient_id"], "name": p["display_name"]} for p in db.get_patient_list(ctx.db_path)]


def _files_of(ctx: ActionContext, patient_id: str) -> tuple[list[tuple[str, str]], str]:
    name = db.get_patient_metadata(ctx.db_path, patient_id).get("display_name", "")
    return list_patient_files(ctx.config.patients_roots, name)


def list_files(ctx: ActionContext, patient_id: str) -> dict:
    files, status = _files_of(ctx, patient_id)
    return {"files": [label for label, _ in files], "message": status}


def open_file(ctx: ActionContext, patient_id: str, label: str) -> dict:
    """Open a file in its Windows program. Only files listed for the patient can be opened."""
    path = dict(_files_of(ctx, patient_id)[0]).get(label)
    if path is None or not os.path.isfile(path):
        return {"ok": False, "message": f"הקובץ לא נמצא: {label}"}
    try:
        os.startfile(path)
    except Exception as e:
        logger.error("Failed to open file: %s", e)
        return {"ok": False, "message": f"שגיאה בפתיחת הקובץ: {e}"}
    return {"ok": True, "message": f"נפתח: {os.path.basename(path)}"}


async def ask(ctx: ActionContext, patient_id: str, question: str) -> dict:
    if not question.strip():
        return {"ok": False, "answer": MSG_EMPTY_QUESTION}
    if not patient_id:
        return {"ok": False, "answer": MSG_NO_PATIENT}
    logger.info("Query received for patient_id=%s...", patient_id[:8])
    try:
        answer = await run_query(
            question, patient_id, ctx.config, ctx.db_path, ctx.pinecone_index, ctx.reid_map_path
        )
    except Exception as e:
        logger.error("Query error: %s", e)
        if is_netfree_block(e):
            message = netfree_message(guess_service(e))
        elif is_out_of_credit(e):
            message = credit_message(guess_service(e))
        else:
            message = MSG_QUERY_ERROR
        return {"ok": False, "answer": message}
    logger.info("Answer generated successfully")
    return {"ok": True, "answer": answer}


def load_progress() -> dict | None:
    return _progress


def _set_progress(current: int, total: int, name: str) -> None:
    global _progress
    _progress = {"current": current, "total": total, "name": name}


def last_load(ctx: ActionContext) -> str | None:
    """ISO time of the last completed load, or None."""
    try:
        with open(marker_path(ctx.config.data_dir), encoding="utf-8") as fh:
            return json.load(fh)["last_load"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _load_reply(ok: bool, summary: str, items: list | None = None, notice: str = "") -> dict:
    return {"ok": ok, "summary": summary, "items": items or [], "notice": notice}


async def load_files(ctx: ActionContext, retry_blocked: bool = False) -> dict:
    """*retry_blocked*: also load files that NetFree blocked in an earlier load."""
    global _progress
    if _load_lock.locked():
        return _load_reply(False, MSG_LOAD_RUNNING)
    async with _load_lock:
        roots = ctx.config.patients_roots
        existing = [r for r in roots if os.path.isdir(r)]
        missing = [r for r in roots if not os.path.isdir(r)]
        if not existing:
            return _load_reply(False, "אף תיקיית מטופלים לא נמצאה: " + ", ".join(roots))
        with _map_lock:
            reid_map = load_reid_map(ctx.reid_map_path)
        try:
            # In a thread of its own: name detection would block every other request, progress included.
            results = await asyncio.to_thread(lambda: asyncio.run(run_ingestion(
                existing, ctx.config, reid_map, ctx.db_path, ctx.pinecone_index,
                retry_blocked=retry_blocked, on_progress=_set_progress,
            )))
        except Exception as e:
            logger.exception("Ingestion error")
            return _load_reply(False, f"שגיאה בטעינה: {e}")
        finally:
            _progress = None

        # A completed run counts as "loaded today" even with blocked files (F5-4).
        try:
            write_last_load(ctx.config.data_dir)
        except OSError:
            logger.warning("Could not write the last-load marker", exc_info=True)

        notice = "תיקיות שלא נמצאו ולא נטענו: " + ", ".join(missing) if missing else ""
        if not results:
            return _load_reply(True, MSG_NO_DOCX, notice=notice)
        items = [
            {"name": os.path.basename(path), "status": r.status, "message": r.message,
             "warnings": r.warnings, "can_retry": r.can_retry}
            for path, r in results
        ]
        return _load_reply(True, format_report(results).split("\n", 1)[0], items, notice)
