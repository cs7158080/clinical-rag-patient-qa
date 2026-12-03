"""F5-4: the "הפעל טעינה" handler writes data/last_load.json only when a load run completes."""
import asyncio
from types import SimpleNamespace

import pytest

from app import reminder
from app.ingestion.result import IngestResult
from app.ui import gradio_app


@pytest.fixture
def ingest_files(tmp_path, db_path, monkeypatch):
    patients = tmp_path / "patients"
    patients.mkdir()
    config = SimpleNamespace(patients_roots=[str(patients)], data_dir=str(tmp_path / "data"))
    ui = gradio_app.build_app(config, db_path, None, str(tmp_path / "reid_map.json"))
    [fn] = [f.fn for f in ui.fns.values() if f.name == "ingest_files"]
    return lambda: asyncio.run(fn()), config.data_dir, monkeypatch


def test_completed_run_writes_marker_even_with_blocked_files(ingest_files):
    run, data_dir, monkeypatch = ingest_files

    async def fake_run(*args, **kwargs):
        return [("a.docx", IngestResult("blocked", "חסום"))]

    monkeypatch.setattr(gradio_app, "run_ingestion", fake_run)
    run()
    assert reminder.loaded_today(data_dir)


def test_failed_run_writes_no_marker(ingest_files):
    run, data_dir, monkeypatch = ingest_files

    async def fake_run(*args, **kwargs):
        raise RuntimeError("NER model missing")

    monkeypatch.setattr(gradio_app, "run_ingestion", fake_run)
    assert run().startswith("שגיאה בטעינה")
    assert not reminder.loaded_today(data_dir)
