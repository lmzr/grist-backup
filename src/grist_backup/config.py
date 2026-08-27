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
DEFAULT_TIMESTAMP_FORMAT = "%Y-%m-%d_%H%M%S"


@dataclass
class DocRef:
    """Reference to a single Grist document.

    `name` is an optional user override — when None, the document name is
    fetched from the Grist API (or falls back to the id).
    """

    id: str
    name: str | None = None


@dataclass
class DiscoverEntry:
    """One scoped entry for hierarchical auto-discovery.

    `workspaces is None` means "the whole team".
    `workspaces = [names...]` scopes to specific workspaces in that team.
    """

    team: str
    workspaces: list[str] | None = None


@dataclass
class AccountConfig:
    """Configuration for a named Grist account (API key + server + docs).

    `discover` controls auto-discovery via the Grist API:
        - False (default): use the explicit `docs` list
        - True: discover all docs accessible to the API key
        - list[DiscoverEntry]: discover docs scoped to the listed teams
          (and optionally to workspaces within those teams)
    """

    api_key: str
    server: str
    docs: list[DocRef] = field(default_factory=list)
    discover: bool | list[DiscoverEntry] = False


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
    except UnicodeDecodeError as exc:
        # tomllib decodes the bytes itself, and TOML is UTF-8 by definition;
        # a file in another encoding never reaches the TOML parser at all.
        msg = f"Config file {path} is not valid UTF-8: {exc}"
        raise ConfigError(msg) from exc
    except OSError as exc:
        msg = f"Cannot read config file {path}: {exc}"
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

    if not isinstance(entry, dict):
        msg = f"Account '{account_name}' must be a table, got {type(entry).__name__}"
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

    docs_raw = entry.get("docs")
    if docs_raw is None:
        docs_raw = []
    if not isinstance(docs_raw, list):
        msg = (
            f"Account '{account_name}' 'docs' must be a list of tables, "
            f"got {type(docs_raw).__name__}"
        )
        raise ConfigError(msg)

    docs = []
    for i, doc in enumerate(docs_raw):
        if not isinstance(doc, dict):
            msg = (
                f"Account '{account_name}' docs[{i}] must be a table, "
                f"got {type(doc).__name__}"
            )
            raise ConfigError(msg)
        doc_id = doc.get("id")
        if not doc_id or not isinstance(doc_id, str):
            msg = f"Account '{account_name}' docs[{i}] missing required 'id' field"
            raise ConfigError(msg)
        doc_name = doc.get("name")
        if doc_name is not None and not isinstance(doc_name, str):
            msg = f"Account '{account_name}' docs[{i}] 'name' must be a string"
            raise ConfigError(msg)
        docs.append(DocRef(id=doc_id, name=doc_name))

    discover = _parse_discover(entry.get("discover"), account_name)

    return AccountConfig(api_key=api_key, server=server, docs=docs, discover=discover)


def _parse_discover(raw: object, account_name: str) -> bool | list[DiscoverEntry]:
    """Validate and normalize the `discover` config value for an account.

    Accepted forms:
      - bool: True = everything, False = no discovery
      - list of tables: each {team, workspaces?} entry

    Deduplication: if the same team appears both as "whole team" (no
    workspaces) and as workspace-scoped, the whole-team entry wins and
    the scoped entries are dropped (logged at info level). Multiple
    workspace-scoped entries for the same team have their workspace
    lists merged.
    """
    if raw is None or raw is False:
        return False
    if raw is True:
        return True
    if not isinstance(raw, list):
        msg = (
            f"Account '{account_name}' 'discover' must be bool or list of "
            f"{{team, workspaces?}} entries, got {type(raw).__name__}"
        )
        raise ConfigError(msg)

    parsed: dict[str, list[str] | None] = {}
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            msg = (
                f"Account '{account_name}' discover[{i}] must be a table "
                "with 'team' (and optional 'workspaces'), got "
                f"{type(entry).__name__}"
            )
            raise ConfigError(msg)
        team = entry.get("team")
        if not isinstance(team, str) or not team:
            msg = (
                f"Account '{account_name}' discover[{i}] missing "
                "required 'team' field (non-empty string)"
            )
            raise ConfigError(msg)
        workspaces_raw = entry.get("workspaces")
        workspaces: list[str] | None
        if workspaces_raw is None:
            workspaces = None
        elif isinstance(workspaces_raw, list):
            for j, w in enumerate(workspaces_raw):
                if not isinstance(w, str) or not w:
                    msg = (
                        f"Account '{account_name}' discover[{i}].workspaces[{j}] "
                        "must be a non-empty string"
                    )
                    raise ConfigError(msg)
            workspaces = list(workspaces_raw)
        else:
            msg = (
                f"Account '{account_name}' discover[{i}].workspaces "
                "must be a list of strings"
            )
            raise ConfigError(msg)

        unexpected = set(entry.keys()) - {"team", "workspaces"}
        if unexpected:
            msg = (
                f"Account '{account_name}' discover[{i}] has unexpected "
                f"keys: {sorted(unexpected)}"
            )
            raise ConfigError(msg)

        if team in parsed:
            existing = parsed[team]
            if existing is None or workspaces is None:
                dropped = existing if workspaces is None else workspaces
                if dropped is not None:
                    logger.info(
                        "Account '%s' discover: team '%s' already covered as "
                        "whole team, dropping workspace-scoped entry",
                        account_name,
                        team,
                    )
                parsed[team] = None
            else:
                for w in workspaces:
                    if w not in existing:
                        existing.append(w)
        else:
            parsed[team] = workspaces

    return [DiscoverEntry(team=t, workspaces=w) for t, w in parsed.items()]


def list_account_names(config: dict) -> list[str]:
    """Return the list of account names defined in the config."""
    accounts = config.get("accounts")
    if not isinstance(accounts, dict):
        return []
    return list(accounts.keys())


def get_backup_dir(config: dict) -> Path | None:
    """Get the global backup_dir from config, if set."""
    backup_dir = config.get("backup_dir")
    if backup_dir is None:
        return None
    if not isinstance(backup_dir, str):
        msg = f"'backup_dir' must be a string, got {type(backup_dir).__name__}"
        raise ConfigError(msg)
    return Path(os.path.expanduser(backup_dir))


def get_timestamp_format(config: dict) -> str:
    """Return the configured timestamp format. Default: '%Y-%m-%d_%H%M%S'."""
    fmt = config.get("timestamp_format")
    if fmt is None:
        return DEFAULT_TIMESTAMP_FORMAT
    if not isinstance(fmt, str):
        msg = f"'timestamp_format' must be a string, got {type(fmt).__name__}"
        raise ConfigError(msg)
    return fmt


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
