"""
test_ner.py — sliding-window NER wrapper tests.

The ONNX model is never loaded: _extract_entities_window is monkeypatched
with a fake that finds a known name by string search, so these tests cover
window splitting, offset mapping back to full-text coordinates, and
overlap-zone deduplication only. All names are fictitious.
"""

import json

import pytest

from app.deidentification import ner


_NAME = "יוסי כהן"


def _fake_window_fn(window_text: str) -> "list[dict]":
    """Return every full occurrence of _NAME with window-local offsets."""
    entities = []
    pos = window_text.find(_NAME)
    while pos != -1:
        entities.append(
            {"text": _NAME, "label": "PER", "start": pos, "end": pos + len(_NAME)}
        )
        pos = window_text.find(_NAME, pos + 1)
    return entities


@pytest.fixture
def fake_model(monkeypatch):
    monkeypatch.setattr(ner, "_session", object())  # is_model_loaded() → True
    monkeypatch.setattr(ner, "_extract_entities_window", _fake_window_fn)


def _text_with_name_at(offset: int, total_len: int) -> str:
    """Build a filler text of *total_len* chars with _NAME planted at *offset*."""
    filler = "מילים בעברית לצורך רקע " * 400
    return filler[:offset] + _NAME + filler[: total_len - offset - len(_NAME)]


def test_short_text_single_window(fake_model):
    text = f"הגיע {_NAME} לקליניקה."
    entities = ner.extract_entities(text)
    assert len(entities) == 1
    assert text[entities[0]["start"]:entities[0]["end"]] == _NAME


def test_entity_beyond_first_window_found(fake_model):
    """A name far past _WINDOW_CHARS must be found with correct global offsets."""
    offset = ner._WINDOW_CHARS * 3 + 17
    text = _text_with_name_at(offset, total_len=ner._WINDOW_CHARS * 4)
    entities = ner.extract_entities(text)
    assert len(entities) == 1
    ent = entities[0]
    assert text[ent["start"]:ent["end"]] == _NAME


def test_entity_in_overlap_zone_deduped(fake_model):
    """A name inside an overlap zone is seen by two windows but returned once."""
    stride = ner._WINDOW_CHARS - ner._OVERLAP_CHARS
    offset = stride + 10  # inside window 1's overlap tail AND window 2's head
    text = _text_with_name_at(offset, total_len=ner._WINDOW_CHARS * 3)
    entities = ner.extract_entities(text)
    assert len(entities) == 1
    ent = entities[0]
    assert (ent["start"], ent["end"]) == (offset, offset + len(_NAME))


def test_entity_spanning_stride_boundary(fake_model):
    """A name that straddles the stride boundary is attributed to exactly one
    window and never cut."""
    stride = ner._WINDOW_CHARS - ner._OVERLAP_CHARS
    offset = stride - 3  # starts before the boundary, ends after it
    text = _text_with_name_at(offset, total_len=ner._WINDOW_CHARS * 3)
    entities = ner.extract_entities(text)
    assert len(entities) == 1
    ent = entities[0]
    assert text[ent["start"]:ent["end"]] == _NAME


def test_model_not_loaded_raises():
    with pytest.raises(RuntimeError):
        ner.extract_entities("טקסט כלשהו")


@pytest.mark.parametrize("config", [{}, {"id2label": {}}])
def test_config_without_labels_refuses_to_load(tmp_path, monkeypatch, config):
    """No labels means no entities, so loading must fail and report not-loaded."""
    monkeypatch.setattr(ner, "_session", None)
    model_dir = tmp_path / "heBERT_NER_onnx"
    model_dir.mkdir()
    (model_dir / "model.onnx").write_bytes(b"")
    (model_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

    with pytest.raises(ValueError, match="id2label"):
        ner.load_ner_model(str(tmp_path))

    assert not ner.is_model_loaded()


def _fake_needs_context(window_text: str) -> "list[dict]":
    """Like the real model: a name too close to a window edge is missed."""
    return [
        e for e in _fake_window_fn(window_text)
        if e["start"] >= 50 and e["end"] <= len(window_text) - 50
    ]


def test_three_views_find_name_missed_near_window_edge(monkeypatch):
    """N1: view 0 alone misses a name just past its stride boundary; the
    shifted views see it with enough context on both sides."""
    monkeypatch.setattr(ner, "_session", object())
    monkeypatch.setattr(ner, "_extract_entities_window", _fake_needs_context)
    assert ner._WINDOW_CHARS == 400 and len(ner._VIEW_OFFSETS) == 3
    offset = (ner._WINDOW_CHARS - ner._OVERLAP_CHARS) + 13
    text = _text_with_name_at(offset, total_len=1200)

    assert ner._scan_view(text, 0) == []
    entities = ner.extract_entities(text)
    assert [(e["start"], e["end"]) for e in entities] == [(offset, offset + len(_NAME))]
