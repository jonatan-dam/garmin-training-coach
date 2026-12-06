from pathlib import Path

import pytest

from coach.config import (
    REPO_ROOT,
    ConfigError,
    Settings,
    default_values,
    load_settings,
    write_default_config,
)


def test_load_settings_from_toml(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text(f"data_dir = '{tmp_path / 'd'}'\ndb_dir = '{tmp_path / 'db'}'\n")
    settings = load_settings(config)
    assert settings.data_dir == tmp_path / "d"
    assert settings.catalog_path == tmp_path / "db" / "catalog.sqlite"


def test_missing_config_points_to_init(tmp_path: Path):
    with pytest.raises(ConfigError, match="coach init"):
        load_settings(tmp_path / "absent.toml")


def test_data_dir_inside_repo_is_rejected(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text(f"data_dir = '{REPO_ROOT / 'data'}'\ndb_dir = '{tmp_path}'\n")
    with pytest.raises(ConfigError, match="outside the code repository"):
        load_settings(config)


def test_default_data_locations_are_outside_repo():
    values = default_values()
    settings = Settings(data_dir=Path(values["data_dir"]), db_dir=Path(values["db_dir"]))
    settings.validate()
    assert not settings.data_dir.resolve().is_relative_to(REPO_ROOT)
    assert not settings.db_dir.resolve().is_relative_to(REPO_ROOT)


def test_write_default_config_does_not_overwrite(tmp_path: Path):
    config = tmp_path / "coach" / "config.toml"
    write_default_config(config)
    config.write_text("data_dir = 'custom'\ndb_dir = 'custom'\n")
    write_default_config(config)
    assert "custom" in config.read_text()
