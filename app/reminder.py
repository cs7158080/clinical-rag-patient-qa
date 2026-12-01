"""
reminder.py — Daily "load the new files" reminder (F5).

Two entry points:
    python -m app.reminder            (run by Task Scheduler, via pythonw.exe)
        Not loaded today → Hebrew Yes/No message box; Yes opens the app (app.desktop).
        Already loaded today → exits silently.
    python -m app.reminder register   (run by setup.bat)
        (Re)creates the Windows scheduled task for the current user: Sun–Thu at
        load_reminder.time from config.yaml, "run as soon as possible" when missed.

The "loaded today" marker is data/last_load.json, written by the UI load handler
(gradio_app.ingest_files) after every completed load run. Settings are read straight
from config.yaml (with code defaults) so the reminder never depends on the API keys.
"""

import base64
import datetime
import json
import os
import re
import subprocess
import sys
from typing import Optional

import yaml

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER_NAME = "last_load.json"
DEFAULT_TIME = "08:30"
DEFAULT_DATA_DIR = "./data"
TASK_NAME = "ClinicalQA Load Reminder"
DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday")
# Test hook: print the PowerShell registration script instead of running it.
NO_TASK_ENV = "CLINICALQA_NO_TASK"

IDYES = 6
MB_YESNO = 0x4

MSG_REMINDER = (
    "תזכורת: עוד לא טענת היום את הקבצים החדשים.\n"
    "מסמך חדש לא נכלל בתשובות עד שטוענים אותו "
    "(לשונית \"טעינת קבצים\" ← \"הפעל טעינה\").\n\n"
    "לפתוח את המערכת עכשיו?"
)

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class ReminderError(Exception):
    """Invalid reminder settings; the message says what to fix."""


# ---------------------------------------------------------------------------
# Marker
# ---------------------------------------------------------------------------

def marker_path(data_dir: str) -> str:
    return os.path.join(data_dir, MARKER_NAME)


def write_last_load(data_dir: str, now: Optional[datetime.datetime] = None) -> None:
    """Record that a load run completed now (local time). Atomic replace."""
    now = now or datetime.datetime.now()
    os.makedirs(data_dir, exist_ok=True)
    path = marker_path(data_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"last_load": now.isoformat(timespec="seconds")}, fh)
    os.replace(tmp, path)


def loaded_today(data_dir: str, today: Optional[datetime.date] = None) -> bool:
    """True if the marker says a load run completed today. Missing/corrupt marker → False."""
    today = today or datetime.date.today()
    try:
        with open(marker_path(data_dir), encoding="utf-8") as fh:
            stamp = json.load(fh)["last_load"]
        return datetime.datetime.fromisoformat(stamp).date() == today
    except (OSError, ValueError, KeyError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def validate_time(value) -> str:
    """'8:30' / '08:30' → '08:30'. Raises ReminderError for anything else."""
    match = _TIME_RE.match(str(value).strip())
    if not match:
        raise ReminderError(
            f"load_reminder.time in config.yaml must be HH:MM (24h), got {value!r}"
        )
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def read_settings(config_path: str) -> tuple[str, str]:
    """(data_dir, raw reminder time) from config.yaml; code defaults for missing keys (F9-4).
    The time is validated only when registering, so a typo never silences the daily check."""
    raw = {}
    if os.path.isfile(config_path):
        with open(config_path, encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
    data_dir = raw.get("data_dir", DEFAULT_DATA_DIR)
    reminder = raw.get("load_reminder") or {}
    return data_dir, str(reminder.get("time", DEFAULT_TIME))


# ---------------------------------------------------------------------------
# Scheduled task
# ---------------------------------------------------------------------------

def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_register_script(root_dir: str, time_hhmm: str) -> str:
    """PowerShell that (re)creates the task for the current, logged-on user."""
    pythonw = os.path.join(root_dir, ".venv", "Scripts", "pythonw.exe")
    return "\n".join([
        "$ErrorActionPreference = 'Stop'",
        f"$action = New-ScheduledTaskAction -Execute {_ps_quote(pythonw)} "
        f"-Argument '-m app.reminder' -WorkingDirectory {_ps_quote(root_dir)}",
        f"$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek {','.join(DAYS)} "
        f"-At {_ps_quote(time_hhmm)}",
        # -At stores the start in UTC ("…Z"), which drifts an hour with daylight saving;
        # a zone-less local boundary keeps the reminder at the same wall-clock time.
        # A boundary already past would count as "missed" and pop up right at setup.
        f"$start = [DateTime]::Today.Add([TimeSpan]{_ps_quote(time_hhmm)})",
        "if ($start -le (Get-Date)) { $start = $start.AddDays(1) }",
        "$trigger.StartBoundary = $start.ToString('s')",
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable "
        "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 30)",
        f"Register-ScheduledTask -TaskName {_ps_quote(TASK_NAME)} -Action $action "
        "-Trigger $trigger -Settings $settings "
        "-Description 'Daily reminder to load new patient files' -Force | Out-Null",
    ])


def register(root_dir: str = ROOT_DIR) -> int:
    _, raw_time = read_settings(os.path.join(root_dir, "config.yaml"))
    time_hhmm = validate_time(raw_time)
    script = build_register_script(root_dir, time_hhmm)
    if os.environ.get(NO_TASK_ENV):
        print(f"{NO_TASK_ENV} set - task not registered. Script:\n{script}")
        return 0
    # -EncodedCommand (UTF-16LE) keeps a non-ASCII install path intact.
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print(f"ERROR: could not create the scheduled task:\n{result.stderr.strip()}")
        return 1
    print(f"Daily load reminder scheduled: Sun-Thu at {time_hhmm} ({TASK_NAME})")
    return 0


# ---------------------------------------------------------------------------
# Reminder run
# ---------------------------------------------------------------------------

def ask_open_app() -> bool:
    """Hebrew RTL Yes/No box; True when the user clicked Yes."""
    import ctypes
    from app.desktop import (
        MB_ICONINFORMATION, MB_RIGHT, MB_RTLREADING, MB_SETFOREGROUND, WINDOW_TITLE,
    )
    flags = MB_YESNO | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_RIGHT | MB_RTLREADING
    return ctypes.windll.user32.MessageBoxW(None, MSG_REMINDER, WINDOW_TITLE, flags) == IDYES


def open_app(root_dir: str = ROOT_DIR) -> None:
    """Start the desktop app (it brings an already-open window to the front itself)."""
    pythonw = os.path.join(root_dir, ".venv", "Scripts", "pythonw.exe")
    subprocess.Popen([pythonw, "-m", "app.desktop"], cwd=root_dir)


def remind(root_dir: str = ROOT_DIR, today: Optional[datetime.date] = None) -> bool:
    """Show the reminder if no load ran today; return True if it was shown."""
    data_dir, _ = read_settings(os.path.join(root_dir, "config.yaml"))
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(root_dir, data_dir)
    if loaded_today(data_dir, today):
        return False
    if ask_open_app():
        open_app(root_dir)
    return True


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["register"]:
            return register()
        remind()
        return 0
    except ReminderError as e:
        print(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
