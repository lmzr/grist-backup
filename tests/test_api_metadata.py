"""`fetch_doc_metadata` and `_get_json`.

The two functions sit on opposite error contracts: fetch_doc_metadata
swallows every failure and returns an empty DocMetadata, while _get_json
turns each one into a DiscoveryError.
"""

import http.client
import json
import urllib.error

import pytest

from grist_backup.api import (
    METADATA_TIMEOUT,
    DiscoveryError,
    DocMetadata,
    _get_json,
    fetch_doc_metadata,
)
from tests.conftest import (
    API_KEY,
    DOC_ID,
    DOC_NAME,
    SERVER,
    TEAM,
    WORKSPACE,
    FakeResponse,
    json_response,
    url_error,
)


class Truncated(FakeResponse):
    """A response that dies mid-body, as a dropped connection leaves it."""

    def read(self, size=-1):
        raise http.client.IncompleteRead(b'{"na')


FULL_PAYLOAD = {
    "name": DOC_NAME,
    "workspace": {"name": WORKSPACE, "org": {"name": TEAM}},
}


# --- fetch_doc_metadata ---------------------------------------------------


def test_metadata_nominal(fake_urlopen):
    fake_urlopen(json_response(FULL_PAYLOAD))
    meta = fetch_doc_metadata(SERVER, API_KEY, DOC_ID)
    assert meta == DocMetadata(name=DOC_NAME, workspace_name=WORKSPACE, team_name=TEAM)


def test_metadata_request_shape(fake_urlopen):
    calls = fake_urlopen(json_response(FULL_PAYLOAD))
    fetch_doc_metadata(SERVER, API_KEY, DOC_ID)
    assert len(calls) == 1
    assert calls[0].url == f"{SERVER}/api/docs/{DOC_ID}"
    assert calls[0].authorization == f"Bearer {API_KEY}"
    assert calls[0].timeout == METADATA_TIMEOUT


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, DocMetadata()),
        ({"name": DOC_NAME}, DocMetadata(name=DOC_NAME)),
        ({"workspace": None}, DocMetadata()),
        ({"workspace": {}}, DocMetadata()),
        ({"workspace": {"name": WORKSPACE}}, DocMetadata(workspace_name=WORKSPACE)),
        ({"workspace": {"org": None}}, DocMetadata()),
        ({"workspace": {"org": {}}}, DocMetadata()),
    ],
)
def test_metadata_missing_pieces_degrade_to_none(fake_urlopen, payload, expected):
    fake_urlopen(json_response(payload))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == expected


def test_metadata_non_200_returns_empty(fake_urlopen, caplog):
    fake_urlopen(json_response(FULL_PAYLOAD, status=204))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()
    assert "returned HTTP 204" in caplog.text


def test_metadata_http_error_returns_empty(fake_urlopen, caplog, http_error):
    fake_urlopen(http_error(code=403))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()
    assert "failed: HTTP 403" in caplog.text


def test_metadata_url_error_returns_empty(fake_urlopen, caplog):
    fake_urlopen(url_error("no route to host"))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()
    assert "no route to host" in caplog.text


def test_metadata_invalid_json_returns_empty(fake_urlopen, caplog):
    fake_urlopen(FakeResponse(b"{not json"))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()
    assert "invalid JSON" in caplog.text


def test_metadata_does_not_validate_field_types(fake_urlopen):
    """No type checking: whatever the API sends comes straight through."""
    fake_urlopen(json_response({"name": 123}))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID).name == 123


@pytest.mark.parametrize("payload", ['"oops"', "[1, 2]", "42", "null"])
def test_metadata_never_raises_on_non_object_json(fake_urlopen, payload):
    fake_urlopen(FakeResponse(payload.encode()))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()


def test_metadata_never_raises_on_scalar_workspace(fake_urlopen):
    fake_urlopen(json_response({"workspace": WORKSPACE}))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()


def test_metadata_never_raises_on_timeout(fake_urlopen):
    """A slow server is the realistic trigger, not a malformed payload."""
    fake_urlopen(TimeoutError("timed out"))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()


def test_metadata_never_raises_on_truncated_body(fake_urlopen):
    """A truncated response raises IncompleteRead, not even an OSError."""
    fake_urlopen(Truncated())
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()


def test_metadata_never_raises_on_non_utf8_body(fake_urlopen):
    fake_urlopen(FakeResponse(b'\xff{"name": "Budget"}'))
    assert fetch_doc_metadata(SERVER, API_KEY, DOC_ID) == DocMetadata()


# --- _get_json ------------------------------------------------------------


def test_get_json_returns_decoded_payload(fake_urlopen):
    fake_urlopen(json_response([{"id": 1}]))
    assert _get_json(SERVER, API_KEY, "/api/orgs") == [{"id": 1}]


def test_get_json_request_shape(fake_urlopen):
    calls = fake_urlopen(json_response([]))
    _get_json(SERVER, API_KEY, "/api/orgs")
    assert calls[0].url == f"{SERVER}/api/orgs"
    assert calls[0].authorization == f"Bearer {API_KEY}"
    assert calls[0].timeout == METADATA_TIMEOUT


def test_get_json_non_200_raises(fake_urlopen):
    fake_urlopen(json_response([], status=204))
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value) == f"HTTP 204 from {SERVER}/api/orgs"


def test_get_json_http_error_includes_body(fake_urlopen, http_error):
    fake_urlopen(http_error(code=401, body=b'{"error":"invalid API key"}'))
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value) == (
        f'HTTP 401 from {SERVER}/api/orgs: {{"error":"invalid API key"}}'
    )
    assert isinstance(exc.value.__cause__, urllib.error.HTTPError)


def test_get_json_truncates_the_error_body(fake_urlopen, http_error):
    """Only the first 512 bytes of the body make it into the message."""
    fake_urlopen(http_error(code=500, body=b"Z" * 1000))
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value).count("Z") == 512


def test_get_json_url_error_raises(fake_urlopen):
    fake_urlopen(url_error("timed out"))
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value) == f"Connection error for {SERVER}/api/orgs: timed out"
    assert isinstance(exc.value.__cause__, urllib.error.URLError)


def test_get_json_invalid_json_raises(fake_urlopen):
    fake_urlopen(FakeResponse(b"<html>nope</html>"))
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value).startswith(f"Invalid JSON from {SERVER}/api/orgs:")
    assert isinstance(exc.value.__cause__, json.JSONDecodeError)


def test_get_json_timeout_raises(fake_urlopen):
    """A read timeout is an OSError but not a URLError; the contract holds."""
    fake_urlopen(TimeoutError("timed out"))
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value) == f"Connection error for {SERVER}/api/orgs: timed out"
    assert isinstance(exc.value.__cause__, TimeoutError)


def test_get_json_non_utf8_body_raises(fake_urlopen):
    fake_urlopen(FakeResponse(b'\xff[{"id": 1}]'))
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value).startswith(f"Invalid JSON from {SERVER}/api/orgs:")
    assert isinstance(exc.value.__cause__, UnicodeDecodeError)


def test_get_json_truncated_body_raises(fake_urlopen):
    fake_urlopen(Truncated())
    with pytest.raises(DiscoveryError) as exc:
        _get_json(SERVER, API_KEY, "/api/orgs")
    assert str(exc.value).startswith(f"Connection error for {SERVER}/api/orgs:")
    assert isinstance(exc.value.__cause__, http.client.IncompleteRead)
