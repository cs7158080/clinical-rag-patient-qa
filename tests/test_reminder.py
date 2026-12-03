"""
test_reminder.py — F5 daily load reminder: last-load marker, settings, task script, and
the "show only when not loaded today" decision. No message box, no Task Scheduler.
"""

import datetime

import pytest

from app import reminder


def test_marker_round_trip(tmp_path):
    data = tmp_path / "data"
    assert not reminder.loaded_today(str(data))                       # no marker yet
    reminder.write_last_load(str(data), datetime.datetime(2026, 12, 1, 9, 15))
    assert reminder.loaded_today(str(data), datetime.date(2026, 12, 1))
    assert not reminder.loaded_today(str(data), datetime.date(2026, 12, 2))


@pytest.mark.parametrize("content", ["", "{not json", '{"other": 1}', '{"last_load": "yesterday"}'])
def test_corrupt_marker_means_not_loaded(tmp_path, content):
    (tmp_path / reminder.MARKER_NAME).write_text(content, encoding="utf-8")
    assert not reminder.loaded_today(str(tmp_path))


@pytest.mark.parametrize("raw, expected", [("08:30", "08:30"), ("8:30", "08:30"), ("23:59", "23:59")])
def test_validate_time(raw, expected):
    assert reminder.validate_time(raw) == expected


@pytest.mark.parametrize("raw", ["24:00", "8.30", "08:60", "", "morning"])
def test_validate_time_rejects(raw):
    with pytest.raises(reminder.ReminderError):
        reminder.validate_time(raw)


def test_settings_defaults_when_key_missing(tmp_path):                # F9-4: code default
    cfg = tmp_path / "config.yaml"
    cfg.write_text('data_dir: "./d"\n', encoding="utf-8")
    assert reminder.read_settings(str(cfg)) == ("./d", "08:30")


def test_settings_read_from_config(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text('load_reminder:\n  time: "07:45"\n', encoding="utf-8")
    assert reminder.read_settings(str(cfg)) == ("./data", "07:45")


def test_register_script_sun_to_thu_with_catch_up():
    script = reminder.build_register_script(r"C:\Clinic's QA", "08:30")
    assert "-DaysOfWeek Sunday,Monday,Tuesday,Wednesday,Thursday" in script
    assert "-At '08:30'" in script
    assert "-StartWhenAvailable" in script
    assert "$start = [DateTime]::Today.Add([TimeSpan]'08:30')" in script
    assert "if ($start -le (Get-Date)) { $start = $start.AddDays(1) }" in script
    assert "$trigger.StartBoundary = $start.ToString('s')" in script
    assert r"'C:\Clinic''s QA\.venv\Scripts\pythonw.exe'" in script   # quoted for PowerShell
    assert f"-TaskName '{reminder.TASK_NAME}'" in script and "-Force" in script


def test_register_script_adds_logon_trigger():
    """A run missed while signed out is not caught up by StartWhenAvailable (seen on a real PC)."""
    script = reminder.build_register_script(r"C:\ClinicalQA", "08:30")
    assert "$logon = New-ScheduledTaskTrigger -AtLogOn -User " in script
    assert "-Trigger @($trigger, $logon)" in script


def test_register_dry_run_prints_script(tmp_path, monkeypatch, capsys):
    (tmp_path / "config.yaml").write_text('load_reminder:\n  time: "9:05"\n', encoding="utf-8")
    monkeypatch.setenv(reminder.NO_TASK_ENV, "1")
    monkeypatch.setattr(reminder.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    assert reminder.register(str(tmp_path)) == 0
    assert "-At '09:05'" in capsys.readouterr().out


def test_register_rejects_bad_time(tmp_path):
    (tmp_path / "config.yaml").write_text('load_reminder:\n  time: "25:00"\n', encoding="utf-8")
    with pytest.raises(reminder.ReminderError):
        reminder.register(str(tmp_path))


@pytest.fixture
def install(tmp_path, monkeypatch):
    """Install folder with config.yaml; message box and app launch recorded, not shown."""
    (tmp_path / "config.yaml").write_text('data_dir: "./data"\n', encoding="utf-8")
    calls = {"asked": 0, "opened": 0, "answer": False}

    def ask():
        calls["asked"] += 1
        return calls["answer"]

    monkeypatch.setattr(reminder, "ask_open_app", ask)
    monkeypatch.setattr(reminder, "open_app", lambda root: calls.__setitem__("opened", calls["opened"] + 1))
    return tmp_path, calls


SUNDAY_0900 = datetime.datetime(2026, 12, 6, 9, 0)


def test_no_reminder_when_loaded_today(install):
    root, calls = install
    reminder.write_last_load(str(root / "data"), SUNDAY_0900.replace(hour=7))
    assert reminder.remind(str(root), SUNDAY_0900) is False
    assert calls["asked"] == 0


def test_reminder_shown_when_not_loaded_and_yes_opens_app(install):
    root, calls = install
    reminder.write_last_load(str(root / "data"), SUNDAY_0900 - datetime.timedelta(days=1))
    calls["answer"] = True
    assert reminder.remind(str(root), SUNDAY_0900) is True
    assert (calls["asked"], calls["opened"]) == (1, 1)


def test_reminder_no_does_not_open_app(install):
    root, calls = install
    assert reminder.remind(str(root), SUNDAY_0900) is True
    assert (calls["asked"], calls["opened"]) == (1, 0)


@pytest.mark.parametrize("now, due", [
    (datetime.datetime(2026, 12, 6, 8, 29), False),    # Sunday, logon before 08:30
    (datetime.datetime(2026, 12, 6, 8, 30), True),     # scheduled run
    (datetime.datetime(2026, 12, 10, 12, 14), True),   # Thursday, logon after a missed run
    (datetime.datetime(2026, 12, 11, 9, 0), False),    # Friday
    (datetime.datetime(2026, 12, 12, 9, 0), False),    # Saturday
])
def test_is_due(now, due):
    assert reminder.is_due(now, "08:30") is due


def test_logon_before_reminder_time_shows_nothing(install):
    root, calls = install
    assert reminder.remind(str(root), SUNDAY_0900.replace(hour=7)) is False
    assert calls["asked"] == 0
