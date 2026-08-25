"""End-to-end --dry-run behaviour through main().

Central guarantee: the filesystem is untouched and `download_document`
is never called, while the printed paths match a real run exactly.
"""

import sys
from pathlib import Path

import pytest

from grist_backup import cli
from grist_backup.api import DocMetadata
from tests.conftest import ACCOUNT, DOC_ID, DOC_NAME

pytestmark = pytest.mark.usefixtures("no_network")


@pytest.fixture
def run(monkeypatch):
    """Invoke main() with the given argv tail."""

    def _run(*argv):
        monkeypatch.setattr(sys, "argv", ["grist-backup", *argv])
        return cli.main()

    return _run


@pytest.fixture
def recorder(monkeypatch, no_network):
    """Install a download_document double; returns the recorded paths.

    Depends on `no_network` so it always overrides that double, whatever
    the fixture ordering.
    """
    paths = []

    def _download(*, output_path, **kwargs):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"")
        paths.append(output_path)

    monkeypatch.setattr(cli, "download_document", _download)
    return paths


def test_writes_nothing_at_all(run, config_file, backup_dir, capsys):
    assert run("-a", ACCOUNT, "-c", config_file(), "--dry-run") == 0
    assert not backup_dir.exists()
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "1 document(s) would be backed up." in out


def test_short_flag_is_equivalent(run, config_file, backup_dir):
    assert run("-a", ACCOUNT, "-c", config_file(), "-n") == 0
    assert not backup_dir.exists()


def test_plan_goes_to_stdout_not_the_log(run, config_file, capsys, caplog):
    """The plan is data on stdout; logs stay on the logging channel."""
    run("-a", ACCOUNT, "-c", config_file(), "--dry-run")
    out = capsys.readouterr().out
    assert DOC_ID in out
    assert DOC_NAME in out
    assert "DRY RUN" not in caplog.text
    assert DOC_ID not in caplog.text


def test_does_not_announce_a_download(run, config_file, caplog):
    run("-a", ACCOUNT, "-c", config_file(), "--dry-run")
    assert "Downloading" not in caplog.text


def test_planned_path_matches_a_real_run(
    run, config_file, recorder, capsys, monkeypatch
):
    """The whole point of a dry run: what it shows is what would happen."""
    monkeypatch.setattr(cli, "_default_filename", lambda n, **kw: f"{n}.grist.xz")
    cfg = config_file()

    run("-a", ACCOUNT, "-c", cfg, "--dry-run")
    planned = capsys.readouterr().out.split("-> ")[1].splitlines()[0].strip()

    run("-a", ACCOUNT, "-c", cfg)
    assert recorder == [Path(planned)]


def test_no_compress_changes_the_announced_extension(run, config_file, capsys):
    run("-a", ACCOUNT, "-c", config_file(), "--dry-run", "--no-compress")
    planned = capsys.readouterr().out.split("-> ")[1].splitlines()[0].strip()
    assert planned.endswith(".grist")


def test_flags_an_existing_target(run, config_file, backup_dir, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_default_filename", lambda n, **kw: f"{n}.grist.xz")
    target = backup_dir / f"{DOC_NAME}.grist.xz"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old")

    run("-a", ACCOUNT, "-c", config_file(), "--dry-run")
    assert "[overwrites existing file]" in capsys.readouterr().out
    assert target.read_bytes() == b"old"


def test_subdirs_are_resolved_from_discovery_hints(
    run, config_file, backup_dir, capsys, monkeypatch
):
    monkeypatch.setattr(
        cli,
        "fetch_account_docs",
        lambda server, key, scope: [
            (
                cli.DocRef(id=DOC_ID),
                DocMetadata(name=DOC_NAME, team_name="Acme", workspace_name="Finance"),
            )
        ],
    )
    cfg = config_file(subdirs='["team", "workspace"]')
    run("-a", ACCOUNT, "-c", cfg, "--dry-run", "--discover")
    out = capsys.readouterr().out
    assert str(backup_dir / "Acme" / "Finance") in out
    assert not backup_dir.exists()


def test_multiple_docs_are_all_listed(run, config_file, backup_dir, capsys):
    body = f"""
[accounts.{ACCOUNT}]
api_key = "test-api-key"
server = "https://grist.example.com"

[[accounts.{ACCOUNT}.docs]]
id = "{DOC_ID}"
name = "{DOC_NAME}"

[[accounts.{ACCOUNT}.docs]]
id = "zZzZ0987654321"
name = "Invoices"
"""
    assert run("--all", "-c", config_file(body), "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Invoices" in out
    assert "2 document(s) would be backed up." in out
    assert not backup_dir.exists()


def test_unknown_account_still_fails(run, config_file, capsys):
    assert run("-a", "ghost", "-c", config_file(), "--dry-run") == 2
    assert "DRY RUN" not in capsys.readouterr().out


def test_discovery_failure_is_reported_and_degrades_exit_code(
    run, config_file, caplog, monkeypatch
):
    def _boom(server, key, scope):
        raise cli.DiscoveryError("unreachable")

    monkeypatch.setattr(cli, "fetch_account_docs", _boom)
    assert run("--all", "-c", config_file(), "--dry-run", "--discover") == 2
    assert "Discovery failed" in caplog.text
