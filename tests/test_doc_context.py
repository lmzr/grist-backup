"""`_resolve_doc_context` -- name resolution and subdirectory components.

Covers the lazy-fetch optimisation: `fetch_doc_metadata` must only be
called when the config override and the discovery hint cannot supply
every field the layout needs.
"""

import pytest

from grist_backup import cli
from grist_backup.api import DocMetadata
from grist_backup.config import AccountConfig, DocRef

ACCOUNT = "myaccount"
DOC_ID = "aBcDeF1234567890"


@pytest.fixture
def account():
    return AccountConfig(api_key="test-api-key", server="https://grist.example.com")


@pytest.fixture
def fetched(monkeypatch):
    """Install a fetch_doc_metadata double; returns its call log."""
    calls = []

    def install(meta):
        def _fetch(server, api_key, doc_id):
            calls.append(doc_id)
            return meta

        monkeypatch.setattr(cli, "fetch_doc_metadata", _fetch)
        return calls

    return install


def test_config_name_wins_over_hint(account, fetched):
    calls = fetched(DocMetadata(name="FromApi"))
    name, parts = cli._resolve_doc_context(
        DocRef(id=DOC_ID, name="FromConfig"),
        ACCOUNT,
        account,
        [],
        DocMetadata(name="FromHint"),
    )
    assert name == "FromConfig"
    assert parts == []
    assert calls == []


def test_hint_name_used_without_any_fetch(account, fetched):
    calls = fetched(DocMetadata(name="FromApi"))
    name, _ = cli._resolve_doc_context(
        DocRef(id=DOC_ID), ACCOUNT, account, [], DocMetadata(name="FromHint")
    )
    assert name == "FromHint"
    assert calls == []


def test_complete_hint_skips_the_fetch(account, fetched):
    """The optimisation that makes discovery cheap: one call, not N+1."""
    calls = fetched(DocMetadata(name="Unused"))
    name, parts = cli._resolve_doc_context(
        DocRef(id=DOC_ID),
        ACCOUNT,
        account,
        ["team", "workspace"],
        DocMetadata(name="Budget", team_name="Acme", workspace_name="Finance"),
    )
    assert (name, parts) == ("Budget", ["Acme", "Finance"])
    assert calls == []


def test_incomplete_hint_triggers_the_fetch(account, fetched):
    calls = fetched(DocMetadata(team_name="Acme", workspace_name="Finance"))
    name, parts = cli._resolve_doc_context(
        DocRef(id=DOC_ID, name="Budget"),
        ACCOUNT,
        account,
        ["team", "workspace"],
        DocMetadata(),
    )
    assert (name, parts) == ("Budget", ["Acme", "Finance"])
    assert calls == [DOC_ID]


def test_missing_metadata_drops_the_subdir_level(account, fetched):
    fetched(DocMetadata(name="Budget", team_name="Acme"))
    _, parts = cli._resolve_doc_context(
        DocRef(id=DOC_ID), ACCOUNT, account, ["team", "workspace"], DocMetadata()
    )
    assert parts == ["Acme"]


def test_account_component_needs_no_api_call(account, fetched):
    calls = fetched(DocMetadata())
    _, parts = cli._resolve_doc_context(
        DocRef(id=DOC_ID, name="Budget"),
        ACCOUNT,
        account,
        ["account"],
        DocMetadata(),
    )
    assert parts == [ACCOUNT]
    assert calls == []


def test_falls_back_to_doc_id_when_no_name(account, fetched, caplog):
    fetched(DocMetadata())
    name, _ = cli._resolve_doc_context(
        DocRef(id=DOC_ID), ACCOUNT, account, [], DocMetadata()
    )
    assert name == DOC_ID
    assert "No name available" in caplog.text


def test_subdir_components_are_sanitized(account, fetched):
    fetched(DocMetadata(team_name="Acme/Corp", workspace_name="R&D: 2026"))
    _, parts = cli._resolve_doc_context(
        DocRef(id=DOC_ID, name="Budget"),
        ACCOUNT,
        account,
        ["team", "workspace"],
        DocMetadata(),
    )
    assert parts == ["Acme_Corp", "R&D_ 2026"]


def test_malformed_hint_name_is_treated_as_missing(account, fetched):
    """A list where the API promised a string must not reach _sanitize.

    Treated exactly like an absent name: the metadata fetch is attempted,
    then the id is used.
    """
    calls = fetched(DocMetadata())
    name, _ = cli._resolve_doc_context(
        DocRef(id=DOC_ID), ACCOUNT, account, [], DocMetadata(name=["Budget"])
    )
    assert name == DOC_ID
    assert calls == [DOC_ID]


def test_malformed_subdir_components_are_dropped(account, fetched):
    calls = fetched(DocMetadata())
    _, parts = cli._resolve_doc_context(
        DocRef(id=DOC_ID, name="Budget"),
        ACCOUNT,
        account,
        ["team", "workspace"],
        DocMetadata(team_name=["Acme"], workspace_name={"n": 1}),
    )
    assert parts == []
    assert calls == [DOC_ID]
