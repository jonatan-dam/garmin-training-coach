"""M8b: `coach schedule`, with Windows replaced by a fake: these tests register no task."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from coach import cli
from coach.config import ScheduleConfig, Settings, schedule_config_from
from coach.phone import schedule
from coach.phone.schedule import ARGUMENTS, TaskSpec, task_xml

NS = {"t": schedule.TASK_NS}
SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
PYTHONW = Path(r"C:\repo\.venv\Scripts\pythonw.exe")


def spec(**changes) -> TaskSpec:
    values = {
        "command": PYTHONW,
        "arguments": ARGUMENTS,
        "working_dir": Path(r"C:\Users\me\AppData\Local\coach"),
        "user_id": SID,
        "interval_minutes": 60,
        "delay_minutes": 2,
        "first_day": date(2026, 11, 7),
    }
    return TaskSpec(**(values | changes))


def parse(xml: str) -> ET.Element:
    assert xml.startswith('<?xml version="1.0" encoding="UTF-16"?>')
    return ET.fromstring(xml.split("\n", 1)[1])


def text(root: ET.Element, path: str) -> str | None:
    found = root.find(path, NS)
    return None if found is None else found.text


def tags(element: ET.Element) -> list[str]:
    return [child.tag.split("}")[1] for child in element]


def test_v1_runs_after_sign_in_then_hourly_as_you_only_while_logged_on():
    root = parse(task_xml(spec()))
    triggers = root.find("t:Triggers", NS)
    assert tags(triggers) == ["LogonTrigger", "CalendarTrigger"]
    assert text(triggers, "t:LogonTrigger/t:UserId") == SID
    assert text(triggers, "t:LogonTrigger/t:Delay") == "PT2M"
    # Repetition on the sign-in trigger never fired on this PC (2026-11-06): the hourly runs come
    # from a daily trigger from midnight, repeating every hour for the day.
    assert triggers.find("t:LogonTrigger/t:Repetition", NS) is None
    hourly = triggers.find("t:CalendarTrigger", NS)
    assert tags(hourly) == ["Repetition", "StartBoundary", "Enabled", "ScheduleByDay"]  # schema
    assert text(hourly, "t:Repetition/t:Interval") == "PT1H"
    assert text(hourly, "t:Repetition/t:Duration") == "P1D"
    assert text(hourly, "t:Repetition/t:StopAtDurationEnd") == "false"
    assert text(hourly, "t:StartBoundary") == "2026-11-07T00:00:00"
    assert text(hourly, "t:ScheduleByDay/t:DaysInterval") == "1"
    assert text(root, "t:Settings/t:StartWhenAvailable") == "false"  # missed runs are not made up
    assert text(root, "t:Principals/t:Principal/t:UserId") == SID
    assert text(root, "t:Principals/t:Principal/t:LogonType") == "InteractiveToken"
    assert text(root, "t:Principals/t:Principal/t:RunLevel") == "LeastPrivilege"
    assert text(root, "t:Settings/t:MultipleInstancesPolicy") == "IgnoreNew"  # second start
    assert text(root, "t:Settings/t:WakeToRun") == "false"
    assert text(root, "t:Settings/t:DisallowStartIfOnBatteries") == "false"
    assert text(root, "t:Settings/t:ExecutionTimeLimit") == "PT30M"
    assert text(root, "t:Actions/t:Exec/t:Command") == str(PYTHONW)
    assert text(root, "t:Actions/t:Exec/t:Arguments") == "-m coach.cli update --scheduled"
    assert root.find(".//t:Password", NS) is None and "Password" not in task_xml(spec())


def test_m8c_daily_times_and_wake_change_only_their_parts():
    plain = parse(task_xml(spec()))
    woken = parse(
        task_xml(
            spec(daily_times=(time(7, 15), time(20, 30)), wake=True, first_day=date(2027, 1, 4))
        )
    )
    daily = woken.findall("t:Triggers/t:CalendarTrigger", NS)
    assert [text(t, "t:StartBoundary") for t in daily] == [
        "2027-01-04T00:00:00",  # the hourly runs
        "2027-01-04T07:15:00",
        "2027-01-04T20:30:00",
    ]
    assert all(text(t, "t:ScheduleByDay/t:DaysInterval") == "1" for t in daily)
    assert [t.find("t:Repetition", NS) is not None for t in daily] == [True, False, False]
    assert text(woken, "t:Settings/t:WakeToRun") == "true"
    assert text(plain, "t:Settings/t:WakeToRun") == "false"
    assert text(woken, "t:Principals/t:Principal/t:LogonType") == "InteractiveToken"
    assert text(woken, "t:Triggers/t:LogonTrigger/t:Delay") == text(
        plain, "t:Triggers/t:LogonTrigger/t:Delay"
    )


def test_a_daily_interval_runs_once_a_day_without_repetition():
    root = parse(task_xml(spec(interval_minutes=1440)))
    hourly = root.find("t:Triggers/t:CalendarTrigger", NS)
    assert hourly.find("t:Repetition", NS) is None
    assert text(hourly, "t:StartBoundary") == "2026-11-07T00:00:00"


def test_the_daily_trigger_starts_on_the_day_of_installing(settings, python):
    found = schedule.spec_for(settings, python, SID, today=date(2026, 12, 1))
    assert found.first_day == date(2026, 12, 1)
    assert schedule.spec_for(settings, python, SID).first_day == date.today()


@pytest.mark.parametrize(
    ("minutes", "iso"), [(60, "PT1H"), (120, "PT2H"), (90, "PT90M"), (15, "PT15M"), (2, "PT2M")]
)
def test_durations(minutes, iso):
    assert schedule.duration(minutes) == iso


def test_no_delay_leaves_the_element_out():
    assert text(parse(task_xml(spec(delay_minutes=0))), "t:Triggers/t:LogonTrigger/t:Delay") is None


def test_xml_escapes_paths():
    root = parse(task_xml(spec(working_dir=Path(r"C:\Users\A & B <x>"))))
    assert text(root, "t:Actions/t:Exec/t:WorkingDirectory") == r"C:\Users\A & B <x>"


@dataclass
class FakeWindows:
    installed: str | None = None  # the registered XML
    calls: list[list[str]] = field(default_factory=list)
    create_status: int = 0
    whoami: str = f'"pc\\me","{SID}"\r\n'

    def __call__(self, args, **kwargs):
        assert kwargs["capture_output"] and kwargs["text"]
        self.calls.append(list(args))
        if args[0] == "whoami":
            return subprocess.CompletedProcess(args, 0, self.whoami, "")
        if args[:2] == ["schtasks", "/Create"]:
            raw = Path(args[args.index("/XML") + 1]).read_bytes()
            assert raw.startswith(b"\xff\xfe")  # UTF-16 with its byte order mark
            if self.create_status == 0:
                self.installed = raw.decode("utf-16")
            return subprocess.CompletedProcess(args, self.create_status, "", "ERROR: refused")
        if args[:2] == ["schtasks", "/Delete"]:
            self.installed = None
            return subprocess.CompletedProcess(args, 0, "SUCCESS", "")
        if args[0] == "powershell.exe":
            if self.installed is None:
                return subprocess.CompletedProcess(args, 1, "", "No MSFT_ScheduledTask objects")
            found = {
                "state": "Ready",
                "last_run": {},
                "next_run": "2026-11-06T19:32:00",
                "last_result": 267011,
                "interval": "PT1H",
                "delay": "PT2M",
                "wake": False,
            }
            return subprocess.CompletedProcess(args, 0, json.dumps(found), "")
        raise AssertionError(args)


@pytest.fixture
def python(tmp_path) -> Path:
    folder = tmp_path / "venv" / "Scripts"
    folder.mkdir(parents=True)
    (folder / "pythonw.exe").write_bytes(b"")
    return folder / "python.exe"


def test_install_registers_the_definition_for_the_current_user(settings, python):
    windows = FakeWindows()
    installed = schedule.install(settings, windows, python)
    assert installed.user_id == SID and installed.command == python.with_name("pythonw.exe")
    root = parse(windows.installed.lstrip("\ufeff"))
    assert text(root, "t:Actions/t:Exec/t:WorkingDirectory") == str(settings.db_dir)
    create = next(c for c in windows.calls if c[:2] == ["schtasks", "/Create"])
    assert create[create.index("/TN") + 1] == "coach-update" and "/F" in create
    assert not Path(create[create.index("/XML") + 1]).exists()  # the temporary file is gone


def test_install_takes_the_interval_and_delay_from_config(tmp_path, python):
    settings = Settings(
        tmp_path / "d",
        tmp_path / "l",
        schedule=ScheduleConfig(interval_minutes=30, delay_minutes=5),
    )
    windows = FakeWindows()
    schedule.install(settings, windows, python)
    root = parse(windows.installed.lstrip("\ufeff"))
    assert text(root, "t:Triggers/t:CalendarTrigger/t:Repetition/t:Interval") == "PT30M"
    assert text(root, "t:Triggers/t:LogonTrigger/t:Delay") == "PT5M"


def test_install_reports_a_refusal_and_a_missing_pythonw(settings, python, tmp_path):
    with pytest.raises(schedule.ScheduleError, match="refused"):
        schedule.install(settings, FakeWindows(create_status=1), python)
    with pytest.raises(schedule.ScheduleError, match="pythonw"):
        schedule.install(settings, FakeWindows(), tmp_path / "python.exe")
    with pytest.raises(schedule.ScheduleError, match="SID"):
        schedule.install(settings, FakeWindows(whoami="garbage"), python)


def test_remove_unregisters_explicitly_and_leaves_nothing(settings, python):
    windows = FakeWindows()
    schedule.install(settings, windows, python)
    assert schedule.remove(windows) is True
    assert windows.installed is None
    assert schedule.query(windows) is None
    assert schedule.remove(windows) is False  # nothing left to remove


def test_status_shows_last_and_next_runs(settings, python):
    windows = FakeWindows()
    assert "No task coach-update" in schedule.status_text(schedule.query(windows))
    schedule.install(settings, windows, python)
    found = schedule.query(windows)
    assert found["last_run"] is None  # PowerShell 5.1 wrote {} for "never"
    shown = schedule.status_text(found)
    assert "Runs 2 min after sign-in, then every 1 h while signed in" in shown
    assert "never wakes the PC" in shown
    assert "Last run: none (has not run yet)." in shown
    assert "Next run: 2026-11-06 19:32." in shown


def test_result_codes_and_durations_in_words():
    assert schedule.result_text(0) == "success"
    assert schedule.result_text(1).startswith("a step failed")
    assert schedule.result_text(2147942402) == "code 2147942402 (0x80070002)"
    assert schedule.duration_words("PT1H30M") == "1 h 30 min"
    assert schedule.duration_words(None) == "none"


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"interval_minutes": 5}, "from 15 to 1440"),
        ({"interval_minutes": True}, "whole number"),
        ({"delay_minutes": 61}, "from 0 to 60"),
        ({"wake": True}, "unknown settings: wake"),
        ("hourly", "must be a table"),
    ],
)
def test_schedule_settings_are_checked(values, problem):
    with pytest.raises(ValueError, match=problem):
        schedule_config_from(values)


def test_schedule_settings_default_and_read():
    assert schedule_config_from(None) == ScheduleConfig(60, 2)
    assert schedule_config_from({"interval_minutes": 30}) == ScheduleConfig(30, 2)


def test_status_command_prints_the_last_update(monkeypatch, settings, capsys):
    settings.db_dir.mkdir(parents=True)
    record = {
        "trigger": "schedule",
        "started_at": "2026-11-06T19:32:00+01:00",
        "finished_at": "2026-11-06T19:32:09+01:00",
        "steps": [{"name": "publish", "status": "ok", "detail": "21000 bytes.", "seconds": 0.4}],
    }
    settings.update_log_path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(schedule, "query", lambda *a, **k: None)
    assert cli.main(["schedule", "status"]) == 0
    out = capsys.readouterr().out
    assert "No task coach-update" in out and "publish  ok" in out and "21000 bytes." in out
