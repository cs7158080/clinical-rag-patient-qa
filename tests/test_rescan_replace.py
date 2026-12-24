"""
test_rescan_replace.py — N1: names found by the Pass 2 NER re-scan are added
to the map and replaced in every field (not a block); Pass 2 then runs again
and only a second failure blocks. The NER re-scan is faked. Fictitious names.
"""

import asyncio
from types import SimpleNamespace

from app.deidentification import validation
from app.ingestion import pipeline
from tests.fixtures.docx_factory import write_docx

_PATIENT = "ישראל ישראלי"


def _run(tmp_path, monkeypatch, rescan):
    patient = tmp_path / _PATIENT
    patient.mkdir()
    write_docx(patient / f"סיכום אבחון {_PATIENT}.docx", [
        'בס"ד', "01/03/2026", "הנדון: סיכום אבחון",
        "רקע:", "הגיע עם רינה גולד.", "המלצות:", "להמשיך עם רינה גולד.",
    ])
    seen = []
    real_validate = pipeline.validate_deidentified

    def _capture(text, rmap, skip_values=frozenset(), ner_rescan=True, surnames=frozenset()):
        seen.append(text)
        return real_validate(text, rmap, skip_values, ner_rescan, surnames)

    monkeypatch.setattr(pipeline, "load_ner_model", lambda models_dir: None)
    monkeypatch.setattr(pipeline, "validate_deidentified", _capture)
    monkeypatch.setattr(validation, "_ner_rescan", rescan)
    config = SimpleNamespace(models_dir="", run_mode="test", data_dir=str(tmp_path))
    reid_map: dict = {}
    [(_, result)] = asyncio.run(pipeline.run_ingestion(
        [str(tmp_path)], config, reid_map, None, None, dry_run=True))
    return result, seen, reid_map


def _rescan_finding(name):
    def rescan(text):
        if name in text:
            s = text.index(name)
            return False, [{"text": name, "label": "PER", "start": s, "end": s + len(name)}]
        return True, []
    return rescan


def test_rescan_find_is_added_and_replaced_everywhere(tmp_path, monkeypatch):
    result, seen, reid_map = _run(tmp_path, monkeypatch, _rescan_finding("רינה גולד"))
    assert result.status == "ok", result.message
    assert len(seen) == 2                      # validated, replaced, validated again
    assert "רינה גולד" in seen[0]
    assert "רינה גולד" not in seen[1]          # replaced in both sections
    assert "רינה גולד" in reid_map.values()


def test_no_second_ner_pass_after_replace(tmp_path, monkeypatch):
    """N1: one re-scan; after its finds are replaced NER does not run again —
    otherwise new noise in the changed context blocks clean files."""
    calls = []

    def rescan(text):
        calls.append(text)
        s = text.index("רינה גולד") if "רינה גולד" in text else 0
        return False, [{"text": "רינה גולד", "label": "PER", "start": s, "end": s + 9}]

    result, seen, _ = _run(tmp_path, monkeypatch, rescan)
    assert result.status == "ok", result.message
    assert len(calls) == 1 and len(seen) == 2


def test_replaced_text_still_gets_regex_check(tmp_path, monkeypatch):
    """The second validation still runs the regex / known-value checks."""
    from app.deidentification import validation as v
    result, seen, reid_map = _run(tmp_path, monkeypatch, _rescan_finding("רינה גולד"))
    assert v.validate_deidentified(seen[1] + " 052-1234567", reid_map,
                                   ner_rescan=False).failure_type == "regex"


def test_rescan_failure_without_names_blocks_at_once(tmp_path, monkeypatch):
    """No model in production / NER error: nothing to add, so block immediately."""
    result, seen, _ = _run(tmp_path, monkeypatch, lambda text: (False, []))
    assert result.status == "blocked"
    assert len(seen) == 1


def test_rescan_span_absent_from_every_field_is_not_added(tmp_path, monkeypatch):
    """A re-scan span across a field join cannot be replaced: block, map unpolluted."""
    def cross_join(text):
        return False, [{"text": "גולד להמשיך", "label": "PER", "start": 0, "end": 11}]

    result, seen, reid_map = _run(tmp_path, monkeypatch, cross_join)
    assert result.status == "blocked"
    assert "גולד להמשיך" not in reid_map.values()
