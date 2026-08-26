"""`get_account_config` -- extracting and validating one account."""

import pytest

from grist_backup.config import AccountConfig, ConfigError, DocRef, get_account_config
from tests.conftest import ACCOUNT, API_KEY, DOC_ID, DOC_NAME, SERVER


def config_with(**account_fields):
    base = {"api_key": API_KEY, "server": SERVER}
    base.update(account_fields)
    return {"accounts": {ACCOUNT: base}}


def get(**account_fields):
    return get_account_config(config_with(**account_fields), ACCOUNT)


# --- nominal --------------------------------------------------------------


def test_minimal_account():
    assert get() == AccountConfig(
        api_key=API_KEY, server=SERVER, docs=[], discover=False
    )


def test_docs_are_parsed_in_order():
    account = get(docs=[{"id": DOC_ID, "name": DOC_NAME}, {"id": "zZzZ0987654321"}])
    assert account.docs == [
        DocRef(id=DOC_ID, name=DOC_NAME),
        DocRef(id="zZzZ0987654321", name=None),
    ]


def test_empty_doc_name_is_accepted():
    assert get(docs=[{"id": DOC_ID, "name": ""}]).docs[0].name == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://x.example.com", "https://x.example.com"),
        ("https://x.example.com/", "https://x.example.com"),
        ("https://x.example.com///", "https://x.example.com"),
    ],
)
def test_trailing_slashes_are_stripped(raw, expected):
    assert get(server=raw).server == expected


def test_lone_slash_server_becomes_empty():
    """Consigned: '/' passes validation and strips down to nothing."""
    assert get(server="/").server == ""


def test_no_url_scheme_validation():
    """Consigned: any non-empty string is accepted as a server."""
    assert get(server="not a url").server == "not a url"


# --- error messages -------------------------------------------------------


@pytest.mark.parametrize("accounts", [None, "text", [], 42])
def test_missing_accounts_section(accounts):
    config = {} if accounts is None else {"accounts": accounts}
    with pytest.raises(ConfigError) as exc:
        get_account_config(config, ACCOUNT)
    assert str(exc.value) == "Config missing [accounts] section"


def test_unknown_account_lists_the_available_ones():
    config = {"accounts": {"one": {}, "two": {}}}
    with pytest.raises(ConfigError) as exc:
        get_account_config(config, "ghost")
    assert str(exc.value) == (
        "Account 'ghost' not found in config. Available: one, two"
    )


def test_unknown_account_with_no_account_defined():
    with pytest.raises(ConfigError) as exc:
        get_account_config({"accounts": {}}, "ghost")
    assert str(exc.value) == "Account 'ghost' not found in config. Available: "


@pytest.mark.parametrize("value", [None, "", 0, False, 123, ["k"]])
def test_bad_api_key(value):
    fields = {} if value is None else {"api_key": value}
    config = {"accounts": {ACCOUNT: {"server": SERVER, **fields}}}
    with pytest.raises(ConfigError) as exc:
        get_account_config(config, ACCOUNT)
    assert str(exc.value) == f"Account '{ACCOUNT}' missing required 'api_key' field"


@pytest.mark.parametrize("value", [None, "", 0, False, 123, ["s"]])
def test_bad_server(value):
    fields = {} if value is None else {"server": value}
    config = {"accounts": {ACCOUNT: {"api_key": API_KEY, **fields}}}
    with pytest.raises(ConfigError) as exc:
        get_account_config(config, ACCOUNT)
    assert str(exc.value) == f"Account '{ACCOUNT}' missing required 'server' field"


@pytest.mark.parametrize("bad_doc", [{}, {"id": ""}, {"id": 42}, {"name": DOC_NAME}])
def test_doc_without_usable_id(bad_doc):
    with pytest.raises(ConfigError) as exc:
        get(docs=[bad_doc])
    assert str(exc.value) == f"Account '{ACCOUNT}' docs[0] missing required 'id' field"


def test_doc_error_reports_the_index():
    with pytest.raises(ConfigError) as exc:
        get(docs=[{"id": DOC_ID}, {"id": DOC_ID}, {}])
    assert "docs[2]" in str(exc.value)


@pytest.mark.parametrize("bad_name", [42, ["a"], {"a": 1}])
def test_doc_name_must_be_a_string(bad_name):
    with pytest.raises(ConfigError) as exc:
        get(docs=[{"id": DOC_ID, "name": bad_name}])
    assert str(exc.value) == f"Account '{ACCOUNT}' docs[0] 'name' must be a string"


def test_unexpected_account_keys_are_ignored():
    """Consigned: no strictness at account level, unlike discover entries."""
    assert get(unknown_key="whatever").api_key == API_KEY


def test_duplicate_doc_ids_are_accepted():
    """Consigned: the same document may be listed twice."""
    assert len(get(docs=[{"id": DOC_ID}, {"id": DOC_ID}]).docs) == 2


@pytest.mark.xfail(
    strict=True,
    reason="an account that is not a table reaches entry.get() and "
    "raises AttributeError instead of ConfigError (config.py:126)",
)
def test_non_table_account_raises_config_error():
    with pytest.raises(ConfigError):
        get_account_config({"accounts": {ACCOUNT: "not a table"}}, ACCOUNT)


@pytest.mark.xfail(
    strict=True,
    reason="a non-list 'docs' is iterated blindly (config.py:140-141)",
)
@pytest.mark.parametrize("docs", ["text", {"id": DOC_ID}, 42])
def test_non_list_docs_raises_config_error(docs):
    with pytest.raises(ConfigError):
        get(docs=docs)
