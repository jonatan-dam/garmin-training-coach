"""M12: the evaluation record, `evaluation.sqlite` (note, section 10; acceptance 5). Nothing here
is real: the figures are made up."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from coach.evaluate.frozen import TABLES, EvaluationStore

WHEN = "2027-02-09T08:00:00+01:00"


@pytest.fixture
def store(tmp_path):
    with EvaluationStore(tmp_path / "local" / "evaluation.sqlite") as found:
        yield found


def _fill(store: EvaluationStore) -> None:
    store.add_eval_from(date(2026, 11, 16), date(2026, 11, 17), 1, WHEN)
    store.add_referee_stretch(1, 1, date(2026, 11, 16), date(2027, 2, 7), {"a": [1, 2]}, WHEN)
    store.add_model_stretch(
        2, "rating", 1, 4, 1, date(2026, 11, 30), date(2027, 2, 15), {"verdict": "x"}, WHEN
    )


def test_stored_once_then_read_as_stored(store):
    assert store.eval_from() is None
    assert store.referee_stretch(1, 1) is None and store.model_stretch(2, "rating", 1, 4, 1) is None
    _fill(store)
    assert store.eval_from() == date(2026, 11, 16)
    found = store.referee_stretch(1, 1)
    assert found.figures == {"a": [1, 2]} and found.stored_on == date(2027, 2, 9)
    assert store.model_stretch(2, "rating", 1, 4, 1).figures == {"verdict": "x"}
    # Another note version, stretch or comparison is another key.
    assert store.referee_stretch(2, 1) is None and store.referee_stretch(1, 2) is None
    assert store.model_stretch(2, "rating", 1, 3, 1) is None
    assert store.model_stretch(2, "hrv", 1, 4, 1) is None
    assert store.counts() == {"eval_from": 1, "referee_stretches": 1, "model_stretches": 1}


def test_a_stretch_cannot_be_stored_twice(store):
    _fill(store)
    with pytest.raises(ValueError, match="stored once"):
        store.add_eval_from(date(2026, 11, 23), date(2026, 11, 24), 1, WHEN)
    with pytest.raises(sqlite3.IntegrityError):
        store.add_referee_stretch(1, 1, date(2026, 11, 16), date(2027, 2, 7), {"a": 0}, WHEN)
    with pytest.raises(sqlite3.IntegrityError):
        store.add_model_stretch(
            2, "rating", 1, 4, 1, date(2026, 11, 30), date(2027, 2, 15), {}, WHEN
        )
    assert store.referee_stretch(1, 1).figures == {"a": [1, 2]}


@pytest.mark.parametrize("table", TABLES)
def test_the_record_refuses_updates_and_deletes(tmp_path, table):
    path = tmp_path / "evaluation.sqlite"
    with EvaluationStore(path) as store:
        _fill(store)
    conn = sqlite3.connect(path)
    try:
        for sql in (f"UPDATE {table} SET stored_at = 'x'", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(sql)
    finally:
        conn.close()
    with EvaluationStore(path) as store:  # still there, unchanged
        assert store.counts() == {"eval_from": 1, "referee_stretches": 1, "model_stretches": 1}


def test_each_write_is_backed_up(tmp_path):
    backup = tmp_path / "TrainingData" / "backup" / "evaluation.sqlite"
    with EvaluationStore(tmp_path / "local" / "evaluation.sqlite", backup) as store:
        assert not backup.exists()  # opening writes nothing worth a copy
        store.add_eval_from(date(2026, 11, 16), date(2026, 11, 17), 1, WHEN)
        with EvaluationStore(backup) as copy:
            assert copy.eval_from() == date(2026, 11, 16)
        store.add_referee_stretch(1, 1, date(2026, 11, 16), date(2027, 2, 7), {"a": 1}, WHEN)
    with EvaluationStore(backup) as copy:
        assert copy.referee_stretch(1, 1).figures == {"a": 1}
