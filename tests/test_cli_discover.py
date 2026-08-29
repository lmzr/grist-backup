"""`_resolve_account_docs` and `_describe_scope`.

The priority ladder decides how many documents a run touches, so each
rung is pinned separately: CLI --discover > config discover > the
explicit docs list.
"""

import logging

import pytest

from grist_backup import cli
from grist_backup.api import DiscoveryError, DocMetadata
from grist_backup.config import AccountConfig, DiscoverEntry, DocRef
from tests.conftest import ACCOUNT, API_KEY, DOC_ID, DOC_NAME, SERVER, TEAM, WORKSPACE

OTHER_ID = "zZzZ0987654321"
DISCOVERED = [(DocRef(id=OTHER_ID), DocMetadata(name="Invoices"))]


@pytest.fixture
def account():
    """An account factory; `docs` and `discover` are what tests vary."""

    def _make(*, docs=(), discover=False):
        return AccountConfig(
            api_key=API_KEY, server=SERVER, docs=list(docs), discover=discover
        )

    return _make


@pytest.fixture
def discovery(monkeypatch):
    """Install a fetch_account_docs double; returns its call log.

    Each entry is the (server, api_key, scope) triple, which is how the
    scope actually sent to the API gets asserted on.
    """
    calls = []

    def install(result):
        def _fetch(server, api_key, scope):
            calls.append((server, api_key, scope))
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(cli, "fetch_account_docs", _fetch)
        return calls

    return install


# --------------------------------------------------------------------------
# _describe_scope -- pure, it only feeds log messages
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        (None, "all accessible teams"),
        ([DiscoverEntry(team=TEAM)], f"team '{TEAM}' (all workspaces)"),
        (
            [DiscoverEntry(team=TEAM, workspaces=[WORKSPACE])],
            f"team '{TEAM}' workspaces ['{WORKSPACE}']",
        ),
        (
            [DiscoverEntry(team=TEAM, workspaces=[]), DiscoverEntry(team="Other")],
            f"team '{TEAM}' workspaces []; team 'Other' (all workspaces)",
        ),
    ],
)
def test_describe_scope(scope, expected):
    assert cli._describe_scope(scope) == expected


# --------------------------------------------------------------------------
# _resolve_account_docs -- the priority ladder
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("no_network")
def test_explicit_docs_are_returned_without_any_api_call(account):
    """`no_network` turns any API call into a failure, which is the point:
    a plain docs list must cost nothing."""
    doc = DocRef(id=DOC_ID, name=DOC_NAME)
    result, discovered = cli._resolve_account_docs(
        ACCOUNT, account(docs=[doc]), cli_discover=False
    )
    assert result == [(doc, DocMetadata())]
    assert discovered is False


def test_config_discover_true_scans_everything(account, discovery):
    calls = discovery(DISCOVERED)
    result, discovered = cli._resolve_account_docs(
        ACCOUNT, account(discover=True), cli_discover=False
    )
    assert result == DISCOVERED
    assert discovered is True
    assert calls == [(SERVER, API_KEY, None)]


def test_config_discover_list_passes_its_scope_through(account, discovery):
    scope = [DiscoverEntry(team=TEAM, workspaces=[WORKSPACE])]
    calls = discovery(DISCOVERED)
    result, discovered = cli._resolve_account_docs(
        ACCOUNT, account(discover=scope), cli_discover=False
    )
    assert result == DISCOVERED
    assert discovered is True
    assert calls == [(SERVER, API_KEY, scope)]


def test_the_cli_flag_widens_a_config_scope(account, discovery):
    """--discover means 'everything you can see', so it drops the scope."""
    calls = discovery(DISCOVERED)
    cli._resolve_account_docs(
        ACCOUNT,
        account(discover=[DiscoverEntry(team=TEAM)]),
        cli_discover=True,
    )
    assert calls == [(SERVER, API_KEY, None)]


def test_the_cli_flag_overrides_an_explicit_docs_list(account, discovery):
    discovery(DISCOVERED)
    result, discovered = cli._resolve_account_docs(
        ACCOUNT,
        account(docs=[DocRef(id=DOC_ID, name=DOC_NAME)]),
        cli_discover=True,
    )
    assert result == DISCOVERED
    assert discovered is True


def test_explicit_docs_are_ignored_when_discovering(account, discovery, caplog):
    discovery(DISCOVERED)
    result, _ = cli._resolve_account_docs(
        ACCOUNT,
        account(docs=[DocRef(id=DOC_ID, name=DOC_NAME)], discover=True),
        cli_discover=False,
    )
    assert result == DISCOVERED
    assert f"Account '{ACCOUNT}': discover is enabled, ignoring 1 explicit doc(s)" in (
        caplog.text
    )


def test_nothing_is_ignored_when_there_are_no_explicit_docs(account, discovery, caplog):
    """The warning must not fire on the ordinary discover-only account."""
    discovery(DISCOVERED)
    cli._resolve_account_docs(ACCOUNT, account(discover=True), cli_discover=False)
    assert "ignoring" not in caplog.text


def test_an_empty_scoped_discovery_names_the_scope(account, discovery, caplog):
    """A typo in a team name shows up as an empty scope, not as an error."""
    scope = [DiscoverEntry(team=TEAM, workspaces=[WORKSPACE])]
    discovery([])
    assert cli._resolve_account_docs(
        ACCOUNT, account(discover=scope), cli_discover=False
    ) == ([], True)
    assert (
        f"[{ACCOUNT}] No docs found in scope: team '{TEAM}' workspaces ['{WORKSPACE}']"
        in caplog.text
    )


def test_an_empty_unscoped_discovery_warns_generically(account, discovery, caplog):
    discovery([])
    assert cli._resolve_account_docs(
        ACCOUNT, account(discover=True), cli_discover=False
    ) == ([], True)
    assert f"[{ACCOUNT}] No docs found for this account" in caplog.text
    assert "in scope" not in caplog.text


def test_a_non_empty_discovery_reports_its_count(account, discovery, caplog):
    """An INFO line, so caplog needs the level main() would have set."""
    caplog.set_level(logging.INFO, logger="grist_backup")
    discovery(DISCOVERED)
    cli._resolve_account_docs(ACCOUNT, account(discover=True), cli_discover=False)
    assert f"[{ACCOUNT}] Discovered 1 doc(s)" in caplog.text


def test_discovery_errors_reach_the_caller(account, discovery):
    """main() decides whether one failed account aborts the run."""
    discovery(DiscoveryError("unreachable"))
    with pytest.raises(DiscoveryError):
        cli._resolve_account_docs(ACCOUNT, account(discover=True), cli_discover=False)
