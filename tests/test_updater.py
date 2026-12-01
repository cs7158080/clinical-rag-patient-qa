"""
test_updater.py — F9 update mechanism (app/updater.py) against a fake install folder and
synthetic release ZIPs. No network, no uv, no message boxes.
"""

import os
import zipfile

import pytest

from app import updater
from app.updater import TOP, UpdateError

_BASE_CODE = {
    "VERSION": "commit=aaa\ndate=2026-11-01\nref=origin/main\n",
    "setup.bat": "old setup",
    "update.bat": "old update",
    "pyproject.toml": "old",
    "uv.lock": "old",
    "config.yaml": "patients_root: x\n",
    "app/desktop.py": "old desktop",
    "app/obsolete.py": "removed in the new version",
    "tamplates/טמפליט.docx": "old template",
}


def _write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _read(root, rel):
    with open(os.path.join(root, rel), encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture
def install(tmp_path):
    """An installed copy: code + client data, settings and model."""
    root = tmp_path / "ClinicalQA"
    for rel, text in _BASE_CODE.items():
        _write(root, rel, text)
    _write(root, "config.yaml", 'patients_root: "C:/clinic"\n')
    _write(root, ".env", "ANTHROPIC_API_KEY=real")
    _write(root, "data/clinical_rag.db", "db")
    _write(root, "data/reid_map.json", "{}")
    _write(root, "logs/app.log", "log")
    _write(root, "models/heBERT_NER_onnx/model.onnx", "installed model")
    _write(root, "app/__pycache__/desktop.cpython-311.pyc", "pyc")
    return str(root)


def _release(tmp_path, name="ClinicalQA-update-2026-12-01-bbb.zip", extra=None, drop=()):
    files = {
        "VERSION": "commit=bbb\ndate=2026-12-01\nref=origin/main\n",
        "setup.bat": "new setup",
        "update.bat": "new update",
        "pyproject.toml": "new",
        "uv.lock": "new",
        "config.yaml": 'patients_root: "C:/dev"\nload_reminder:\n  time: "08:30"\n',
        ".env.example": "KEY=",
        "app/desktop.py": "new desktop",
        "app/reminder.py": "new module",
        "tamplates/טמפליט.docx": "new template",
        "data/.gitkeep": "",
        **(extra or {}),
    }
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        for rel, text in files.items():
            if rel not in drop:
                zf.writestr(f"{TOP}/{rel}", text)
    return str(path)


# ---------------------------------------------------------------------------
# find_update_zip (F9-2)
# ---------------------------------------------------------------------------

def test_find_zip_uses_argument(tmp_path, install):
    path = _release(tmp_path)
    assert updater.find_update_zip(path, install) == os.path.abspath(path)


def test_find_zip_newest_in_install_folder(install):
    old = os.path.join(install, "ClinicalQA-2026-11-01-aaa.zip")
    new = os.path.join(install, "ClinicalQA-update-2026-12-01-bbb.zip")
    for p, t in ((old, 1_000_000), (new, 2_000_000)):
        open(p, "wb").close()
        os.utime(p, (t, t))
    _write(install, "other.zip", "")                                  # pattern mismatch
    assert updater.find_update_zip(None, install) == new


@pytest.mark.parametrize("arg", ["missing.zip", "notes.txt"])
def test_find_zip_rejects_bad_argument(tmp_path, install, arg):
    (tmp_path / "notes.txt").write_text("x")
    with pytest.raises(UpdateError):
        updater.find_update_zip(str(tmp_path / arg), install)


def test_find_zip_none_available(install):
    with pytest.raises(UpdateError, match="no update ZIP"):
        updater.find_update_zip(None, install)


# ---------------------------------------------------------------------------
# ZIP validation and plan (F9-3)
# ---------------------------------------------------------------------------

def test_zip_must_be_a_release(tmp_path):
    with zipfile.ZipFile(_release(tmp_path, drop=("app/desktop.py",))) as zf:
        with pytest.raises(UpdateError, match="missing: app/desktop.py"):
            updater.zip_members(zf)


@pytest.mark.parametrize("bad", [f"{TOP}/../evil.py", "other/file.py", f"{TOP}/C:/x.py"])
def test_zip_rejects_unsafe_paths(tmp_path, bad):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(bad, "x")
    with zipfile.ZipFile(path) as zf, pytest.raises(UpdateError):
        updater.zip_members(zf)


@pytest.mark.parametrize("rel, kept", [
    ("data/reid_map.json", True), ("data/.gitkeep", True), (".env", True), (".env.local", True),
    ("config.yaml", True), ("logs/x.log", True), (".venv/x", True), ("backups/x", True),
    ("app/__pycache__/a.pyc", True),
    (".env.example", False), ("app/desktop.py", False), ("models/m/model.onnx", False),
    ("setup.bat", False),
])
def test_is_kept(rel, kept):
    assert updater.is_kept(rel) is kept


def test_plan_mirrors_code_and_keeps_client_files(tmp_path, install):
    with zipfile.ZipFile(_release(tmp_path)) as zf:
        plan = updater.plan_update(updater.zip_members(zf), install)
    assert "app/reminder.py" in plan.write and "setup.bat" in plan.write
    assert "config.yaml" not in plan.write and "data/.gitkeep" not in plan.write
    assert plan.remove == ["app/obsolete.py"]                         # not models/, not __pycache__


def test_plan_replaces_models_only_when_shipped(tmp_path, install):
    path = _release(tmp_path, extra={"models/heBERT_NER_onnx/model.onnx": "new model"})
    with zipfile.ZipFile(path) as zf:
        plan = updater.plan_update(updater.zip_members(zf), install)
    assert "models/heBERT_NER_onnx/model.onnx" in plan.write


# ---------------------------------------------------------------------------
# apply / rollback (F9-3, F9-6)
# ---------------------------------------------------------------------------

def test_apply_replaces_code_keeps_data_and_settings(tmp_path, install):
    backup = updater.apply_update(_release(tmp_path), install, stamp="2026-12-01_100000")

    assert _read(install, "app/desktop.py") == "new desktop"
    assert _read(install, "app/reminder.py") == "new module"
    assert _read(install, "tamplates/טמפליט.docx") == "new template"
    assert not os.path.exists(os.path.join(install, "app/obsolete.py"))
    assert _read(install, "config.yaml") == 'patients_root: "C:/clinic"\n'
    assert _read(install, ".env") == "ANTHROPIC_API_KEY=real"
    assert _read(install, "data/reid_map.json") == "{}"
    assert _read(install, "models/heBERT_NER_onnx/model.onnx") == "installed model"
    assert _read(install, "logs/app.log") == "log"

    assert _read(backup, "files/app/desktop.py") == "old desktop"
    assert _read(backup, "files/app/obsolete.py") == "removed in the new version"
    assert _read(backup, "data/reid_map.json") == "{}"


def test_rollback_restores_previous_code(tmp_path, install, monkeypatch):
    monkeypatch.setattr(updater, "app_running", lambda: False)    # independent of this PC
    updater.apply_update(_release(tmp_path), install, stamp="2026-12-01_100000")
    _write(install, "data/clinical_rag.db", "loaded after the update")

    assert updater.cmd_rollback(auto=False, install_dir=install) == 0
    assert _read(install, "app/desktop.py") == "old desktop"
    assert _read(install, "app/obsolete.py") == "removed in the new version"
    assert not os.path.exists(os.path.join(install, "app/reminder.py"))   # created → removed
    assert _read(install, "data/clinical_rag.db") == "loaded after the update"  # manual: data kept


def test_auto_rollback_also_restores_data(tmp_path, install):
    updater.apply_update(_release(tmp_path), install, stamp="2026-12-01_100000")
    _write(install, "data/clinical_rag.db", "migrated by the failed setup")
    updater.cmd_rollback(auto=True, install_dir=install)
    assert _read(install, "data/clinical_rag.db") == "db"


def test_failure_while_copying_restores_backup(tmp_path, install, monkeypatch):
    real_remove = os.remove

    def failing_remove(path):
        if path.endswith("obsolete.py"):
            raise PermissionError("file in use")
        real_remove(path)

    monkeypatch.setattr(updater.os, "remove", failing_remove)
    with pytest.raises(PermissionError):
        updater.apply_update(_release(tmp_path), install, stamp="2026-12-01_100000")
    monkeypatch.setattr(updater.os, "remove", real_remove)

    assert _read(install, "app/desktop.py") == "old desktop"
    assert not os.path.exists(os.path.join(install, "app/reminder.py"))


def test_refuses_git_checkout(tmp_path, install):
    os.makedirs(os.path.join(install, ".git"))
    with pytest.raises(UpdateError, match="git checkout"):
        updater.apply_update(_release(tmp_path), install)


def test_prune_keeps_last_three(install):
    for i in range(5):
        _write(install, f"backups/2026-12-0{i + 1}_000000/manifest.json", "{}")
    removed = updater.prune_backups(install)
    assert [os.path.basename(p) for p in removed] == ["2026-12-01_000000", "2026-12-02_000000"]
    assert [os.path.basename(p) for p in updater.list_backups(install)] == [
        "2026-12-03_000000", "2026-12-04_000000", "2026-12-05_000000"]


def test_rollback_without_backup(install):
    with pytest.raises(UpdateError, match="no backup"):
        updater.cmd_rollback(auto=False, install_dir=install)


# ---------------------------------------------------------------------------
# Reporting and guards (F9-4, F9-7)
# ---------------------------------------------------------------------------

def test_new_config_keys(install):
    new = 'patients_root: x\nload_reminder:\n  time: "08:30"\nlogging:\n  level: INFO\n'
    _write(install, "config.yaml", "patients_root: y\nlogging:\n  level: DEBUG\n")
    assert updater.new_config_keys(new, os.path.join(install, "config.yaml")) == [
        "load_reminder", "load_reminder.time"]


def test_version_warning_on_downgrade():
    old = updater.parse_version("commit=bbb\ndate=2026-12-01\n")
    assert updater.version_warning(old, {"date": "2026-11-01"})
    assert updater.version_warning(old, {"date": "2026-12-01"}) is None
    assert updater.version_warning({}, {"date": "2026-12-01"}) is None


def test_apply_refuses_while_app_runs(install, monkeypatch):
    monkeypatch.setattr(updater, "app_running", lambda: True)
    with pytest.raises(UpdateError, match="port 7860 is in use"):
        updater.cmd_apply(None, install_dir=install)


def test_cmd_apply_end_to_end(tmp_path, install, monkeypatch, capsys):
    monkeypatch.setattr(updater, "app_running", lambda: False)
    zip_path = _release(tmp_path)
    assert updater.cmd_apply(zip_path, install_dir=install) == 0
    out = capsys.readouterr().out
    assert "2026-11-01 aaa" in out and "2026-12-01 bbb" in out
    assert "load_reminder.time" in out
    assert _read(install, "VERSION").startswith("commit=bbb")


def test_server_port_matches_app():
    from app.main import SERVER_PORT
    assert updater.SERVER_PORT == SERVER_PORT
