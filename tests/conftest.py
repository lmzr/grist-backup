"""Shared fixtures.

All fixtures use fictional accounts, document ids and paths only.

Patching note: cli.py imports the API functions by name
(`from grist_backup.api import download_document, ...`), so doubles must
replace them in the `grist_backup.cli` namespace -- patching
`grist_backup.api.download_document` would leave the real network code in
place behind the already-bound name.
"""

import pytest

from grist_backup import cli

ACCOUNT = "myaccount"
DOC_ID = "aBcDeF1234567890"
DOC_NAME = "Budget"
TEAM = "Acme"
WORKSPACE = "Finance"
API_KEY = "test-api-key"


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
server = "https://grist.example.com"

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
