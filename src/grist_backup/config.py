"""Config file discovery, parsing, and validation."""

import logging
import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

CONFIG_FILENAMES = [
    Path("grist-backup.toml"),
    Path.home() / ".config" / "grist-backup" / "config.toml",
    Path.home() / ".grist-backup.toml",
]


class ConfigError(Exception):
    """Raised when the config file is missing, malformed, or incomplete."""


VALID_SUBDIRS = ("account", "team", "workspace")
DEFAULT_SUBDIRS = ("team",)


@dataclass
class DocRef:
    """Reference to a single Grist document.

    `name` is an optional user override — when None, the document name is
    fetched from the Grist API (or falls back to the id).
    """

    id: str
    name: str | None = None


@dataclass
class AccountConfig:
    """Configuration for a named Grist account (API key + server + docs)."""

    api_key: str
    server: str
    docs: list[DocRef] = field(default_factory=list)


def find_config(override: str | None = None) -> Path:
    """Find the config file, checking override path then default locations."""
    if override is not None:
        path = Path(override).expanduser()
        if not path.is_file():
            msg = f"Config file not found: {path}"
            raise ConfigError(msg)
        return path

    for candidate in CONFIG_FILENAMES:
        resolved = candidate.expanduser().resolve()
        if resolved.is_file():
            return resolved

    searched = ", ".join(str(p) for p in CONFIG_FILENAMES)
    msg = f"No config file found. Searched: {searched}"
    raise ConfigError(msg)


def _check_permissions(path: Path) -> None:
    """Warn if the config file is readable by group or others."""
    try:
        mode = path.stat().st_mode
        if mode & (stat.S_IRGRP | stat.S_IROTH):
            logger.warning(
                "Config file %s is readable by group/others. Consider: chmod 600 %s",
                path,
                path,
            )
    except OSError:
        pass


def load_config(path: Path) -> dict:
    """Read and parse the TOML config file."""
    _check_permissions(path)
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        msg = f"Invalid TOML in {path}: {exc}"
        raise ConfigError(msg) from exc


def get_account_config(config: dict, account_name: str) -> AccountConfig:
    """Extract and validate a named account's configuration."""
    accounts = config.get("accounts")
    if not isinstance(accounts, dict):
        msg = "Config missing [accounts] section"
        raise ConfigError(msg)

    entry = accounts.get(account_name)
    if entry is None:
        available = ", ".join(accounts.keys())
        msg = f"Account '{account_name}' not found in config. Available: {available}"
        raise ConfigError(msg)

    api_key = entry.get("api_key")
    if not api_key or not isinstance(api_key, str):
        msg = f"Account '{account_name}' missing required 'api_key' field"
        raise ConfigError(msg)

    server = entry.get("server")
    if not server or not isinstance(server, str):
        msg = f"Account '{account_name}' missing required 'server' field"
        raise ConfigError(msg)

    # Strip trailing slash from server URL
    server = server.rstrip("/")

    docs = []
    for i, doc in enumerate(entry.get("docs", [])):
        doc_id = doc.get("id")
        if not doc_id or not isinstance(doc_id, str):
            msg = f"Account '{account_name}' docs[{i}] missing required 'id' field"
            raise ConfigError(msg)
        doc_name = doc.get("name")
        if doc_name is not None and not isinstance(doc_name, str):
            msg = f"Account '{account_name}' docs[{i}] 'name' must be a string"
            raise ConfigError(msg)
        docs.append(DocRef(id=doc_id, name=doc_name))

    return AccountConfig(api_key=api_key, server=server, docs=docs)


def list_account_names(config: dict) -> list[str]:
    """Return the list of account names defined in the config."""
    accounts = config.get("accounts")
    if not isinstance(accounts, dict):
        return []
    return list(accounts.keys())


def get_backup_dir(config: dict) -> Path | None:
    """Get the global backup_dir from config, if set."""
    backup_dir = config.get("backup_dir")
    if backup_dir is not None:
        return Path(os.path.expanduser(backup_dir))
    return None


def get_subdirs(config: dict) -> list[str]:
    """Return the configured subdir hierarchy.

    Valid values: "account", "team", "workspace". Default: ["team"].
    An empty list means flat layout (no subdirectory).
    """
    raw = config.get("subdirs")
    if raw is None:
        return list(DEFAULT_SUBDIRS)
    if not isinstance(raw, list):
        msg = f"'subdirs' must be a list, got {type(raw).__name__}"
        raise ConfigError(msg)
    for item in raw:
        if item not in VALID_SUBDIRS:
            msg = f"Invalid subdirs value '{item}'. Allowed: {', '.join(VALID_SUBDIRS)}"
            raise ConfigError(msg)
    return list(raw)
