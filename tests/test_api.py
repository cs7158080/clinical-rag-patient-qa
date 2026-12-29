"""HTTP API behind the React UI: replies, messages and localhost guards."""
import asyncio
import os
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import reminder
from app.api import actions
from app.api.actions import ActionContext
from app.api.server import ApiServer, create_api
from app.ingestion.result import IngestResult


@pytest.fixture
def ctx(tmp_path, db_path):
    root = tmp_path / "patients"
    for name in ("אברהם לוי", "רבקה כהן"):
        (root / name).mkdir(parents=True)
    (root / "רבקה כהן" / "אבחון.docx").write_bytes(b"x")
    config = SimpleNamespace(patients_roots=[str(root)], data_dir=str(tmp_path / "data"))
    return ActionContext(config, db_path, None, str(tmp_path / "reid_map.json"))


@pytest.fixture
def web_dir(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<title>ui</title>", encoding="utf-8")
    (web / "app.js").write_text("1", encoding="utf-8")
    return str(web)


TOKEN = "test-token"


def make_client(ctx, web_dir, headers=None):
    return TestClient(create_api(ctx, TOKEN, web_dir), base_url="http://127.0.0.1:7860", headers=headers)


@pytest.fixture
def client(ctx, web_dir):
    return make_client(ctx, web_dir, {"X-App-Token": TOKEN})


def _patient_id(client, name):
    return next(p["id"] for p in client.get("/api/patients").json() if p["name"] == name)


def test_patients_keep_their_ids_between_calls(client):
    first = client.get("/api/patients").json()
    assert [p["name"] for p in first] == ["אברהם לוי", "רבקה כהן"]
    assert client.get("/api/patients").json() == first


def test_files_listed_from_disk(client):
    url = f"/api/patients/{_patient_id(client, 'רבקה כהן')}/files"
    assert client.get(url).json() == {"files": ["אבחון.docx"], "message": ""}
    empty = client.get(f"/api/patients/{_patient_id(client, 'אברהם לוי')}/files").json()
    assert empty["files"] == [] and empty["message"]


def test_open_only_files_of_the_patient(client, ctx, monkeypatch):
    opened = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    url = f"/api/patients/{_patient_id(client, 'רבקה כהן')}/files/open"
    assert client.post(url, json={"file": "אבחון.docx"}).json()["ok"] is True
    assert len(opened) == 1
    outside = os.path.join(ctx.config.patients_roots[0], "..", "reid_map.json")
    for file in ("../../reid_map.json", outside, "missing.docx"):
        assert client.post(url, json={"file": file}).json()["ok"] is False
    assert len(opened) == 1


def test_question_is_passed_to_the_engine_unchanged(client, ctx, monkeypatch):
    calls = []

    async def fake_query(*args):
        calls.append(args)
        return "**תשובה**"

    monkeypatch.setattr(actions, "run_query", fake_query)
    reply = client.post("/api/questions", json={"patient_id": "p1", "question": "מה הגיל?"}).json()
    assert reply == {"ok": True, "answer": "**תשובה**"}
    assert calls == [("מה הגיל?", "p1", ctx.config, ctx.db_path, None, ctx.reid_map_path)]


@pytest.mark.parametrize("patient_id,question,message", [
    ("p1", "  ", actions.MSG_EMPTY_QUESTION), ("", "שאלה", actions.MSG_NO_PATIENT),
])
def test_incomplete_question_does_not_reach_the_engine(client, monkeypatch, patient_id, question, message):
    monkeypatch.setattr(actions, "run_query", None)
    reply = client.post("/api/questions", json={"patient_id": patient_id, "question": question}).json()
    assert reply == {"ok": False, "answer": message}


@pytest.mark.parametrize("error,expected", [
    (RuntimeError("secret detail"), actions.MSG_QUERY_ERROR), (RuntimeError("blockbynetfree"), "NetFree"),
])
def test_question_error_messages(client, monkeypatch, error, expected):
    async def fail(*args):
        raise error

    monkeypatch.setattr(actions, "run_query", fail)
    reply = client.post("/api/questions", json={"patient_id": "p", "question": "שאלה"}).json()
    assert reply["ok"] is False and expected in reply["answer"] and "secret" not in reply["answer"]


def test_completed_load_reports_and_writes_marker(client, ctx, monkeypatch):
    async def fake_run(*args, **kwargs):
        return [("c:/x/a.docx", IngestResult("blocked", "חסום")), ("b.docx", IngestResult("ok", warnings=["w"]))]

    monkeypatch.setattr(actions, "run_ingestion", fake_run)
    assert client.get("/api/load").json() == {"at": None, "progress": None}
    reply = client.post("/api/load").json()
    assert reply["ok"] and reply["summary"].startswith("סיום טעינה — 1 נטענו")
    assert [(i["name"], i["status"], i["warnings"]) for i in reply["items"]] == [
        ("a.docx", "blocked", []), ("b.docx", "ok", ["w"]),
    ]
    assert reminder.loaded_today(ctx.config.data_dir)
    assert client.get("/api/load").json()["at"]


def test_failed_load_writes_no_marker(client, ctx, monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("NER model missing")

    monkeypatch.setattr(actions, "run_ingestion", fail)
    reply = client.post("/api/load").json()
    assert not reply["ok"] and reply["summary"].startswith("שגיאה בטעינה")
    assert not reminder.loaded_today(ctx.config.data_dir)


def test_second_load_is_refused_while_one_runs(ctx, monkeypatch):
    async def scenario():
        started, release = threading.Event(), threading.Event()

        async def slow_run(*args, on_progress, **kwargs):
            on_progress(12, 34, "אבחון.docx")
            started.set()
            release.wait(10)  # blocks like name detection does
            return []

        monkeypatch.setattr(actions, "run_ingestion", slow_run)
        monkeypatch.setattr(actions, "_load_lock", asyncio.Lock())
        first = asyncio.create_task(actions.load_files(ctx))
        assert await asyncio.to_thread(started.wait, 10)  # the event loop is still free
        assert actions.load_progress() == {"current": 12, "total": 34, "name": "אבחון.docx"}
        second = await actions.load_files(ctx)
        os.mkdir(os.path.join(ctx.config.patients_roots[0], "new"))
        actions.list_patients(ctx)
        assert not os.path.exists(ctx.reid_map_path)  # no new IDs while a load holds the map
        release.set()
        return await first, second

    first, second = asyncio.run(scenario())
    assert first["ok"] and second["summary"] == actions.MSG_LOAD_RUNNING
    assert actions.load_progress() is None


@pytest.mark.parametrize("body,expected", [(None, False), ({}, False), ({"retry_blocked": True}, True)])
def test_blocked_files_are_retried_only_on_request(client, monkeypatch, body, expected):
    async def fake_run(*args, retry_blocked, **kwargs):
        assert retry_blocked is expected
        return [("a.docx", IngestResult("error", "NetFree", can_retry=True))]

    monkeypatch.setattr(actions, "run_ingestion", fake_run)
    [item] = client.post("/api/load", json=body).json()["items"]
    assert item["can_retry"] is True


def test_no_new_ids_when_a_load_starts_while_the_map_is_busy(ctx, monkeypatch):
    loading = asyncio.Lock()
    monkeypatch.setattr(actions, "_load_lock", loading)

    class LoadStartsWhileWaiting:
        def __enter__(self):
            asyncio.run(loading.acquire())

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(actions, "_map_lock", LoadStartsWhileWaiting())
    actions.list_patients(ctx)
    assert not os.path.exists(ctx.reid_map_path)


def test_unreadable_root_does_not_hide_the_other_patients(client, ctx, tmp_path, monkeypatch):
    locked = tmp_path / "locked"
    locked.mkdir()
    ctx.config.patients_roots.insert(0, str(locked))
    real_scandir = os.scandir

    def scandir(path):
        if path == str(locked):
            raise PermissionError(path)
        return real_scandir(path)

    monkeypatch.setattr(actions.os, "scandir", scandir)
    assert [p["name"] for p in client.get("/api/patients").json()] == ["אברהם לוי", "רבקה כהן"]


def test_other_sites_are_refused(client):
    assert client.post("/api/load", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/patients", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/api/patients", headers={"Origin": "http://127.0.0.1:7860"}).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"X-App-Token": ""}, {"X-App-Token": "wrong"}])
def test_every_api_address_needs_the_token(ctx, web_dir, headers):
    client = make_client(ctx, web_dir, headers)
    api = [(m, r.path) for r in client.app.routes if r.path.startswith("/api/") for m in r.methods]
    assert len(api) == 6
    for method, path in api:
        assert client.request(method, path).status_code == 403
    assert not os.path.exists(ctx.reid_map_path)  # refused before any work was done
    assert client.get("/").status_code == 200  # the page itself holds no data


def test_script_type_survives_a_mimetypes_reset(ctx, web_dir):
    import mimetypes
    mimetypes.init()  # other libraries do this
    assert make_client(ctx, web_dir).get("/app.js").headers["content-type"].startswith("text/javascript")


def test_ui_is_served_with_script_type_and_not_cached(client):
    page = client.get("/")
    assert "ui" in page.text and page.headers["cache-control"] == "no-store"
    policy = page.headers["content-security-policy"]
    assert all(rule in policy for rule in ("default-src 'self'", "form-action 'none'", "base-uri 'none'"))
    assert page.headers["x-content-type-options"] == "nosniff"
    assert client.get("/app.js").headers["content-type"].startswith("text/javascript")


def test_server_starts_in_background_and_closes(ctx, web_dir):
    from app.desktop import port_in_use, wait_until_up

    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = ApiServer(create_api(ctx, TOKEN, web_dir))
    server.launch("127.0.0.1", port, background=True)
    try:
        assert wait_until_up(f"http://127.0.0.1:{port}/", timeout_s=10)
    finally:
        server.close()
    assert not port_in_use("127.0.0.1", port)


def test_committed_ui_build_is_complete():
    """index.html is built into the repo; every asset it names must be there too."""
    import re

    from app.api.server import WEB_DIR
    html = open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8").read()
    assets = re.findall(r'(?:src|href)="/([^"]+)"', html)
    assert assets and all(os.path.isfile(os.path.join(WEB_DIR, a)) for a in assets)
