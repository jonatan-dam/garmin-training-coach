"""M4: the decoded-FIT cache gives the same tables as decoding, and only decodes new files."""

import shutil
from datetime import datetime

from coach.pipeline import rebuild, rebuild_message
from coach.storage.catalog import Catalog
from coach.storage.raw_store import RawStore
from coach.transform import fit_cache
from coach.transform.build import build_activities, build_fit_tables
from tests.conftest import activity, activity_details, fit_file, zipped
from tests.test_activities_fit import RUN_START, _fake, _fetch_all, _import, _write


def _rebuild(settings):
    with Catalog(settings.catalog_path) as catalog:
        result = rebuild(settings, catalog)
    tables = {p.name: p.read_bytes() for p in settings.processed_dir.glob("*.parquet")}
    shutil.rmtree(settings.processed_dir)
    return result, tables


def test_cached_rebuild_is_identical_and_decodes_nothing(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    cold, cold_tables = _rebuild(settings)
    warm, warm_tables = _rebuild(settings)
    assert (cold.fit_decoded, cold.fit_cached) == (2, 0)
    assert (warm.fit_decoded, warm.fit_cached) == (0, 2)
    assert warm_tables == cold_tables
    assert "2 FIT files (2 stored objects: 0 decoded, 2 from cache)" in rebuild_message(warm)


def test_message_tells_stored_objects_from_unique_files(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    # The same recording as a local import: one more stored object, no new FIT file.
    _import(settings, [_write(settings, "run.fit", fit_file(RUN_START, serial=11))])
    result, _tables = _rebuild(settings)
    assert "2 FIT files (3 stored objects: 3 decoded, 0 from cache)" in rebuild_message(result)


def test_cache_matches_decoding_without_cache(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    _rebuild(settings)  # fills the cache
    store = RawStore(settings.raw_dir)
    with Catalog(settings.catalog_path) as catalog:
        activities = build_activities(store, catalog)
        cached = build_fit_tables(
            store, catalog, activities, fit_cache.FitCache(settings.fit_cache_dir)
        )
        plain = build_fit_tables(store, catalog, activities)
    for name in ("files", "records", "laps", "sets"):
        assert getattr(cached, name).equals(getattr(plain, name)), name


def test_only_new_files_are_decoded(settings, make_fetcher):
    fake = _fake()
    _fetch_all(make_fetcher(fake))
    _rebuild(settings)
    start = datetime(2026, 10, 5, 6)
    fake.activities.append(activity(4, start))
    fake.details[4] = activity_details(4)
    fake.files[4] = zipped({"4.fit": fit_file(start, serial=11)})
    _fetch_all(make_fetcher(fake), ids=(1, 2, 3, 4))
    result, _tables = _rebuild(settings)
    assert (result.fit_decoded, result.fit_cached) == (1, 2)
    assert len(result.fit.files) == 3


def test_unreadable_entry_is_decoded_again(settings, make_fetcher):
    _fetch_all(make_fetcher(_fake()))
    _cold, cold_tables = _rebuild(settings)
    entries = sorted(settings.fit_cache_dir.rglob("*.pkl"))
    assert len(entries) == 2
    entries[0].write_bytes(b"truncated")
    result, tables = _rebuild(settings)
    assert (result.fit_decoded, result.fit_cached) == (1, 1)
    assert tables == cold_tables


def test_code_change_starts_a_new_cache_and_removes_the_old(settings, make_fetcher, monkeypatch):
    _fetch_all(make_fetcher(_fake()))
    _rebuild(settings)
    old = fit_cache.FitCache(settings.fit_cache_dir).dir
    monkeypatch.setattr(fit_cache, "CACHE_VERSION", fit_cache.CACHE_VERSION + 1)
    result, _tables = _rebuild(settings)
    assert result.fit_decoded == 2
    assert not old.exists()
    assert [p.name for p in settings.fit_cache_dir.iterdir()] == [fit_cache.code_key()]
