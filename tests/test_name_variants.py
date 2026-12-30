"""
test_name_variants.py — patient name forms (T3 item 6) and N5.

Item 6: the folder name and the header `שם:` are both name sources, always;
a mismatch never blocks; every full form and every word of every form is
replaced. N5: single words of OTHER patients' names are not swept globally.
All names are fictitious.
"""

import asyncio
from types import SimpleNamespace

from app.deidentification.deid import (
    collect_name_variants,
    deidentify_text,
    name_words,
    sweep_reid_values,
)
from app.deidentification.reid_map import add_entity, reidentify_text
from app.deidentification.validation import validate_deidentified
from app.ingestion import pipeline
from tests.fixtures.docx_factory import write_docx

_PATIENT = "ישראל ישראלי"


# ---------------------------------------------------------------------------
# collect_name_variants / name_words
# ---------------------------------------------------------------------------

def test_header_name_always_collected_even_if_different():
    assert collect_name_variants("כהן יוסי", "דוד לוי") == ["כהן יוסי", "דוד לוי"]


def test_collect_dedups_and_handles_missing_header():
    assert collect_name_variants("כהן יוסי", "כהן יוסי") == ["כהן יוסי"]
    assert collect_name_variants("כהן יוסי", None) == ["כהן יוסי"]
    assert collect_name_variants("", "דוד לוי") == []


def test_name_words_skip_one_letter_words():
    assert name_words(["יוסי ב כהן", "דוד, לוי"]) == {"יוסי", "כהן", "דוד", "לוי"}


# ---------------------------------------------------------------------------
# Pass 1 — every form and every word of every form
# ---------------------------------------------------------------------------

def test_words_of_header_form_replaced_and_restored():
    reid_map: dict = {}
    forms = collect_name_variants("כהן יוסי", "יוסף לוי")
    text = "יוסף הגיע עם לוי, ולוי שמח. כהן יוסי ויוסף לוי."
    out = deidentify_text(text, "כהן יוסי", forms, reid_map, "x.docx")
    for word in ("יוסף", "לוי", "כהן", "יוסי"):
        assert word not in out
    # words restore exactly; a full form restores as the folder name
    assert reidentify_text(reid_map, out) == "יוסף הגיע עם לוי, ולוי שמח. כהן יוסי וכהן יוסי."


def test_name_word_not_replaced_inside_another_word():
    reid_map: dict = {}
    out = deidentify_text("הדני הגיע לדניאל", "דני דן", ["דני דן"], reid_map, "x.docx")
    assert "לדניאל" in out
    assert "הדני" not in out  # prefix letter + name is a name


# ---------------------------------------------------------------------------
# N5 — other patients' name words are not swept globally
# ---------------------------------------------------------------------------

def test_sweep_skips_given_values_and_pass2_agrees():
    reid_map: dict = {}
    add_entity(reid_map, "PERSON", "אלי")
    text = "הוא אמר אלי שהוא עייף"
    assert sweep_reid_values(text, reid_map, {"אלי"}) == text
    assert validate_deidentified(text, reid_map, {"אלי"}).failure_type != "reid_map"
    # without the skip set it is still swept (staff names found by NER stay global)
    assert "אלי" not in sweep_reid_values(text, reid_map)


def _run_dry(tmp_path, monkeypatch, reid_map, header, body="ילד בן שש."):
    """Dry-run one diagnosis of _PATIENT; return (result, text Pass 2 saw)."""
    from app.deidentification import validation

    patient = tmp_path / _PATIENT
    patient.mkdir()
    (tmp_path / "אלי אליהו").mkdir()                     # another patient
    write_docx(patient / f"סיכום אבחון {_PATIENT}.docx",
               ['בס"ד', "01/03/2026", *header, "הנדון: סיכום אבחון", "רקע:", body,
                *(["המלצות:", "להמשיך עם אלי."] if "המטפל אלי" in body else [])])
    seen = {}
    real_validate = pipeline.validate_deidentified

    def _capture(text, rmap, skip_values=frozenset(), ner_rescan=True, **kwargs):
        seen["text"] = text
        return real_validate(text, rmap, skip_values, ner_rescan, **kwargs)

    monkeypatch.setattr(pipeline, "load_ner_model", lambda models_dir: None)
    monkeypatch.setattr(pipeline, "validate_deidentified", _capture)
    monkeypatch.setattr(validation, "_ner_rescan", lambda text: (True, []))
    config = SimpleNamespace(models_dir="", run_mode="test", data_dir=str(tmp_path))
    [(_, result)] = asyncio.run(pipeline.run_ingestion(
        [str(tmp_path)], config, reid_map, None, None, dry_run=True))
    return result, seen.get("text", "")


def test_header_name_mismatch_does_not_block(tmp_path, monkeypatch):
    result, text = _run_dry(tmp_path, monkeypatch, {}, ["שם: דוד לוי"], "דוד שיתף פעולה, לוי")
    assert result.status == "ok", result.message
    assert "לוי" not in text and "דוד" not in text


def test_other_patient_name_word_not_swept(tmp_path, monkeypatch):
    reid_map: dict = {}
    add_entity(reid_map, "PERSON", "אלי אליהו")
    add_entity(reid_map, "PERSON", "אלי")            # minted for patient אלי אליהו
    add_entity(reid_map, "PERSON", "שרי")            # a staff name found by NER earlier
    result, text = _run_dry(tmp_path, monkeypatch, reid_map,
                            ["שם: ישראל ישראלי"], "הוא אמר אלי שהוא עייף, שרי הסכימה")
    assert result.status == "ok", result.message
    assert "אמר אלי" in text          # ordinary word in another patient's file
    assert "שרי" not in text          # staff names stay global (23b-3)


def test_listed_word_saved_in_map_is_not_swept(tmp_path, monkeypatch):
    """A listed word that an earlier ingestion saved as a name stays in the text."""
    reid_map: dict = {}
    add_entity(reid_map, "PERSON", "יפה")
    add_entity(reid_map, "PERSON", "שרי")
    result, text = _run_dry(tmp_path, monkeypatch, reid_map,
                            ["שם: ישראל ישראלי"], "עובד יפה, שרי הסכימה")
    assert result.status == "ok", result.message
    assert "עובד יפה" in text
    assert "שרי" not in text


def test_listed_word_is_still_masked_as_the_patients_own_name(tmp_path, monkeypatch):
    result, text = _run_dry(tmp_path, monkeypatch, {}, ["שם: ישראל יפה"], "יפה שיתפה פעולה")
    assert result.status == "ok", result.message
    assert "יפה" not in text.split()


def test_ner_found_name_still_swept_in_own_file(tmp_path, monkeypatch):
    """N5 skips other patients' name words, but never a value NER found in this
    file: found in one field, it must be swept from every other field."""
    from app.deidentification import deid

    def fake_ner(text):
        if "המטפל אלי" in text:
            s = text.index("אלי")
            return [{"text": "אלי", "label": "PER", "start": s, "end": s + 3}]
        return []

    monkeypatch.setattr(deid, "is_model_loaded", lambda: True)
    monkeypatch.setattr(deid, "extract_entities", fake_ner)
    reid_map: dict = {}
    add_entity(reid_map, "PERSON", "אלי")
    result, text = _run_dry(tmp_path, monkeypatch, reid_map, ["שם: ישראל ישראלי"],
                            "המטפל אלי הגיע")
    assert result.status == "ok", result.message
    assert "אלי" not in text
