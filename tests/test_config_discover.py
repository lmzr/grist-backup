"""`_parse_discover` -- the densest validation in the project.

Returns False (no discovery), True (everything), or a list of
DiscoverEntry. Entries for the same team are merged, whole-team wins.
"""

import pytest

from grist_backup.config import ConfigError, DiscoverEntry, _parse_discover
from tests.conftest import ACCOUNT, TEAM

OTHER_TEAM = "Globex"


def parse(raw):
    return _parse_discover(raw, ACCOUNT)


# --- accepted forms -------------------------------------------------------


@pytest.mark.parametrize("raw", [None, False])
def test_falsy_means_no_discovery(raw):
    assert parse(raw) is False


def test_true_means_everything():
    assert parse(True) is True


def test_empty_list_stays_an_empty_list():
    """Consigned trap: [] is discovery enabled with an empty scope, not False."""
    assert parse([]) == []


def test_whole_team_entry():
    assert parse([{"team": TEAM}]) == [DiscoverEntry(team=TEAM, workspaces=None)]


def test_scoped_entry():
    assert parse([{"team": TEAM, "workspaces": ["Finance"]}]) == [
        DiscoverEntry(team=TEAM, workspaces=["Finance"])
    ]


def test_null_workspaces_means_whole_team():
    assert parse([{"team": TEAM, "workspaces": None}])[0].workspaces is None


def test_empty_workspaces_list_is_accepted():
    """Consigned trap: an empty list later matches no workspace at all."""
    assert parse([{"team": TEAM, "workspaces": []}])[0].workspaces == []


def test_workspace_list_is_copied():
    original = ["Finance"]
    parsed = parse([{"team": TEAM, "workspaces": original}])
    parsed[0].workspaces.append("HR")
    assert original == ["Finance"]


def test_entry_order_is_preserved():
    result = parse([{"team": OTHER_TEAM}, {"team": TEAM}])
    assert [e.team for e in result] == [OTHER_TEAM, TEAM]


# --- rejected forms -------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "type_name"),
    [("everything", "str"), (1, "int"), (0, "int"), (1.5, "float"), ({}, "dict")],
)
def test_wrong_top_level_type(raw, type_name):
    with pytest.raises(ConfigError) as exc:
        parse(raw)
    assert str(exc.value) == (
        f"Account '{ACCOUNT}' 'discover' must be bool or list of "
        f"{{team, workspaces?}} entries, got {type_name}"
    )


@pytest.mark.parametrize(("entry", "type_name"), [("Acme", "str"), (None, "NoneType")])
def test_entry_must_be_a_table(entry, type_name):
    with pytest.raises(ConfigError) as exc:
        parse([entry])
    assert str(exc.value) == (
        f"Account '{ACCOUNT}' discover[0] must be a table with 'team' "
        f"(and optional 'workspaces'), got {type_name}"
    )


@pytest.mark.parametrize("entry", [{}, {"team": ""}, {"team": 42}, {"team": None}])
def test_team_is_required_and_non_empty(entry):
    with pytest.raises(ConfigError) as exc:
        parse([entry])
    assert str(exc.value) == (
        f"Account '{ACCOUNT}' discover[0] missing required 'team' field "
        "(non-empty string)"
    )


@pytest.mark.parametrize("bad", ["Finance", 42, {"a": 1}])
def test_workspaces_must_be_a_list(bad):
    with pytest.raises(ConfigError) as exc:
        parse([{"team": TEAM, "workspaces": bad}])
    assert str(exc.value) == (
        f"Account '{ACCOUNT}' discover[0].workspaces must be a list of strings"
    )


@pytest.mark.parametrize("bad", ["", 42, None])
def test_workspace_items_must_be_non_empty_strings(bad):
    with pytest.raises(ConfigError) as exc:
        parse([{"team": TEAM, "workspaces": ["Finance", bad]}])
    assert str(exc.value) == (
        f"Account '{ACCOUNT}' discover[0].workspaces[1] must be a non-empty string"
    )


def test_unexpected_keys_are_reported_sorted():
    with pytest.raises(ConfigError) as exc:
        parse([{"team": TEAM, "zzz": 1, "foo": 2}])
    assert str(exc.value) == (
        f"Account '{ACCOUNT}' discover[0] has unexpected keys: ['foo', 'zzz']"
    )


def test_indices_point_at_the_faulty_entry():
    with pytest.raises(ConfigError) as exc:
        parse([{"team": TEAM}, {"team": OTHER_TEAM}, {"nope": 1}])
    assert "discover[2]" in str(exc.value)


def test_workspace_validation_precedes_the_unexpected_key_check():
    with pytest.raises(ConfigError) as exc:
        parse([{"team": TEAM, "workspaces": 42, "extra": 1}])
    assert "must be a list of strings" in str(exc.value)


# --- deduplication --------------------------------------------------------


def test_scoped_entries_of_one_team_are_merged():
    result = parse(
        [
            {"team": TEAM, "workspaces": ["Finance"]},
            {"team": TEAM, "workspaces": ["HR"]},
        ]
    )
    assert result == [DiscoverEntry(team=TEAM, workspaces=["Finance", "HR"])]


def test_merge_drops_duplicate_workspaces_and_keeps_order():
    result = parse(
        [
            {"team": TEAM, "workspaces": ["Finance", "HR"]},
            {"team": TEAM, "workspaces": ["HR", "Legal"]},
        ]
    )
    assert result[0].workspaces == ["Finance", "HR", "Legal"]


def test_whole_team_after_scoped_wins_and_logs(caplog):
    caplog.set_level("INFO", logger="grist_backup.config")
    result = parse([{"team": TEAM, "workspaces": ["Finance"]}, {"team": TEAM}])
    assert result == [DiscoverEntry(team=TEAM, workspaces=None)]
    assert "already covered as whole team" in caplog.text


def test_whole_team_before_scoped_wins():
    result = parse([{"team": TEAM}, {"team": TEAM, "workspaces": ["Finance"]}])
    assert result == [DiscoverEntry(team=TEAM, workspaces=None)]


def test_whole_team_before_scoped_also_logs(caplog):
    caplog.set_level("INFO", logger="grist_backup.config")
    parse([{"team": TEAM}, {"team": TEAM, "workspaces": ["Finance"]}])
    assert "already covered as whole team" in caplog.text


def test_two_whole_team_entries_log_nothing(caplog):
    """Nothing is dropped when neither entry is workspace-scoped."""
    caplog.set_level("INFO", logger="grist_backup.config")
    assert parse([{"team": TEAM}, {"team": TEAM}]) == [
        DiscoverEntry(team=TEAM, workspaces=None)
    ]
    assert "already covered as whole team" not in caplog.text
