"""The exit-code contract of main(), and the closing recap.

A cron job reads nothing but the exit code, so each value is pinned:
0 all good, 1 something got through, 2 nothing did.
"""

import logging

import pytest

from grist_backup import cli
from grist_backup.api import DiscoveryError
from tests.conftest import ACCOUNT, DOC_ID, DOC_NAME, toml_account

OTHER_ID = "zZzZ0987654321"
OTHER_NAME = "Invoices"
TWO_DOCS = toml_account(ACCOUNT, docs=[(DOC_ID, DOC_NAME), (OTHER_ID, OTHER_NAME)])

# One account whose discovery fails, one that backs up a single doc.
MIXED = toml_account("scanned", discover="true") + toml_account(
    ACCOUNT, docs=[(DOC_ID, DOC_NAME)]
)


@pytest.fixture
def failing_discovery(monkeypatch):
    """Make every discovery call raise, as an unreachable server would."""

    def _fetch(server, api_key, scope):
        raise DiscoveryError("HTTP 401: invalid API key")

    monkeypatch.setattr(cli, "fetch_account_docs", _fetch)


# --------------------------------------------------------------------------
# Exit code 2 -- nothing was backed up
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("no_network")
def test_a_missing_config_exits_2(run, tmp_path, caplog):
    assert run("-a", ACCOUNT, "-c", str(tmp_path / "absent.toml")) == 2
    assert "absent.toml" in caplog.text


@pytest.mark.usefixtures("no_network")
def test_a_config_without_accounts_exits_2(run, config_file, caplog):
    assert run("--all", "-c", config_file("# no accounts here\n")) == 2
    assert "No accounts defined in config" in caplog.text


@pytest.mark.usefixtures("no_network")
def test_an_unknown_account_exits_2(run, config_file, caplog):
    assert run("-a", "ghost", "-c", config_file()) == 2
    assert "Account 'ghost' not found in config" in caplog.text


@pytest.mark.usefixtures("failing_discovery")
def test_a_single_account_discovery_failure_exits_2(run, config_file, caplog):
    assert run("-a", ACCOUNT, "-c", config_file(), "--discover") == 2
    assert f"[{ACCOUNT}] Discovery failed: HTTP 401" in caplog.text


@pytest.mark.usefixtures("no_network")
def test_a_single_account_without_docs_exits_2(run, config_file, caplog):
    assert run("-a", ACCOUNT, "-c", config_file(toml_account(ACCOUNT))) == 2
    assert f"No documents to download for account '{ACCOUNT}'" in caplog.text


@pytest.mark.usefixtures("no_network")
def test_all_accounts_without_docs_exits_2(run, config_file, caplog):
    body = toml_account("first") + toml_account("second")
    assert run("--all", "-c", config_file(body)) == 2
    assert "Nothing to do (no accounts with docs)" in caplog.text


@pytest.mark.usefixtures("failing_discovery")
def test_every_account_failing_discovery_exits_2(run, config_file, caplog):
    body = toml_account("first", discover="true") + toml_account(
        "second", discover="true"
    )
    assert run("--all", "-c", config_file(body)) == 2
    assert "Discovery failed for all accounts: first, second" in caplog.text


def test_every_download_failing_exits_2(run, config_file, downloader):
    downloader.fail_on = {DOC_ID, OTHER_ID}
    assert run("--all", "-c", config_file(TWO_DOCS)) == 2
    assert downloader.ids == [DOC_ID, OTHER_ID]


# --------------------------------------------------------------------------
# Exit code 1 -- partial success
# --------------------------------------------------------------------------


def test_a_partial_failure_exits_1(run, config_file, downloader):
    downloader.fail_on = {OTHER_ID}
    assert run("--all", "-c", config_file(TWO_DOCS)) == 1


def test_a_skipped_account_alone_still_exits_1(
    run, config_file, downloader, failing_discovery, caplog
):
    """Everything downloaded, yet an account was never reached: not a 0.

    `downloader` comes first so that `failing_discovery`, requested after
    it, wins over the `no_network` double it pulls in.
    """
    caplog.set_level(logging.INFO, logger="grist_backup")
    assert run("--all", "-c", config_file(MIXED)) == 1
    assert downloader.ids == [DOC_ID]
    assert (
        "Done: 1 succeeded, 0 failed, 1 account(s) skipped on discovery" in caplog.text
    )


# --------------------------------------------------------------------------
# Exit code 0 and the recap
# --------------------------------------------------------------------------


def test_a_full_success_exits_0(run, config_file, downloader):
    assert run("--all", "-c", config_file(TWO_DOCS)) == 0
    assert downloader.ids == [DOC_ID, OTHER_ID]


def test_a_multi_document_run_logs_a_recap(run, config_file, downloader, caplog):
    caplog.set_level(logging.INFO, logger="grist_backup")
    run("--all", "-c", config_file(TWO_DOCS))
    assert "Done: 2 succeeded, 0 failed" in caplog.text
    assert "skipped on discovery" not in caplog.text


def test_a_single_document_run_stays_quiet(run, config_file, downloader, caplog):
    """One document, nothing to sum up: the recap would be noise."""
    caplog.set_level(logging.INFO, logger="grist_backup")
    assert run("-a", ACCOUNT, "-c", config_file()) == 0
    assert "Done:" not in caplog.text


def test_the_dry_run_summary_counts_skipped_accounts(
    run, config_file, no_network, failing_discovery, capsys
):
    """`no_network` proves the surviving account was only planned, not
    downloaded; `failing_discovery` is requested after it, so it wins."""
    assert run("--all", "-c", config_file(MIXED), "--dry-run") == 1
    out = capsys.readouterr().out
    assert "1 document(s) would be backed up, 1 account(s) skipped on discovery." in out
