"""Daily load reminder: last-load marker, Task Scheduler registration, Yes/No box."""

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
WEEKDAYS = (6, 0, 1, 2, 3)  # datetime.weekday() of DAYS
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
    pass



def marker_path(data_dir: str) -> str:
    return os.path.join(data_dir, MARKER_NAME)


def write_last_load(data_dir: str, now: Optional[datetime.datetime] = None) -> None:
    now = now or datetime.datetime.now()
    os.makedirs(data_dir, exist_ok=True)
    path = marker_path(data_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"last_load": now.isoformat(timespec="seconds")}, fh)
    os.replace(tmp, path)


def loaded_today(data_dir: str, today: Optional[datetime.date] = None) -> bool:
    today = today or datetime.date.today()
    try:
        with open(marker_path(data_dir), encoding="utf-8") as fh:
            stamp = json.load(fh)["last_load"]
        return datetime.datetime.fromisoformat(stamp).date() == today
    except (OSError, ValueError, KeyError, TypeError):
        return False



def validate_time(value) -> str:
    match = _TIME_RE.match(str(value).strip())
    if not match:
        raise ReminderError(
            f"load_reminder.time in config.yaml must be HH:MM (24h), got {value!r}"
        )
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def read_settings(config_path: str) -> tuple[str, str]:
    """(data_dir, raw reminder time); the time is validated only when registering."""
    raw = {}
    if os.path.isfile(config_path):
        with open(config_path, encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
    data_dir = raw.get("data_dir", DEFAULT_DATA_DIR)
    reminder = raw.get("load_reminder") or {}
    return data_dir, str(reminder.get("time", DEFAULT_TIME))



def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_register_script(root_dir: str, time_hhmm: str) -> str:
    pythonw = os.path.join(root_dir, ".venv", "Scripts", "pythonw.exe")
    return "\n".join([
        "$ErrorActionPreference = 'Stop'",
        f"$action = New-ScheduledTaskAction -Execute {_ps_quote(pythonw)} "
        f"-Argument '-m app.reminder' -WorkingDirectory {_ps_quote(root_dir)}",
        f"$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek {','.join(DAYS)} "
        f"-At {_ps_quote(time_hhmm)}",
        # Local time (DST-safe), never in the past (a past start fires at once).
        f"$start = [DateTime]::Today.Add([TimeSpan]{_ps_quote(time_hhmm)})",
        "if ($start -le (Get-Date)) { $start = $start.AddDays(1) }",
        "$trigger.StartBoundary = $start.ToString('s')",
        # StartWhenAvailable does not catch up a run missed while the user was signed out.
        "$logon = New-ScheduledTaskTrigger -AtLogOn "
        "-User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)",
        "$logon.Delay = 'PT1M'",
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable "
        "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 30)",
        f"Register-ScheduledTask -TaskName {_ps_quote(TASK_NAME)} -Action $action "
        "-Trigger @($trigger, $logon) -Settings $settings "
        "-Description 'Daily reminder to load new patient files' -Force | Out-Null",
    ])


def register(root_dir: str = ROOT_DIR) -> int:
    _, raw_time = read_settings(os.path.join(root_dir, "config.yaml"))
    time_hhmm = validate_time(raw_time)
    script = build_register_script(root_dir, time_hhmm)
    if os.environ.get(NO_TASK_ENV):
        print(f"{NO_TASK_ENV} set - task not registered. Script:\n{script}")
        return 0
    # -EncodedCommand keeps a non-ASCII install path intact.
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



def ask_open_app() -> bool:
    import ctypes
    from app.desktop import (
        MB_ICONINFORMATION, MB_RIGHT, MB_RTLREADING, MB_SETFOREGROUND, WINDOW_TITLE,
    )
    flags = MB_YESNO | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_RIGHT | MB_RTLREADING
    return ctypes.windll.user32.MessageBoxW(None, MSG_REMINDER, WINDOW_TITLE, flags) == IDYES


def open_app(root_dir: str = ROOT_DIR) -> None:
    pythonw = os.path.join(root_dir, ".venv", "Scripts", "pythonw.exe")
    subprocess.Popen([pythonw, "-m", "app.desktop"], cwd=root_dir)


def is_due(now: datetime.datetime, time_hhmm: str) -> bool:
    """Sun-Thu at or after the reminder time (the logon trigger also fires before it)."""
    return now.weekday() in WEEKDAYS and now.strftime("%H:%M") >= time_hhmm


def remind(root_dir: str = ROOT_DIR, now: Optional[datetime.datetime] = None) -> bool:
    """Show the box when due and no load ran today; True if shown."""
    now = now or datetime.datetime.now()
    data_dir, raw_time = read_settings(os.path.join(root_dir, "config.yaml"))
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(root_dir, data_dir)
    if not is_due(now, validate_time(raw_time)) or loaded_today(data_dir, now.date()):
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
