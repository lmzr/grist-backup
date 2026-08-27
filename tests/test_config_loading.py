"""`find_config`, `_check_permissions` and `load_config`.

CONFIG_FILENAMES is built at import time from Path.home(), so patching
HOME afterwards has no effect: the search-order tests replace the module
constant instead.
"""

import sys
from pathlib import Path

import pytest

from grist_backup import config
from grist_backup.config import (
    ConfigError,
    _check_permissions,
    find_config,
    load_config,
)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")


@pytest.fixture
def cfg(tmp_path):
    """Write a config file with safe permissions and return its path."""

    def _write(name="grist-backup.toml", body='key = "value"\n', mode=0o600):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        path.chmod(mode)
        return path

    return _write


# --- find_config ----------------------------------------------------------


def test_override_is_returned(cfg):
    path = cfg()
    assert find_config(str(path)) == path


def test_override_expands_the_tilde(cfg, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg(name="in-home.toml")
    assert find_config("~/in-home.toml") == tmp_path / "in-home.toml"


def test_missing_override_raises(tmp_path):
    missing = tmp_path / "nope.toml"
    with pytest.raises(ConfigError) as exc:
        find_config(str(missing))
    assert str(exc.value) == f"Config file not found: {missing}"


def test_override_pointing_at_a_directory_raises(tmp_path):
    with pytest.raises(ConfigError, match="Config file not found"):
        find_config(str(tmp_path))


def test_search_order_prefers_the_first_match(cfg, monkeypatch, tmp_path):
    first = cfg(name="first.toml")
    second = cfg(name="second.toml")
    monkeypatch.setattr(config, "CONFIG_FILENAMES", [first, second])
    assert find_config() == first


def test_search_falls_through_to_the_next_candidate(cfg, monkeypatch, tmp_path):
    second = cfg(name="second.toml")
    monkeypatch.setattr(config, "CONFIG_FILENAMES", [tmp_path / "absent.toml", second])
    assert find_config() == second


def test_a_directory_candidate_is_skipped(cfg, monkeypatch, tmp_path):
    """is_file(), not exists(): a directory must not be taken for a config."""
    decoy = tmp_path / "decoy.toml"
    decoy.mkdir()
    real = cfg(name="second.toml")
    monkeypatch.setattr(config, "CONFIG_FILENAMES", [decoy, real])
    assert find_config() == real


def test_search_resolves_relative_candidates(cfg, monkeypatch, tmp_path):
    cfg(name="grist-backup.toml")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILENAMES", [Path("grist-backup.toml")])
    found = find_config()
    assert found.is_absolute()
    assert found == (tmp_path / "grist-backup.toml").resolve()


def test_no_config_anywhere_lists_what_was_searched(monkeypatch, tmp_path):
    candidates = [tmp_path / "a.toml", tmp_path / "b.toml"]
    monkeypatch.setattr(config, "CONFIG_FILENAMES", candidates)
    with pytest.raises(ConfigError) as exc:
        find_config()
    assert str(exc.value) == (
        f"No config file found. Searched: {candidates[0]}, {candidates[1]}"
    )


def test_override_is_not_resolved_unlike_the_defaults(cfg, monkeypatch, tmp_path):
    """Consigned asymmetry: an override stays relative, defaults do not."""
    cfg(name="grist-backup.toml")
    monkeypatch.chdir(tmp_path)
    assert find_config("grist-backup.toml").is_absolute() is False


# --- _check_permissions ---------------------------------------------------


@posix_only
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_group_or_other_readable_warns(cfg, caplog, mode):
    path = cfg(mode=mode)
    _check_permissions(path)
    assert "readable by group/others" in caplog.text
    assert "chmod 600" in caplog.text


@posix_only
@pytest.mark.parametrize("mode", [0o600, 0o400, 0o200])
def test_owner_only_is_silent(cfg, caplog, mode):
    _check_permissions(cfg(mode=mode))
    assert caplog.text == ""


def test_missing_path_is_ignored(tmp_path, caplog):
    _check_permissions(tmp_path / "does-not-exist.toml")
    assert caplog.text == ""


# --- load_config ----------------------------------------------------------


def test_loads_valid_toml(cfg):
    path = cfg(body='backup_dir = "/tmp/x"\n[accounts.a]\napi_key = "k"\n')
    assert load_config(path) == {
        "backup_dir": "/tmp/x",
        "accounts": {"a": {"api_key": "k"}},
    }


def test_empty_file_is_an_empty_config(cfg):
    assert load_config(cfg(body="")) == {}


def test_invalid_toml_raises(cfg):
    path = cfg(body="this is not = = toml\n")
    with pytest.raises(ConfigError) as exc:
        load_config(path)
    assert str(exc.value).startswith(f"Invalid TOML in {path}:")


@posix_only
def test_permission_warning_precedes_parsing(cfg, caplog):
    """The warning is emitted even when the file turns out to be invalid."""
    path = cfg(body="= broken", mode=0o644)
    with pytest.raises(ConfigError):
        load_config(path)
    assert "readable by group/others" in caplog.text


def test_missing_file_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "gone.toml")


@pytest.mark.xfail(
    strict=True,
    reason="tomllib decodes the bytes itself, so a non-UTF-8 file raises "
    "UnicodeDecodeError -- neither an OSError nor a TOMLDecodeError, so "
    "both handlers miss it (config.py:105)",
)
def test_non_utf8_file_raises_config_error(tmp_path):
    """A latin-1 config holding an accented api_key is the realistic case."""
    path = tmp_path / "latin1.toml"
    path.write_bytes('api_key = "caf\u00e9"\n'.encode("latin-1"))
    with pytest.raises(ConfigError):
        load_config(path)
