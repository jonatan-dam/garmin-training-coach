"""Making and recording the referee's cards (M9 scope items 7–8).

- `make_card`: facts as of the card's date and the time it is made → a plan, stored in the record
  unless an identical card (same rules, settings and facts) is the latest for that date.
- `show_in_cli`: `coach today` resolves the card with the synced check-in and records it.
- `record_phone_picks`: the phone resolves the published card with its own check-in. Once that
  check-in is synced, the same resolution is recorded here, so the record holds what the phone
  showed: the card current when the check-in was saved, and any published for that day after it.

Making a card on real data stores a record, and `coach update` publishes it, so both run only
when the user asks (`coach today`) or has switched the referee on (`[referee] enabled`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd

from coach.analysis.views import Tables
from coach.recommend.card import answers_from_row, make_plan, resolve
from coach.recommend.facts import gather_facts
from coach.recommend.settings import RefereeSettings
from coach.recommend.store import PLACE_CLI, PLACE_PHONE, Card, RefereeStore


@dataclass(frozen=True)
class CheckIn:
    entry_id: str
    answers: dict
    submitted_at: pd.Timestamp  # UTC


def check_in_for(tables: Tables, day: date) -> CheckIn | None:
    """The synced morning check-in for a date (the latest entry), referee answers only."""
    morning = tables.get("journal_morning")
    if morning is None:
        return None
    rows = morning[morning["entry_date"] == pd.Timestamp(day)]
    if rows.empty:
        return None
    row = rows.iloc[-1]
    submitted = pd.Timestamp(row["submitted_at_utc"])
    return CheckIn(str(row["entry_id"]), answers_from_row(row), submitted)


def make_card(
    store: RefereeStore,
    tables: Tables,
    day: date,
    made_at: datetime,
    settings: RefereeSettings,
    planner: dict | None = None,
) -> tuple[Card, bool]:
    """The card for `day` as of `made_at` (aware), stored unless identical to the latest.
    `planner`: the strength planner's facts once it is live (rules version 3 from its switch
    date, D106); None keeps M9's own strength line."""
    facts = gather_facts(tables, day, made_at, store.record_view(made_at, day), planner)
    plan = make_plan(facts, settings)
    card_id, new = store.add_card(plan, facts, settings.as_dict())
    return store.card(card_id), new


def show_in_cli(store: RefereeStore, card: Card, tables: Tables, now: datetime) -> dict:
    """`coach today`: the card with the synced check-in of its date, recorded as shown."""
    found = check_in_for(tables, date.fromisoformat(card.card_date))
    resolved = resolve(card.plan, found.answers if found else None)
    stamp = now.isoformat(timespec="seconds")
    store.add_shown(
        card.id,
        stamp,
        PLACE_CLI,
        found.entry_id if found else None,
        found.answers if found else None,
        resolved,
        stamp,
    )
    return resolved


def record_phone_picks(store: RefereeStore, tables: Tables, now: datetime) -> int:
    """Record what the phone showed for each published card once its date's check-in is synced.
    Returns the number of new records."""
    published = store.published()
    if not published:
        return 0
    seen = {(s.card_id, s.check_in_entry) for s in store.shown() if s.place == PLACE_PHONE}
    by_date: dict[str, list[tuple[pd.Timestamp, Card]]] = {}
    for card in store.cards():
        if card.id in published:
            by_date.setdefault(card.card_date, []).append((pd.Timestamp(published[card.id]), card))
    added = 0
    stamp = now.isoformat(timespec="seconds")
    for day, pairs in by_date.items():
        found = check_in_for(tables, date.fromisoformat(day))
        if found is None:
            continue
        pairs.sort(key=lambda pair: (pair[0], pair[1].id))
        before = [pair for pair in pairs if pair[0] <= found.submitted_at]
        shown = ([before[-1]] if before else []) + [p for p in pairs if p[0] > found.submitted_at]
        for published_at, card in shown:
            if (card.id, found.entry_id) in seen:
                continue
            when = max(published_at, found.submitted_at)
            store.add_shown(
                card.id,
                when.isoformat(),
                PLACE_PHONE,
                found.entry_id,
                found.answers,
                resolve(card.plan, found.answers),
                stamp,
            )
            seen.add((card.id, found.entry_id))
            added += 1
    return added


def cards_for_update(
    store: RefereeStore,
    tables: Tables,
    now: datetime,
    settings: RefereeSettings,
    planner: dict | None = None,
) -> tuple[list[Card], int]:
    """`coach update`: record the phone's picks so far, then make today's and tomorrow's cards.
    Returns the two cards and how many records were added."""
    added = record_phone_picks(store, tables, now)
    today = now.date()
    made = [
        make_card(store, tables, day, now, settings, planner)
        for day in (today, today + timedelta(1))
    ]
    added += sum(new for _card, new in made)
    return [card for card, _new in made], added


def settings_changed(store: RefereeStore, card: Card) -> bool:
    """Whether this card's settings differ from the card made before it, with no note on the
    change since then (D64: dated reasons for changes)."""
    earlier = [c for c in store.cards() if c.id < card.id]
    if not earlier or earlier[-1].settings == card.settings:
        return False
    since = pd.Timestamp(earlier[-1].made_at)
    return not any(pd.Timestamp(n["noted_at"]) >= since for n in store.notes())
