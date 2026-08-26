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


def orgs(*entries):
    """A /api/orgs payload."""
    return json_response(list(entries))


def workspaces(*entries):
    """A /api/orgs/{id}/workspaces payload -- same shape, different endpoint."""
    return json_response(list(entries))


def ws(name, *docs):
    return {"name": name, "docs": list(docs)}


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


# --- silent skips ---------------------------------------------------------


def test_org_without_id_is_skipped(route):
    calls = route({ORGS: orgs({"name": TEAM})})
    assert fetch_account_docs(SERVER, API_KEY) == []
    assert [c.path for c in calls] == [ORGS]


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


@pytest.mark.xfail(
    strict=True,
    reason="'docs': null yields None, since the {} default only covers a "
    "missing key -- iterating it raises TypeError (api.py:170)",
)
def test_null_docs_is_treated_as_empty(route):
    route(one_team({"name": WORKSPACE, "docs": None}))
    assert fetch_account_docs(SERVER, API_KEY) == []


@pytest.mark.xfail(
    strict=True,
    reason="the isinstance(list) guards only check the container; a "
    "non-object element raises AttributeError instead of DiscoveryError",
)
@pytest.mark.parametrize("payload", [["Acme"], [None], [42]])
def test_non_object_org_raises_discovery_error(route, payload):
    route({ORGS: json_response(payload)})
    with pytest.raises(DiscoveryError):
        fetch_account_docs(SERVER, API_KEY)


@pytest.mark.xfail(
    strict=True,
    reason="same gap one level down, for workspace and document entries",
)
def test_non_object_workspace_raises_discovery_error(route):
    route(
        {
            ORGS: orgs({"id": 1, "name": TEAM}),
            "/api/orgs/1/workspaces": json_response(["Finance"]),
        }
    )
    with pytest.raises(DiscoveryError):
        fetch_account_docs(SERVER, API_KEY)
