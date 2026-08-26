"""Shared fixtures.

All fixtures use fictional accounts, document ids and paths only.

Patching note: cli.py imports the API functions by name
(`from grist_backup.api import download_document, ...`), so doubles must
replace them in the `grist_backup.cli` namespace -- patching
`grist_backup.api.download_document` would leave the real network code in
place behind the already-bound name. Tests that exercise api.py itself go
one level lower and replace `urllib.request.urlopen`; see `fake_urlopen`.
"""

import email.message
import io
import json
import socket
import urllib.error
import urllib.request

import pytest

from grist_backup import cli

ACCOUNT = "myaccount"
DOC_ID = "aBcDeF1234567890"
DOC_NAME = "Budget"
TEAM = "Acme"
WORKSPACE = "Finance"
API_KEY = "test-api-key"
SERVER = "https://grist.example.com"


@pytest.fixture
def backup_dir(tmp_path):
    """An empty backup directory, never created on disk beforehand."""
    return tmp_path / "backups"


@pytest.fixture
def config_file(tmp_path, backup_dir):
    """Write a minimal config file and return its path."""

    def _write(body: str = "", *, subdirs: str = "[]") -> str:
        """Flat layout by default: no metadata lookup needed."""
        path = tmp_path / "config.toml"
        default_body = f"""
[accounts.{ACCOUNT}]
api_key = "{API_KEY}"
server = "{SERVER}"

[[accounts.{ACCOUNT}.docs]]
id = "{DOC_ID}"
name = "{DOC_NAME}"
"""
        path.write_text(
            f'backup_dir = "{backup_dir}"\nsubdirs = {subdirs}\n'
            + (body or default_body),
            encoding="utf-8",
        )
        path.chmod(0o600)
        return str(path)

    return _write


@pytest.fixture
def no_network(monkeypatch):
    """Make every API call an error unless a test opts in explicitly.

    Guarantees that a passing test never reached the network, and that
    dry-run tests prove `download_document` was not called.
    """

    def forbidden(name):
        def _raise(*args, **kwargs):
            raise AssertionError(f"{name} must not be called")

        return _raise

    for name in ("download_document", "fetch_account_docs", "fetch_doc_metadata"):
        monkeypatch.setattr(cli, name, forbidden(name))


# --------------------------------------------------------------------------
# HTTP doubles, for tests that exercise api.py directly
# --------------------------------------------------------------------------


class FakeResponse:
    """Stand-in for the object urlopen returns.

    api.py calls `.read()` bare (metadata, discovery) and `.read(n)`
    (error bodies, download chunks), so both forms must work.
    """

    def __init__(self, body: bytes = b"", status: int = 200):
        self.status = status
        self._buf = io.BytesIO(body)

    def read(self, size=-1):
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class Call:
    """One recorded urlopen invocation."""

    def __init__(self, url, authorization, timeout):
        self.url = url
        self.authorization = authorization
        self.timeout = timeout

    @property
    def path(self):
        """The URL with the server prefix stripped, for concise asserts."""
        return self.url.removeprefix(SERVER)

    def __repr__(self):
        return f"Call({self.url!r}, timeout={self.timeout!r})"


def json_response(payload, status: int = 200) -> FakeResponse:
    return FakeResponse(json.dumps(payload).encode(), status=status)


@pytest.fixture
def http_error():
    """Build HTTPErrors with a readable body -- api.py calls exc.read(512).

    A fixture rather than a plain helper because HTTPError inherits from
    addinfourl, itself a tempfile wrapper: left to the garbage collector
    it emits a ResourceWarning in the middle of some unrelated test.
    """
    made = []

    def _make(code: int = 500, body: bytes = b"boom", url: str = SERVER):
        exc = urllib.error.HTTPError(
            url, code, "error", email.message.Message(), io.BytesIO(body)
        )
        made.append(exc)
        return exc

    yield _make
    for exc in made:
        exc.close()


def url_error(reason: str = "unreachable"):
    return urllib.error.URLError(reason)


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    """Fail loudly on any unstubbed network access, for the whole suite.

    Blocking urlopen alone would leave build_opener, http.client and raw
    sockets free to reach out, so the socket layer is closed too.
    """

    def _blocked(*args, **kwargs):
        raise AssertionError("network access attempted without a stub in place")

    monkeypatch.setattr(urllib.request, "urlopen", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


@pytest.fixture
def fake_urlopen(monkeypatch):
    """Install a urlopen double; returns the list of recorded calls.

    `responder` is either a ready response/exception, or a callable taking
    the Request and returning one. Returning an exception raises it, which
    is how HTTPError and URLError paths get exercised.
    """

    def install(responder):
        calls = []

        def _urlopen(request, timeout=None):
            calls.append(
                Call(
                    url=request.full_url,
                    authorization=request.get_header("Authorization"),
                    timeout=timeout,
                )
            )
            result = responder(request) if callable(responder) else responder
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(urllib.request, "urlopen", _urlopen)
        return calls

    return install


@pytest.fixture
def route(fake_urlopen):
    """Install a urlopen double routing on URL path; returns the calls list.

    Unmapped paths fail the test rather than returning something plausible.
    A FakeResponse value is single-use (its buffer is consumed); map a
    callable instead if the same path must answer twice.
    """

    def install(mapping):
        def _responder(request):
            path = request.full_url.removeprefix(SERVER).split("?")[0]
            if path not in mapping:
                raise AssertionError(f"unexpected request path: {path}")
            value = mapping[path]
            return value(request) if callable(value) else value

        return fake_urlopen(_responder)

    return install
