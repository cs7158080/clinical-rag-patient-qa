"""Q&A engine: blocking API calls must not run on the event loop thread (PLAN.md T6 item 32)."""
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import app.generation.qa as qa
from app.storage.models import QueryParams


def test_sync_query_calls_run_off_the_event_loop_thread(monkeypatch):
    threads = []

    def fake_extract(question, patient_id, config):
        threads.append(threading.current_thread())
        return QueryParams(patient_id=patient_id, intent="summarize")

    def fake_retrieve(decision, config, db_path, pinecone_index):
        threads.append(threading.current_thread())
        return "no results"

    monkeypatch.setattr(qa, "extract_query_params", fake_extract)
    monkeypatch.setattr(qa, "retrieve", fake_retrieve)
    config = SimpleNamespace(anthropic=SimpleNamespace(
        generation_model="m", temperature_generation=0.0, max_tokens_generation=10,
    ), anthropic_api_key="test-key")
    answer = qa.asyncio.run(qa.run_query("שאלה", "p", config, "", MagicMock(), ""))
    assert answer == "no results"
    assert len(threads) == 2 and threading.main_thread() not in threads
