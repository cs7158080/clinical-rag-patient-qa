"""update.bat runs from a copy in %TEMP%; the copy must be removed on every exit path."""
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows batch file")

FAKE_UPDATER = """import os, sys
with open(os.path.join(os.path.dirname(__file__), "..", "calls.txt"), "a") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("FAKE_" + sys.argv[1].upper(), "0")))
"""


@pytest.fixture
def install(tmp_path):
    """Install folder with the real update.bat, a fake app.updater/setup.bat and a working venv python."""
    root = tmp_path / "ClinicalQA"
    (root / "app").mkdir(parents=True)
    shutil.copy(os.path.join(ROOT, "update.bat"), root / "update.bat")
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "updater.py").write_text(FAKE_UPDATER, encoding="utf-8")
    (root / "setup.bat").write_text("@exit /b %FAKE_SETUP%\r\n", encoding="ascii")
    scripts = root / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    venv = os.path.dirname(os.path.dirname(sys.executable))
    shutil.copy(sys.executable, scripts / "python.exe")
    shutil.copy(os.path.join(venv, "pyvenv.cfg"), root / ".venv" / "pyvenv.cfg")
    temp = tmp_path / "temp"
    temp.mkdir()
    return root, temp


def run(root, temp, *args, **fake_codes):
    env = {**os.environ, "TEMP": str(temp), "TMP": str(temp), "CLINICALQA_NO_DIALOG": "1",
           "FAKE_SETUP": "0"}
    env.update({f"FAKE_{k.upper()}": str(v) for k, v in fake_codes.items()})
    result = subprocess.run(["cmd", "/c", str(root / "update.bat"), *args], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    calls = (root / "calls.txt").read_text().splitlines() if (root / "calls.txt").exists() else []
    return result.returncode, calls


@pytest.mark.parametrize("args, codes, expected_rc, expected_last", [
    ((), {}, 0, "notify ok"),
    ((), {"apply": 1}, 1, "notify failed"),
    ((), {"setup": 1}, 1, "notify rolledback"),
    (("/rollback",), {}, 0, "notify rollback_ok"),
    (("/rollback",), {"rollback": 1}, 1, "notify failed"),
])
def test_temp_copy_removed_and_exit_code_kept(install, args, codes, expected_rc, expected_last):
    root, temp = install
    rc, calls = run(root, temp, *args, **codes)
    assert rc == expected_rc
    assert calls[-1] == expected_last
    assert os.listdir(temp) == []
    assert (root / "update.bat").is_file()


def test_not_set_up_folder_also_removes_temp_copy(install):
    root, temp = install
    shutil.rmtree(root / ".venv")
    rc, _ = run(root, temp)
    assert rc == 1
    assert os.listdir(temp) == []
