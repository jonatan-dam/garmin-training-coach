"""Made-up strength data for the tests (M15): the made-up rules folder and builders for logged
sessions. Nothing here is real, and nothing here is anyone's program (D98)."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from coach.config import REPO_ROOT
from coach.strength.log import LiftDone, SessionDone, SetDone
from coach.strength.rules_file import check_folder, read_lifts
from coach.strength.settings import StrengthSettings

FIXTURE = REPO_ROOT / "tests" / "fixtures" / "strength"
S = StrengthSettings()
DAY = date(2026, 12, 1)  # a Tuesday


def rules():
    check = check_folder(FIXTURE)
    assert check.ok, check.problems
    return check.rules


def lifts(found=None, s: StrengthSettings = S):
    found = found or rules()
    check = read_lifts(FIXTURE, found, s.tier_limits())
    assert check.ok, check.problems
    return check.lifts


def lift(name: str, found=None):
    return next(item for item in lifts(found) if item.lift == name)


def copy_folder(dest: Path) -> Path:
    shutil.copytree(FIXTURE, dest)
    return dest


def rm_lift(
    name: str = "Lift One",
    *,
    tier: int = 1,
    rung: int = 0,
    target: str = "middle",
    kg: float | None = 80.0,
    reps: int = 4,
    goal: int = 4,
    cap: int = 5,
    rm: tuple | None = (4, "middle"),
    follow: int = 4,
    follow_letter: str = "easy",
    extra: int = 0,
    ended: str = "done",
    warm_up: str = "usual",
    **taps,
) -> LiftDone:
    """A tier-1 or tier-2 lift as logged: an RM (reps, letter) and `follow` follow-ups."""
    sets = []
    if rm is not None:
        rm_kg = taps.pop("rm_kg", kg)
        sets.append(SetDone("rm", rm_kg, rm[0], rm[1], **taps))
    sets += [SetDone("follow", kg, 2, follow_letter) for _ in range(follow)]
    sets += [SetDone("extra", kg, 2, "middle") for _ in range(extra)]
    return LiftDone(
        name, tier, rung, target, kg, reps, None, goal, cap, warm_up, ended, tuple(sets)
    )


def range_lift(
    name: str = "Lift Three",
    *,
    rung: int = 0,
    target: str = "middle",
    kg: float = 20.0,
    span: tuple[int, int] = (9, 13),
    reps: tuple[int, ...] = (13, 11, 10),
    letters: tuple[str, ...] | None = None,
    ended: str = "done",
) -> LiftDone:
    letters = letters or tuple("middle" for _ in reps)
    sets = tuple(SetDone("range", kg, r, ltr) for r, ltr in zip(reps, letters, strict=True))
    return LiftDone(
        name, 3, rung, target, kg, None, span, len(reps), len(reps), "none", ended, sets
    )


_COUNTER = [0]


@contextmanager
def ids_from(start: int = 0) -> Iterator[None]:
    """Entry ids start + 1, start + 2, ... inside the block, whatever ran before: for made-up
    sessions written to a shared fixture, which must not depend on the order the tests run in.
    Later ids stay above every id made so far."""
    saved = _COUNTER[0]
    _COUNTER[0] = start
    try:
        yield
    finally:
        _COUNTER[0] = max(saved, _COUNTER[0])


def session(day: date, *lifts: LiftDone, key: str = "X", rung: int | None = None) -> SessionDone:
    _COUNTER[0] += 1
    number = _COUNTER[0]
    rung = rung if rung is not None else max((x.rung for x in lifts), default=0)
    return SessionDone(
        entry_id=f"00000000-0000-4000-8000-{number:012d}",
        date=day.isoformat(),
        submitted_at=f"{day.isoformat()}T18:00:00Z",
        session=key,
        mode="live",
        rung=rung,
        steps=rung,
        leg="no",
        parts=(),
        plan=None,
        lifts=tuple(lifts),
    )


def logged_week(start: date) -> list[SessionDone]:
    """Sessions X, Y and Z of the made-up lifts on `start`, +2 and +4 days, each lift logged."""
    out = []
    for offset, key in ((0, "X"), (2, "Y"), (4, "Z")):
        found = []
        for item in lifts():
            if item.session != key:
                continue
            if item.tier == 3:
                span = (item.range_from, item.range_to)
                found.append(range_lift(item.lift, kg=item.estimate_kg or 10.0, span=span))
            else:
                found.append(
                    rm_lift(
                        item.lift,
                        tier=item.tier,
                        kg=item.estimate_kg,
                        reps=item.rm_reps,
                        rm=(item.rm_reps, "easy"),
                        target="easy",
                        follow=3,
                    )
                )
        out.append(session(start + timedelta(days=offset), *found, key=key))
    return out


def days(start: date, *offsets: int) -> list[date]:
    return [start + timedelta(days=o) for o in offsets]
