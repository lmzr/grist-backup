"""Argument parsing and the two exits that happen before any config work.

`--example-config` and the usage errors must never reach the config
search or the network: a user typing them has no working setup yet.
"""

import runpy
import sys
import tomllib
from importlib.resources import files

import pytest

from grist_backup import __version__, cli
from tests.conftest import ACCOUNT, DOC_ID

pytestmark = pytest.mark.usefixtures("no_network")

EXAMPLE_CONFIG = files("grist_backup").joinpath("example_config.toml").read_text()


def test_example_config_prints_the_shipped_file(run, capsys):
    """Byte-for-byte: the output is meant to be redirected into a file."""
    assert run("--example-config") == 0
    assert capsys.readouterr().out == EXAMPLE_CONFIG


def test_example_config_is_valid_toml(run, capsys):
    """A starting point that does not parse would be worse than none."""
    run("--example-config")
    parsed = tomllib.loads(capsys.readouterr().out)
    assert "accounts" in parsed


def test_example_config_skips_the_config_search(run, capsys, tmp_path):
    """It returns before find_config, so a bad -c must not derail it."""
    assert run("--example-config", "-c", str(tmp_path / "absent.toml")) == 0
    assert capsys.readouterr().out == EXAMPLE_CONFIG


def test_doc_with_all_is_rejected(run, config_file, capsys):
    with pytest.raises(SystemExit) as exc:
        run("--all", "-d", DOC_ID, "-c", config_file())
    assert exc.value.code == 2
    assert "--doc cannot be used with --all" in capsys.readouterr().err


def test_a_target_is_required(run, capsys):
    """None of -a / --all / --example-config: argparse must refuse."""
    with pytest.raises(SystemExit) as exc:
        run("--dry-run")
    assert exc.value.code == 2
    assert "one of the arguments" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ("-a", ACCOUNT, "--all"),
        ("-a", ACCOUNT, "--example-config"),
        ("--all", "--example-config"),
    ],
)
def test_targets_are_mutually_exclusive(run, capsys, argv):
    with pytest.raises(SystemExit) as exc:
        run(*argv)
    assert exc.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_version_prints_the_package_version(run, capsys):
    with pytest.raises(SystemExit) as exc:
        run("-V")
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_module_entry_point_runs_the_cli(monkeypatch, capsys):
    """`python -m grist_backup` must behave like the console script.

    Run through runpy rather than a subprocess: __main__.py is three
    lines of glue, and a subprocess would escape coverage entirely.
    """
    monkeypatch.setattr(sys, "argv", ["grist-backup", "--example-config"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("grist_backup", run_name="__main__", alter_sys=True)
    assert exc.value.code == 0
    assert capsys.readouterr().out == EXAMPLE_CONFIG


def test_module_entry_point_propagates_a_failure_code(monkeypatch):
    """`sys.exit(main())`, not a bare `main()`: cron reads that code."""
    monkeypatch.setattr(cli, "main", lambda: 2)
    monkeypatch.setattr(sys, "argv", ["grist-backup"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("grist_backup", run_name="__main__", alter_sys=True)
    assert exc.value.code == 2
