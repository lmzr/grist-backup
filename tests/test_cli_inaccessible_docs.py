"""Documents discovery lists but the server refuses to hand over.

A document shared with less than full access is visible in the API listing
yet answers 403 on download; one deleted mid-run answers 404. Neither is a
backup failure -- a cron job would report a permanent error for a document
that will never be downloadable. The tolerance stops at documents the config
asked for by name: those were requested, so losing them still fails.
"""

import logging

import pytest

from grist_backup import cli
from grist_backup.api import DocMetadata
from grist_backup.config import DocRef
from tests.conftest import ACCOUNT, DOC_ID, DOC_NAME, toml_account

OTHER_ID = "zZzZ0987654321"
OTHER_NAME = "Invoices"
THIRD_ID = "qQqQ1122334455"
THIRD_NAME = "Roadmap"

DISCOVERING = toml_account(ACCOUNT, discover="true")

# One account discovering its docs, one listing a single doc explicitly.
MIXED = toml_account("scanned", discover="true") + toml_account(
    ACCOUNT, docs=[(DOC_ID, DOC_NAME)]
)


@pytest.fixture
def discovery(monkeypatch):
    """Install a fetch_account_docs double listing the given (id, name) docs.

    The double is installed from the test body, not at fixture setup, so it
    always wins over the `no_network` double `downloader` pulls in -- whatever
    the order the two fixtures were requested in.
    """

    def install(*docs):
        listed = [(DocRef(id=doc_id), DocMetadata(name=name)) for doc_id, name in docs]
        monkeypatch.setattr(
            cli, "fetch_account_docs", lambda server, api_key, scope: listed
        )

    return install


# --------------------------------------------------------------------------
# Discovered documents -- a refusal is a warning
# --------------------------------------------------------------------------


def test_a_denied_document_is_skipped_not_failed(
    run, config_file, downloader, discovery, backup_dir, caplog
):
    """The 403 costs its own document and nothing else: exit code included."""
    caplog.set_level(logging.INFO, logger="grist_backup")
    discovery((DOC_ID, DOC_NAME), (OTHER_ID, OTHER_NAME))
    downloader.deny = {DOC_ID: 403}

    assert run("-a", ACCOUNT, "-c", config_file(DISCOVERING)) == 0
    assert downloader.ids == [DOC_ID, OTHER_ID]
    assert (
        f"[{ACCOUNT}] Skipping '{DOC_NAME}' (id: {DOC_ID}):"
        " no permission to download (HTTP 403)" in caplog.text
    )
    assert "Failed to download" not in caplog.text
    assert "Done: 1 succeeded, 0 failed, 1 skipped (no access)" in caplog.text

    written = [p.name for p in backup_dir.rglob("*") if p.is_file()]
    assert len(written) == 1
    assert written[0].startswith(f"{OTHER_NAME}_")


def test_a_vanished_document_is_skipped_too(
    run, config_file, downloader, discovery, caplog
):
    """404: deleted between the listing and the download."""
    discovery((DOC_ID, DOC_NAME))
    downloader.deny = {DOC_ID: 404}

    assert run("-a", ACCOUNT, "-c", config_file(DISCOVERING)) == 0
    assert (
        f"[{ACCOUNT}] Skipping '{DOC_NAME}' (id: {DOC_ID}):"
        " document not found (HTTP 404)" in caplog.text
    )


def test_every_document_denied_still_exits_0(
    run, config_file, downloader, discovery, backup_dir, caplog
):
    """Nothing was backed up, yet nothing went wrong either."""
    caplog.set_level(logging.INFO, logger="grist_backup")
    discovery((DOC_ID, DOC_NAME), (OTHER_ID, OTHER_NAME))
    downloader.deny = {DOC_ID: 403, OTHER_ID: 404}

    assert run("-a", ACCOUNT, "-c", config_file(DISCOVERING)) == 0
    assert "Done: 0 succeeded, 0 failed, 2 skipped (no access)" in caplog.text
    assert not [p for p in backup_dir.rglob("*") if p.is_file()]


def test_a_denied_document_does_not_degrade_an_all_run(
    run, config_file, downloader, discovery, caplog
):
    caplog.set_level(logging.INFO, logger="grist_backup")
    discovery((OTHER_ID, OTHER_NAME))
    downloader.deny = {OTHER_ID: 403}

    assert run("--all", "-c", config_file(MIXED)) == 0
    assert downloader.ids == [OTHER_ID, DOC_ID]
    assert "Done: 1 succeeded, 0 failed, 1 skipped (no access)" in caplog.text


# --------------------------------------------------------------------------
# What stays a failure
# --------------------------------------------------------------------------


def test_another_status_is_still_a_failure(
    run, config_file, downloader, discovery, caplog
):
    """Only the statuses in the table are tolerated; a 500 is a real failure."""
    discovery((DOC_ID, DOC_NAME))
    downloader.deny = {DOC_ID: 500}

    assert run("-a", ACCOUNT, "-c", config_file(DISCOVERING)) == 2
    assert f"[{ACCOUNT}] Failed to download '{DOC_NAME}'" in caplog.text
    assert "Skipping" not in caplog.text


def test_a_download_error_without_a_status_is_still_a_failure(
    run, config_file, downloader, discovery, caplog
):
    """A connection error carries no HTTP status, and must not be swallowed."""
    discovery((DOC_ID, DOC_NAME))
    downloader.fail_on = {DOC_ID}

    assert run("-a", ACCOUNT, "-c", config_file(DISCOVERING)) == 2
    assert f"[{ACCOUNT}] Failed to download '{DOC_NAME}'" in caplog.text
    assert "Skipping" not in caplog.text


def test_a_skip_does_not_mask_a_real_failure(
    run, config_file, downloader, discovery, caplog
):
    """One denied, one broken, one fine: the broken one still shows."""
    caplog.set_level(logging.INFO, logger="grist_backup")
    discovery((DOC_ID, DOC_NAME), (OTHER_ID, OTHER_NAME), (THIRD_ID, THIRD_NAME))
    downloader.deny = {DOC_ID: 403}
    downloader.fail_on = {OTHER_ID}

    assert run("-a", ACCOUNT, "-c", config_file(DISCOVERING)) == 1
    assert "Done: 1 succeeded, 1 failed, 1 skipped (no access)" in caplog.text


def test_a_denied_document_from_the_config_still_fails(
    run, config_file, downloader, caplog
):
    """An explicit docs entry was asked for by name: 403 or not, it failed."""
    downloader.deny = {DOC_ID: 403}

    assert run("-a", ACCOUNT, "-c", config_file()) == 2
    assert f"[{ACCOUNT}] Failed to download '{DOC_NAME}'" in caplog.text
    assert "Skipping" not in caplog.text


def test_a_denied_document_asked_with_doc_still_fails(
    run, config_file, downloader, caplog
):
    downloader.deny = {DOC_ID: 403}

    assert run("-a", ACCOUNT, "-d", DOC_NAME, "-c", config_file()) == 2
    assert f"[{ACCOUNT}] Failed to download '{DOC_NAME}'" in caplog.text
    assert "Skipping" not in caplog.text
