"""`fetch_account_docs` -- listing documents through the Grist API.

Two HTTP endpoints are involved: /api/orgs, then /api/orgs/{id}/workspaces
for each retained org. The scope filter is applied between the two, so a
narrow scope must not trigger the second call at all.
"""

import pytest

from grist_backup.api import DiscoveryError, DocMetadata, fetch_account_docs
from grist_backup.config import DiscoverEntry, DocRef
from tests.conftest import (
    API_KEY,
    DOC_ID,
    DOC_NAME,
    SERVER,
    TEAM,
    WORKSPACE,
    json_response,
    url_error,
)

ORGS = "/api/orgs"
OTHER_TEAM = "Globex"
OTHER_WS = "Research"
OTHER_DOC_ID = "zZzZ0987654321"
SUPPORT_WS = "Examples & Templates"


def orgs(*entries):
    """A /api/orgs payload."""
    return json_response(list(entries))


def workspaces(*entries):
    """A /api/orgs/{id}/workspaces payload -- same shape, different endpoint."""
    return json_response(list(entries))


def ws(name, *docs, support=False):
    """A workspace entry -- the API always reports isSupportWorkspace."""
    return {"name": name, "docs": list(docs), "isSupportWorkspace": support}


def doc(doc_id=DOC_ID, name=DOC_NAME):
    return {"id": doc_id, "name": name}


def one_team(*ws_entries):
    """Route map for a single team (org id 1) holding the given workspaces."""
    return {
        ORGS: orgs({"id": 1, "name": TEAM}),
        "/api/orgs/1/workspaces": workspaces(*ws_entries),
    }


@pytest.fixture
def two_teams(route):
    """Acme/Finance with one doc, Globex/Research with another."""
    return route(
        {
            ORGS: orgs({"id": 1, "name": TEAM}, {"id": 2, "name": OTHER_TEAM}),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
            "/api/orgs/2/workspaces": workspaces(
                ws(OTHER_WS, doc(OTHER_DOC_ID, "Invoices"))
            ),
        }
    )


# --- nominal --------------------------------------------------------------


def test_returns_docref_and_metadata_pairs(route):
    route(one_team(ws(WORKSPACE, doc())))
    result = fetch_account_docs(SERVER, API_KEY)
    assert result == [
        (
            DocRef(id=DOC_ID, name=None),
            DocMetadata(name=DOC_NAME, workspace_name=WORKSPACE, team_name=TEAM),
        )
    ]


def test_doc_name_goes_to_metadata_not_to_docref(route):
    """DocRef.name is reserved for the user's config override."""
    route(one_team(ws(WORKSPACE, doc())))
    docref, meta = fetch_account_docs(SERVER, API_KEY)[0]
    assert docref.name is None
    assert meta.name == DOC_NAME


def test_no_scope_returns_every_team(two_teams):
    result = fetch_account_docs(SERVER, API_KEY)
    assert [m.team_name for _, m in result] == [TEAM, OTHER_TEAM]


def test_org_without_name_yields_none_team(route):
    route(
        {
            ORGS: orgs({"id": 1}),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
        }
    )
    assert fetch_account_docs(SERVER, API_KEY)[0][1].team_name is None


def test_empty_result_is_not_an_error(route):
    route({ORGS: orgs()})
    assert fetch_account_docs(SERVER, API_KEY) == []


# --- scope filtering ------------------------------------------------------


def test_scope_on_team(two_teams):
    result = fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM)])
    assert [m.team_name for _, m in result] == [TEAM]


def test_scope_skips_the_workspaces_call_of_filtered_teams(two_teams):
    fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM)])
    assert [c.path for c in two_teams] == [ORGS, "/api/orgs/1/workspaces"]


def test_scope_on_workspace(route):
    route(one_team(ws(WORKSPACE, doc()), ws("HR", doc(OTHER_DOC_ID, "Payroll"))))
    result = fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM, [WORKSPACE])])
    assert [m.workspace_name for _, m in result] == [WORKSPACE]


def test_scope_on_several_workspaces_follows_api_order(route):
    route(one_team(ws("HR", doc(OTHER_DOC_ID, "Payroll")), ws(WORKSPACE, doc())))
    scope = [DiscoverEntry(TEAM, ["HR", WORKSPACE])]
    result = fetch_account_docs(SERVER, API_KEY, scope)
    assert [m.workspace_name for _, m in result] == ["HR", WORKSPACE]


def test_unknown_team_returns_nothing(two_teams):
    assert fetch_account_docs(SERVER, API_KEY, [DiscoverEntry("Nowhere")]) == []


def test_team_filter_is_case_sensitive(two_teams):
    assert fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM.lower())]) == []


def test_empty_workspace_list_selects_nothing(two_teams):
    """Documented trap: workspaces = [] means "none", not "all"."""
    assert fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM, [])]) == []


def test_empty_scope_selects_nothing_and_calls_no_workspace(two_teams):
    """Documented trap: discover = [] backs up zero document, silently."""
    assert fetch_account_docs(SERVER, API_KEY, []) == []
    assert [c.path for c in two_teams] == [ORGS]


def test_duplicate_org_names_both_match(route):
    route(
        {
            ORGS: orgs({"id": 1, "name": TEAM}, {"id": 2, "name": TEAM}),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
            "/api/orgs/2/workspaces": workspaces(ws(OTHER_WS, doc(OTHER_DOC_ID))),
        }
    )
    assert len(fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM)])) == 2


# --- support workspaces ---------------------------------------------------


def test_support_workspace_is_skipped(route):
    """Grist shares read-only sample docs the web UI hides; so do we."""
    route(one_team(ws(SUPPORT_WS, doc(), support=True)))
    assert fetch_account_docs(SERVER, API_KEY) == []


def test_support_workspace_does_not_hide_its_siblings(route):
    route(
        one_team(
            ws(SUPPORT_WS, doc(OTHER_DOC_ID), support=True),
            ws(WORKSPACE, doc()),
        )
    )
    result = fetch_account_docs(SERVER, API_KEY)
    assert [r.id for r, _ in result] == [DOC_ID]


def test_support_workspace_named_in_scope_is_still_skipped(route):
    """The skip happens before the scope filter, so it cannot be opted into."""
    route(one_team(ws(SUPPORT_WS, doc(), support=True)))
    scope = [DiscoverEntry(TEAM, [SUPPORT_WS])]
    assert fetch_account_docs(SERVER, API_KEY, scope) == []


def test_support_workspace_named_in_scope_warns(route, caplog):
    """Asked for by name and dropped anyway -- that must not be silent."""
    route(one_team(ws(SUPPORT_WS, doc(), support=True)))
    fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM, [SUPPORT_WS])])
    assert "support workspace" in caplog.text
    assert caplog.records[0].levelname == "WARNING"


def test_unscoped_support_skip_stays_quiet(route, caplog):
    route(one_team(ws(SUPPORT_WS, doc(), support=True)))
    fetch_account_docs(SERVER, API_KEY)
    assert caplog.text == ""


# --- homonym teams --------------------------------------------------------


def test_homonym_teams_are_suffixed_with_their_domain(route):
    route(
        {
            ORGS: orgs(
                {"id": 1, "name": TEAM, "domain": "acme-eu"},
                {"id": 2, "name": TEAM, "domain": "acme-us"},
            ),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
            "/api/orgs/2/workspaces": workspaces(ws(OTHER_WS, doc(OTHER_DOC_ID))),
        }
    )
    result = fetch_account_docs(SERVER, API_KEY)
    assert [m.team_name for _, m in result] == [
        f"{TEAM} (acme-eu)",
        f"{TEAM} (acme-us)",
    ]


@pytest.mark.parametrize("no_domain", [{}, {"domain": None}, {"domain": ""}])
def test_homonym_teams_without_domain_fall_back_to_the_org_id(route, no_domain):
    route(
        {
            ORGS: orgs(
                {"id": 1, "name": TEAM, **no_domain},
                {"id": 2, "name": TEAM, **no_domain},
            ),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
            "/api/orgs/2/workspaces": workspaces(ws(OTHER_WS, doc(OTHER_DOC_ID))),
        }
    )
    result = fetch_account_docs(SERVER, API_KEY)
    assert [m.team_name for _, m in result] == [f"{TEAM} (1)", f"{TEAM} (2)"]


def test_support_only_homonym_leaves_the_real_team_alone(route):
    """The real case: a user's "Personal" org and Grist's support one."""
    route(
        {
            ORGS: orgs(
                {"id": 1, "name": TEAM, "domain": "docs-1"},
                {"id": 2, "name": TEAM, "domain": "docs-26"},
            ),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
            "/api/orgs/2/workspaces": workspaces(
                ws(SUPPORT_WS, doc(OTHER_DOC_ID), support=True)
            ),
        }
    )
    result = fetch_account_docs(SERVER, API_KEY)
    assert [(r.id, m.team_name) for r, m in result] == [(DOC_ID, TEAM)]


@pytest.mark.parametrize("bad_name", [["a"], {"b": 1}])
def test_unhashable_team_name_does_not_raise(route, bad_name):
    """A malformed name must not blow up the homonym counter."""
    route(
        {
            ORGS: orgs({"id": 1, "name": bad_name}),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
        }
    )
    result = fetch_account_docs(SERVER, API_KEY)
    assert [m.team_name for _, m in result] == [bad_name]


def test_team_without_any_doc_leaves_its_homonym_alone(route):
    """Only teams that contribute a document take part in a collision."""
    route(
        {
            ORGS: orgs(
                {"id": 1, "name": TEAM, "domain": "acme-eu"},
                {"id": 2, "name": TEAM, "domain": "acme-us"},
            ),
            "/api/orgs/1/workspaces": workspaces(ws(WORKSPACE, doc())),
            "/api/orgs/2/workspaces": workspaces(ws(OTHER_WS)),
        }
    )
    result = fetch_account_docs(SERVER, API_KEY)
    assert [m.team_name for _, m in result] == [TEAM]


# --- silent skips ---------------------------------------------------------


def test_org_without_id_is_skipped(route):
    calls = route({ORGS: orgs({"name": TEAM})})
    assert fetch_account_docs(SERVER, API_KEY) == []
    assert [c.path for c in calls] == [ORGS]


@pytest.mark.parametrize("bad_name", [["a"], {"b": 1}])
def test_scoped_unhashable_team_name_matches_nothing(route, bad_name):
    """A scope entry is always a string, so a malformed name matches none of
    them -- rather than making the lookup raise TypeError."""
    calls = route({ORGS: orgs({"id": 1, "name": bad_name})})
    assert fetch_account_docs(SERVER, API_KEY, [DiscoverEntry(TEAM)]) == []
    assert [c.path for c in calls] == [ORGS]


@pytest.mark.parametrize("bad_name", [["a"], {"b": 1}])
def test_scoped_unhashable_workspace_name_matches_nothing(route, bad_name):
    route(one_team(ws(bad_name, doc())))
    scope = [DiscoverEntry(TEAM, [WORKSPACE])]
    assert fetch_account_docs(SERVER, API_KEY, scope) == []


@pytest.mark.parametrize("bad_id", [None, "", 0])
def test_doc_without_usable_id_is_skipped(route, bad_id):
    route(one_team(ws(WORKSPACE, {"id": bad_id, "name": DOC_NAME}, doc())))
    result = fetch_account_docs(SERVER, API_KEY)
    assert [r.id for r, _ in result] == [DOC_ID]


def test_workspace_without_docs_key_is_fine(route):
    route(one_team({"name": WORKSPACE}))
    assert fetch_account_docs(SERVER, API_KEY) == []


# --- error paths ----------------------------------------------------------


@pytest.mark.parametrize("payload", [{"orgs": []}, "text", 42, None])
def test_orgs_not_a_list_raises(route, payload):
    route({ORGS: json_response(payload)})
    with pytest.raises(DiscoveryError) as exc:
        fetch_account_docs(SERVER, API_KEY)
    assert str(exc.value) == "Unexpected response shape from /api/orgs: not a list"


def test_workspaces_not_a_list_raises(route):
    route(
        {
            ORGS: orgs({"id": 1, "name": TEAM}),
            "/api/orgs/1/workspaces": json_response({"nope": True}),
        }
    )
    with pytest.raises(DiscoveryError) as exc:
        fetch_account_docs(SERVER, API_KEY)
    assert str(exc.value) == (
        "Unexpected response shape from /api/orgs/1/workspaces: not a list"
    )


def test_http_error_propagates_as_discovery_error(route, http_error):
    route({ORGS: http_error(code=401, body=b"invalid API key")})
    with pytest.raises(DiscoveryError, match="HTTP 401"):
        fetch_account_docs(SERVER, API_KEY)


def test_connection_error_propagates_as_discovery_error(route):
    route({ORGS: url_error("timed out")})
    with pytest.raises(DiscoveryError, match="Connection error"):
        fetch_account_docs(SERVER, API_KEY)


def test_null_docs_is_treated_as_empty(route):
    route(one_team({"name": WORKSPACE, "docs": None}))
    assert fetch_account_docs(SERVER, API_KEY) == []


@pytest.mark.parametrize("payload", [["Acme"], [None], [42]])
def test_non_object_org_raises_discovery_error(route, payload):
    route({ORGS: json_response(payload)})
    with pytest.raises(DiscoveryError):
        fetch_account_docs(SERVER, API_KEY)


def test_non_object_workspace_raises_discovery_error(route):
    route(
        {
            ORGS: orgs({"id": 1, "name": TEAM}),
            "/api/orgs/1/workspaces": json_response(["Finance"]),
        }
    )
    with pytest.raises(DiscoveryError):
        fetch_account_docs(SERVER, API_KEY)


def test_non_list_docs_raises_discovery_error(route):
    route(one_team({"name": WORKSPACE, "docs": "Budget"}))
    with pytest.raises(DiscoveryError):
        fetch_account_docs(SERVER, API_KEY)


def test_non_object_doc_raises_discovery_error(route):
    """A well-formed docs list whose elements are not objects -- the case
    the non-list guard above cannot reach."""
    route(one_team(ws(WORKSPACE, 42)))
    with pytest.raises(DiscoveryError):
        fetch_account_docs(SERVER, API_KEY)


def test_unhashable_org_id_raises_discovery_error(route):
    route({ORGS: json_response([{"id": [1], "name": TEAM}])})
    with pytest.raises(DiscoveryError):
        fetch_account_docs(SERVER, API_KEY)
