"""The download loop, end to end through main().

Two guarantees dominate: one failing document must not cost the others,
and `-d/--doc` must accept both a config doc name and a bare document id.
"""

import pytest

from grist_backup import cli
from grist_backup.api import DocMetadata
from tests.conftest import (
    ACCOUNT,
    API_KEY,
    DOC_ID,
    DOC_NAME,
    SERVER,
    toml_account,
)

OTHER_ID = "zZzZ0987654321"
OTHER_NAME = "Invoices"
TWO_DOCS = toml_account(ACCOUNT, docs=[(DOC_ID, DOC_NAME), (OTHER_ID, OTHER_NAME)])


@pytest.fixture
def metadata(monkeypatch):
    """Install a fetch_doc_metadata double; returns the ids it was asked for."""
    calls = []

    def install(meta):
        def _fetch(server, api_key, doc_id):
            calls.append(doc_id)
            return meta

        monkeypatch.setattr(cli, "fetch_doc_metadata", _fetch)
        return calls

    return install


def test_a_failed_download_does_not_stop_the_others(
    run, config_file, downloader, backup_dir, caplog
):
    """The first document fails: the second must still be attempted."""
    downloader.fail_on = {DOC_ID}
    assert run("--all", "-c", config_file(TWO_DOCS)) == 1
    assert downloader.ids == [DOC_ID, OTHER_ID]
    assert f"[{ACCOUNT}] Failed to download '{DOC_NAME}'" in caplog.text
    written = [p.name for p in backup_dir.rglob("*") if p.is_file()]
    assert len(written) == 1
    assert written[0].startswith(f"{OTHER_NAME}_")


def test_the_download_receives_the_account_credentials(run, config_file, downloader):
    assert run("-a", ACCOUNT, "-c", config_file()) == 0
    (call,) = downloader
    assert call["server"] == SERVER
    assert call["api_key"] == API_KEY
    assert call["doc_id"] == DOC_ID
    assert call["no_history"] is False
    assert call["compress"] is True


def test_the_flags_reach_the_download(run, config_file, downloader):
    assert run("-a", ACCOUNT, "-c", config_file(), "--no-history", "--no-compress") == 0
    (call,) = downloader
    assert call["no_history"] is True
    assert call["compress"] is False
    assert call["output_path"].name.endswith(".grist")


def test_doc_flag_resolves_a_name_from_the_config(run, config_file, downloader):
    """The config entry supplies the id and the name, so no API lookup."""
    assert run("-a", ACCOUNT, "-d", DOC_NAME, "-c", config_file(TWO_DOCS)) == 0
    (call,) = downloader
    assert call["doc_id"] == DOC_ID
    assert call["output_path"].name.startswith(f"{DOC_NAME}_")


def test_doc_flag_falls_back_to_a_raw_id(run, config_file, downloader, metadata):
    """An id absent from the config is downloaded, named from the API."""
    asked = metadata(DocMetadata(name=OTHER_NAME))
    assert run("-a", ACCOUNT, "-d", OTHER_ID, "-c", config_file()) == 0
    assert asked == [OTHER_ID]
    (call,) = downloader
    assert call["doc_id"] == OTHER_ID
    assert call["output_path"].name.startswith(f"{OTHER_NAME}_")


def test_an_unnamed_doc_falls_back_to_its_id(
    run, config_file, downloader, metadata, caplog
):
    """Nameless metadata must still produce a file, not a crash."""
    metadata(DocMetadata())
    assert run("-a", ACCOUNT, "-d", OTHER_ID, "-c", config_file()) == 0
    assert f"No name available for doc {OTHER_ID}" in caplog.text
    assert downloader.paths[0].name.startswith(f"{OTHER_ID}_")


def test_doc_flag_ignores_the_other_config_docs(run, config_file, downloader):
    """-d overrides the docs list rather than adding to it."""
    run("-a", ACCOUNT, "-d", OTHER_NAME, "-c", config_file(TWO_DOCS))
    assert downloader.ids == [OTHER_ID]


def test_an_account_without_docs_is_skipped_under_all(
    run, config_file, downloader, caplog
):
    body = toml_account("empty") + toml_account(ACCOUNT, docs=[(DOC_ID, DOC_NAME)])
    assert run("--all", "-c", config_file(body)) == 0
    assert "Account 'empty' has no docs to back up, skipping" in caplog.text
    assert downloader.ids == [DOC_ID]


def test_output_directory_replaces_the_config_backup_dir(
    run, config_file, downloader, backup_dir, tmp_path
):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert run("-a", ACCOUNT, "-c", config_file(), "-o", str(elsewhere)) == 0
    assert downloader.paths[0].parent == elsewhere
    assert not backup_dir.exists()


def test_an_output_path_is_taken_verbatim_for_a_single_doc(
    run, config_file, downloader, tmp_path
):
    """A single doc plus an explicit path means 'write exactly there'."""
    target = tmp_path / "one-off.grist.xz"
    assert run("-a", ACCOUNT, "-c", config_file(), "-o", str(target)) == 0
    assert downloader.paths == [target]


def test_subdirs_from_the_config_are_created(run, config_file, downloader, backup_dir):
    assert run("-a", ACCOUNT, "-c", config_file(subdirs='["account"]')) == 0
    assert downloader.paths[0].parent == backup_dir / ACCOUNT
    assert (backup_dir / ACCOUNT).is_dir()
