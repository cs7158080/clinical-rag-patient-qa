"""
test_glued_identifiers.py — surname / national ID glued to other letters (pilot, 2026-12-24).

NER is not loaded: these forms must be caught by rules alone. All values are fictitious.
"""

import asyncio
from types import SimpleNamespace

import pytest

from app.deidentification import validation
from app.deidentification.deid import deidentify_text, surname_words
from app.deidentification.patterns import value_regex
from app.deidentification.reid_map import reidentify_text
from app.deidentification.validation import validate_deidentified
from app.ingestion import pipeline
from tests.fixtures.docx_factory import write_docx

_FOLDER = "דנה ישראלי"


def _deid(text, folder=_FOLDER):
    reid_map: dict = {}
    return deidentify_text(text, folder, [folder], reid_map, "x.docx"), reid_map


@pytest.mark.parametrize("text", [
    "ישראלי הגיעה",
    "פגישה עם ולישראלי בבית",
    "כשישראלי הגיעה",
    "אתמול ישראליהגיעה לטיפול",
    "דנהישראלי הגיעה",
    "ישראלי5 נקודות",
    "דנה ישראליהגיעה",
])
def test_surname_replaced_even_inside_a_word_and_restored(text):
    out, reid_map = _deid(text)
    assert "ישראלי" not in out
    assert reidentify_text(reid_map, out) == text


def test_every_word_of_a_compound_surname_is_replaced():
    out, _ = _deid("אבו חציראהגיעה", "דנה אבו חצירא")
    assert "אבו" not in out and "חצירא" not in out


def test_first_name_is_not_replaced_inside_words():
    out, _ = _deid("הבנה קטגוריאלית", "אלי ישראלי")
    assert out == "הבנה קטגוריאלית"


def test_two_letter_surname_only_as_a_whole_word():
    out, _ = _deid("בר דיברה בעברית", "דנה בר")
    assert out.endswith(" דיברה בעברית") and not out.startswith("בר")


@pytest.mark.parametrize("folder,text,name", [
    ("דנה בר", "נמסר דוח ולבר ניתן עותק", "ולבר"),
    ("דנה בר", "הטופס שלבר הוחזר", "שלבר"),
    ("דנה בר", "כשבר הגיעה", "כשבר"),
    ("ישראלי דנה", "נמסר דוח ולישראלי ניתן עותק", "ישראלי"),
])
def test_own_name_after_two_prefix_letters_replaced_and_restored(folder, text, name):
    out, reid_map = _deid(text, folder)
    assert name not in out
    assert reidentify_text(reid_map, out) == text


@pytest.mark.parametrize("folder", ["דנה בר", "גיל ישראלי"])
def test_short_name_inside_ordinary_words_is_kept(folder):
    text = "דברים שהחבר אמר על התרגיל הרגיל"
    assert _deid(text, folder)[0] == text


@pytest.mark.parametrize("quote", ["'", "’", "‘", "׳"])
def test_every_apostrophe_form_of_a_name_is_replaced(quote):
    out, _ = _deid(f"משפחת צ{quote}רני הגיעה, ולצ{quote}רני נמסר דוח", "דנה צ'רני")
    assert "רני" not in out


def test_other_names_keep_a_single_prefix_letter():
    assert value_regex("בר").search("ולבר") is None
    assert value_regex("בר").search("לבר")


def test_pass2_blocks_an_own_name_left_after_two_prefix_letters():
    assert validate_deidentified("ניתן ולבר", {}, ner_rescan=False).passed
    result = validate_deidentified("ניתן ולבר", {}, ner_rescan=False, own_words={"בר"})
    assert result.failure_type == "reid_map"


def test_pass2_blocks_a_surname_with_another_apostrophe_form():
    result = validate_deidentified("אתמולצ’רני", {}, ner_rescan=False, surnames={"צ'רני"})
    assert result.failure_type == "reid_map"


def test_surname_words():
    assert surname_words("דנה ישראלי") == {"ישראלי"}
    assert surname_words("דנה בר") == surname_words("דנה") == surname_words("") == set()


@pytest.mark.parametrize("text", ["ת.ז123456789", "123456789הגיעה", "ת.ז12345678-9", "מס123456789של"])
def test_national_id_glued_to_letters_replaced_and_restored(text):
    out, reid_map = _deid(text)
    assert "12345678" not in out and "ID_" in out
    assert reidentify_text(reid_map, out) == text


def test_longer_digit_runs_are_not_national_ids():
    assert _deid("1234567890123")[0] == "1234567890123"


def test_pass2_blocks_a_surname_left_inside_a_word():
    text = "אתמול ישראליהגיעה"
    assert validate_deidentified(text, {}, ner_rescan=False).passed
    result = validate_deidentified(text, {}, ner_rescan=False, surnames={"ישראלי"})
    assert result.failure_type == "reid_map"


def test_pass2_blocks_a_glued_national_id():
    assert validate_deidentified("ת.ז123456789", {}, ner_rescan=False).failure_type == "regex"


def _run_dry(tmp_path, monkeypatch, body):
    patient = tmp_path / _FOLDER
    patient.mkdir()
    write_docx(patient / f"סיכום אבחון {_FOLDER}.docx",
               ['בס"ד', "01/03/2026", f"שם: {_FOLDER}", "הנדון: סיכום אבחון", "רקע:", body])
    seen = []
    real_validate = pipeline.validate_deidentified

    def _capture(text, *args, **kwargs):
        seen.append(text)
        return real_validate(text, *args, **kwargs)

    monkeypatch.setattr(pipeline, "load_ner_model", lambda models_dir: None)
    monkeypatch.setattr(pipeline, "validate_deidentified", _capture)
    monkeypatch.setattr(validation, "_ner_rescan", lambda text: (True, []))
    config = SimpleNamespace(models_dir="", run_mode="test", data_dir=str(tmp_path))
    [(_, result)] = asyncio.run(pipeline.run_ingestion(
        [str(tmp_path)], config, {}, None, None, dry_run=True))
    return result, seen


def test_ingested_document_has_no_glued_identifiers(tmp_path, monkeypatch):
    result, seen = _run_dry(tmp_path, monkeypatch, "ישראליהגיעה, ולישראלי קשה. ת.ז123456789")
    assert result.status == "ok", result.message
    assert "ישראלי" not in seen[0] and "123456789" not in seen[0]


def test_file_is_blocked_when_pass1_misses_a_glued_surname(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "deidentify_text", lambda text, *args: text)
    result, _ = _run_dry(tmp_path, monkeypatch, "אתמול ישראליהגיעה")
    assert result.status == "blocked"


def test_file_is_blocked_when_pass1_misses_a_two_letter_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(f"{__name__}._FOLDER", "דנה בר")
    monkeypatch.setattr(pipeline, "deidentify_text", lambda text, *args: text)
    result, _ = _run_dry(tmp_path, monkeypatch, "נמסר דוח ולבר ניתן עותק")
    assert result.status == "blocked"
