"""The four global accessors: account names, backup_dir, timestamp, subdirs."""

from pathlib import Path

import pytest

from grist_backup.config import (
    DEFAULT_TIMESTAMP_FORMAT,
    ConfigError,
    get_backup_dir,
    get_subdirs,
    get_timestamp_format,
    list_account_names,
)

# --- list_account_names ---------------------------------------------------


def test_account_names_follow_config_order():
    config = {"accounts": {"b": {}, "a": {}}}
    assert list_account_names(config) == ["b", "a"]


@pytest.mark.parametrize("config", [{}, {"accounts": None}, {"accounts": "text"}])
def test_account_names_default_to_empty(config):
    """Consigned divergence: get_account_config raises on the same input."""
    assert list_account_names(config) == []


# --- get_backup_dir -------------------------------------------------------


def test_backup_dir_absent_is_none():
    assert get_backup_dir({}) is None


def test_backup_dir_is_returned_as_a_path():
    assert get_backup_dir({"backup_dir": "/var/backups"}) == Path("/var/backups")


def test_backup_dir_expands_the_tilde(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert get_backup_dir({"backup_dir": "~/grist"}) == tmp_path / "grist"


def test_backup_dir_stays_relative():
    """Consigned: no resolve(), so a relative path follows the cwd."""
    assert get_backup_dir({"backup_dir": "backups"}) == Path("backups")


def test_empty_backup_dir_becomes_the_current_directory():
    """Consigned trap: backups would land in the cwd."""
    assert get_backup_dir({"backup_dir": ""}) == Path(".")


@pytest.mark.xfail(
    strict=True,
    reason="the only accessor without type validation -- a non-string "
    "raises TypeError instead of ConfigError (config.py:257)",
)
@pytest.mark.parametrize("value", [5, ["a"], {"a": 1}])
def test_non_string_backup_dir_raises_config_error(value):
    with pytest.raises(ConfigError):
        get_backup_dir({"backup_dir": value})


# --- get_timestamp_format -------------------------------------------------


def test_timestamp_format_default():
    """Pinned to the literal: the docstring promises this exact format,
    and it drives every backup filename."""
    assert DEFAULT_TIMESTAMP_FORMAT == "%Y-%m-%d_%H%M%S"
    assert get_timestamp_format({}) == DEFAULT_TIMESTAMP_FORMAT
    assert get_timestamp_format({"timestamp_format": None}) == DEFAULT_TIMESTAMP_FORMAT


def test_timestamp_format_override():
    assert get_timestamp_format({"timestamp_format": "%Y%m%d"}) == "%Y%m%d"


@pytest.mark.parametrize(("value", "type_name"), [(5, "int"), (["%Y"], "list")])
def test_timestamp_format_must_be_a_string(value, type_name):
    with pytest.raises(ConfigError) as exc:
        get_timestamp_format({"timestamp_format": value})
    assert str(exc.value) == f"'timestamp_format' must be a string, got {type_name}"


@pytest.mark.parametrize("value", ["", "not a format"])
def test_timestamp_format_is_not_validated_against_strftime(value):
    """Consigned: any string is accepted, however useless as a filename."""
    assert get_timestamp_format({"timestamp_format": value}) == value


# --- get_subdirs ----------------------------------------------------------


def test_subdirs_default_is_team():
    assert get_subdirs({}) == ["team"]
    assert get_subdirs({"subdirs": None}) == ["team"]


def test_subdirs_default_is_a_fresh_list():
    """Mutating the result must not poison the module-level default."""
    first = get_subdirs({})
    first.append("workspace")
    assert get_subdirs({}) == ["team"]


def test_subdirs_empty_means_flat_layout():
    assert get_subdirs({"subdirs": []}) == []


def test_subdirs_accepts_every_valid_value():
    values = ["account", "team", "workspace"]
    assert get_subdirs({"subdirs": values}) == values


def test_subdirs_result_is_a_copy():
    original = ["team"]
    get_subdirs({"subdirs": original}).append("workspace")
    assert original == ["team"]


@pytest.mark.parametrize(("value", "type_name"), [("team", "str"), (5, "int")])
def test_subdirs_must_be_a_list(value, type_name):
    with pytest.raises(ConfigError) as exc:
        get_subdirs({"subdirs": value})
    assert str(exc.value) == f"'subdirs' must be a list, got {type_name}"


@pytest.mark.parametrize("bad", ["org", "Team", "", None])
def test_subdirs_rejects_unknown_values(bad):
    with pytest.raises(ConfigError) as exc:
        get_subdirs({"subdirs": ["team", bad]})
    assert str(exc.value) == (
        f"Invalid subdirs value '{bad}'. Allowed: account, team, workspace"
    )


def test_subdirs_accepts_duplicates():
    """Consigned: yields a nested Acme/Acme/ hierarchy."""
    assert get_subdirs({"subdirs": ["team", "team"]}) == ["team", "team"]
