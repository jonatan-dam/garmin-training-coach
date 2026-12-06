"""`coach schedule install|remove|status` (M8b, D56): one Windows task that runs `coach update`.

v1 runs it a little after sign-in, then every `interval_minutes` while you stay signed in. The
task runs as you and only while you are logged on, so it can read Credential Manager without a
stored password, and it never wakes the PC. A second start while one runs is ignored.

The hourly runs come from a daily trigger from midnight, repeating every interval for the day.
Repetition on the sign-in trigger itself never fired on this PC (2026-11-06: one run at sign-in,
then none for six hours, with no next run scheduled), so the sign-in trigger only has its delay.
Missed runs are not made up (`StartWhenAvailable` false), and a run while you are not logged on
does not start.

`task_xml` already takes daily times and a wake flag, so M8c adds settings, not a redesign. The
definition is Task Scheduler's XML, registered with `schtasks /Create /XML`; every Windows call
goes through `run`, so tests replace Windows.
"""

from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path
from xml.etree import ElementTree as ET

from coach.config import Settings

TASK_NAME = "coach-update"
TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
TIME_LIMIT = "PT30M"  # a run that hangs is stopped; the update lock treats older locks as stale
ARGUMENTS = "-m coach.cli update --scheduled"
DESCRIPTION = (
    "coach update: fetch from Garmin, sync the journal, rebuild and publish the phone snapshot. "
    "Remove with `uv run coach schedule remove`."
)
RESULT_TEXT = {
    0: "success",
    1: "a step failed: see the log below",
    267009: "running now",
    267011: "has not run yet",
}

Runner = Callable[..., subprocess.CompletedProcess]


class ScheduleError(Exception):
    """Windows refused or the task is missing."""


@dataclass(frozen=True)
class TaskSpec:
    command: Path  # the project's pythonw.exe: no console window
    arguments: str
    working_dir: Path
    user_id: str  # the current user's SID
    interval_minutes: int
    delay_minutes: int
    first_day: date  # the first date of the daily triggers: the day of installing
    daily_times: tuple[time, ...] = ()  # M8c: fixed clock times, e.g. 07:15
    wake: bool = False  # M8c: wake the PC from sleep for a run


DAY_MINUTES = 24 * 60


def duration(minutes: int) -> str:
    """An ISO 8601 duration, as Task Scheduler writes them."""
    return f"PT{minutes // 60}H" if minutes and minutes % 60 == 0 else f"PT{minutes}M"


def _add(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
    node = ET.SubElement(parent, tag)
    if text is not None:
        node.text = text
    return node


def task_xml(spec: TaskSpec) -> str:
    """The task definition. Element order follows Task Scheduler's own exports."""
    task = ET.Element("Task", {"version": "1.2", "xmlns": TASK_NS})
    info = _add(task, "RegistrationInfo")
    _add(info, "Description", DESCRIPTION)

    triggers = _add(task, "Triggers")
    logon = _add(triggers, "LogonTrigger")
    _add(logon, "Enabled", "true")
    _add(logon, "UserId", spec.user_id)
    if spec.delay_minutes:
        _add(logon, "Delay", duration(spec.delay_minutes))
    # Every interval through the day, from midnight. Element order follows the schema:
    # Repetition, StartBoundary, Enabled, then the schedule.
    every = _add(triggers, "CalendarTrigger")
    if spec.interval_minutes < DAY_MINUTES:
        repetition = _add(every, "Repetition")
        _add(repetition, "Interval", duration(spec.interval_minutes))
        _add(repetition, "Duration", "P1D")
        _add(repetition, "StopAtDurationEnd", "false")
    _add(every, "StartBoundary", f"{spec.first_day.isoformat()}T00:00:00")
    _add(every, "Enabled", "true")
    _add(_add(every, "ScheduleByDay"), "DaysInterval", "1")
    for moment in spec.daily_times:
        daily = _add(triggers, "CalendarTrigger")
        start = f"{spec.first_day.isoformat()}T{moment.strftime('%H:%M')}:00"
        _add(daily, "StartBoundary", start)
        _add(daily, "Enabled", "true")
        _add(_add(daily, "ScheduleByDay"), "DaysInterval", "1")

    principal = _add(_add(task, "Principals"), "Principal")
    principal.set("id", "Author")
    _add(principal, "UserId", spec.user_id)
    _add(principal, "LogonType", "InteractiveToken")  # only while you are logged on
    _add(principal, "RunLevel", "LeastPrivilege")

    settings = _add(task, "Settings")
    _add(settings, "MultipleInstancesPolicy", "IgnoreNew")
    _add(settings, "DisallowStartIfOnBatteries", "false")
    _add(settings, "StopIfGoingOnBatteries", "false")
    _add(settings, "AllowHardTerminate", "true")
    _add(settings, "StartWhenAvailable", "false")
    _add(settings, "RunOnlyIfNetworkAvailable", "false")
    idle = _add(settings, "IdleSettings")
    _add(idle, "StopOnIdleEnd", "false")
    _add(idle, "RestartOnIdle", "false")
    _add(settings, "AllowStartOnDemand", "true")
    _add(settings, "Enabled", "true")
    _add(settings, "Hidden", "false")
    _add(settings, "RunOnlyIfIdle", "false")
    _add(settings, "WakeToRun", "true" if spec.wake else "false")
    _add(settings, "ExecutionTimeLimit", TIME_LIMIT)
    _add(settings, "Priority", "7")

    actions = _add(task, "Actions", None)
    actions.set("Context", "Author")
    command = _add(actions, "Exec")
    _add(command, "Command", str(spec.command))
    _add(command, "Arguments", spec.arguments)
    _add(command, "WorkingDirectory", str(spec.working_dir))
    body = ET.tostring(task, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-16"?>\n' + body


def _windows(run: Runner, args: Sequence[str]) -> subprocess.CompletedProcess:
    return run(list(args), capture_output=True, text=True, encoding="oem", errors="replace")


def current_user_sid(run: Runner = subprocess.run) -> str:
    """The SID of the signed-in user, from `whoami /user`."""
    result = _windows(run, ["whoami", "/user", "/fo", "csv", "/nh"])
    rows = list(csv.reader(result.stdout.splitlines()))
    if result.returncode != 0 or not rows or len(rows[0]) < 2 or not rows[0][1].startswith("S-"):
        raise ScheduleError("Could not read the current user's SID from `whoami /user`.")
    return rows[0][1]


def pythonw_path(python: Path) -> Path:
    found = python.with_name("pythonw.exe")
    if not found.exists():
        raise ScheduleError(f"No pythonw.exe next to {python}; run this with `uv run`.")
    return found


def spec_for(settings: Settings, python: Path, user_id: str, today: date | None = None) -> TaskSpec:
    """v1: no daily times and no wake (D56)."""
    return TaskSpec(
        command=pythonw_path(python),
        arguments=ARGUMENTS,
        working_dir=settings.db_dir,
        user_id=user_id,
        interval_minutes=settings.schedule.interval_minutes,
        delay_minutes=settings.schedule.delay_minutes,
        first_day=today or date.today(),
    )


def register(xml: str, run: Runner, name: str = TASK_NAME) -> None:
    """`schtasks /Create /XML`, replacing a task of that name. schtasks reads UTF-16 XML."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "task.xml"
        path.write_text(xml, encoding="utf-16")
        result = _windows(run, ["schtasks", "/Create", "/TN", name, "/XML", str(path), "/F"])
    if result.returncode != 0:
        raise ScheduleError(f"Windows refused the task: {(result.stderr or result.stdout).strip()}")


def install(
    settings: Settings, run: Runner = subprocess.run, python: Path | None = None
) -> TaskSpec:
    settings.db_dir.mkdir(parents=True, exist_ok=True)
    spec = spec_for(settings, python or Path(sys.executable), current_user_sid(run))
    register(task_xml(spec), run)
    return spec


def remove(run: Runner = subprocess.run, name: str = TASK_NAME) -> bool:
    """Unregister the task explicitly (an expired task is not removed by itself). False if there
    was none."""
    if query(run, name) is None:
        return False
    result = _windows(run, ["schtasks", "/Delete", "/TN", name, "/F"])
    if result.returncode != 0 or query(run, name) is not None:
        raise ScheduleError(f"Could not remove {name}: {(result.stderr or result.stdout).strip()}")
    return True


def _status_script(name: str) -> str:
    return (
        "$ErrorActionPreference='Stop';"
        f"$t=Get-ScheduledTask -TaskName '{name}';"
        "$i=$t|Get-ScheduledTaskInfo;"
        "$f={param($d) if($d -and $d.Year -gt 2000){$d.ToString('s')}};"
        "$g=$t.Triggers|Where-Object {$_.Repetition.Interval}|Select-Object -First 1;"
        "$l=$t.Triggers|Where-Object {$_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger'}"
        "|Select-Object -First 1;"
        "[pscustomobject]@{state=[string]$t.State;last_run=(&$f $i.LastRunTime);"
        "next_run=(&$f $i.NextRunTime);last_result=$i.LastTaskResult;"
        "interval=[string]$g.Repetition.Interval;delay=[string]$l.Delay;"
        "wake=[bool]$t.Settings.WakeToRun}|ConvertTo-Json -Compress"
    )


def query(run: Runner = subprocess.run, name: str = TASK_NAME) -> dict | None:
    """The task's state, last and next runs and last result; None if there is no such task."""
    script = _status_script(name)
    result = _windows(run, ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script])
    if result.returncode != 0:
        return None
    try:
        found = json.loads(result.stdout)
    except ValueError:
        raise ScheduleError("Unexpected answer from Get-ScheduledTaskInfo.") from None
    for key in ("last_run", "next_run", "interval", "delay"):  # PowerShell 5.1 writes {} for none
        if not isinstance(found.get(key), str) or not found[key]:
            found[key] = None
    return found


def result_text(code: int | None) -> str:
    if code is None:
        return "unknown"
    return RESULT_TEXT.get(code, f"code {code} (0x{code & 0xFFFFFFFF:X})")


def duration_words(value: str | None) -> str:
    """`PT1H30M` → `1 h 30 min`; empty → `none`."""
    found = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not value or not found or not any(found.groups()):
        return value or "none"
    hours, minutes, seconds = (int(part or 0) for part in found.groups())
    parts = [f"{hours} h" if hours else "", f"{minutes} min" if minutes else ""]
    parts.append(f"{seconds} s" if seconds else "")
    return " ".join(part for part in parts if part)


def _when(value: str | None) -> str:
    return value.replace("T", " ")[:16] if value else "none"


def status_text(found: dict | None) -> str:
    if found is None:
        return f"No task {TASK_NAME}. Install it with `uv run coach schedule install`."
    wake = "wakes the PC" if found.get("wake") else "never wakes the PC"
    return "\n".join(
        [
            f"Task {TASK_NAME}: {found.get('state')}.",
            f"  Runs {duration_words(found.get('delay'))} after sign-in, then every "
            f"{duration_words(found.get('interval'))} while signed in; {wake}.",
            f"  Last run: {_when(found.get('last_run'))} "
            f"({result_text(found.get('last_result'))}).",
            f"  Next run: {_when(found.get('next_run'))}.",
        ]
    )
