"""CLI entry point for grist-backup."""

import argparse
import logging
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

from grist_backup import __version__
from grist_backup.api import (
    DiscoveryError,
    DocMetadata,
    DownloadError,
    download_document,
    fetch_account_docs,
    fetch_doc_metadata,
)
from grist_backup.config import (
    AccountConfig,
    ConfigError,
    DiscoverEntry,
    DocRef,
    find_config,
    get_account_config,
    get_backup_dir,
    get_subdirs,
    get_timestamp_format,
    list_account_names,
    load_config,
)

logger = logging.getLogger("grist_backup")

_UNSAFE_CHARS = re.compile(r"[\x00-\x1f/\\:*?\"<>|]+")

# HTTP statuses that mean a discovered document is not ours to download, mapped
# to the reason shown in the warning. Grist answers 403 for a document shared
# with less than full access, and 404 for one that vanished between the
# discovery listing and the download. Extending the policy is a line here.
UNREACHABLE_DOC_STATUSES: dict[int, str] = {
    403: "no permission to download",
    404: "document not found",
}


@dataclass
class AccountPlan:
    """One account's resolved work: which docs, and how they were obtained.

    `discovered` decides how a refused download is classified: a document the
    API handed us was never asked for by name, so losing it is a warning; one
    listed in the config was, so losing it is a failure.
    """

    name: str
    account: AccountConfig
    docs: list[tuple[DocRef, DocMetadata]]
    discovered: bool


def _sanitize(name: str) -> str:
    """Replace filesystem-unsafe characters with underscore."""
    cleaned = _UNSAFE_CHARS.sub("_", name).strip().strip(".")
    return cleaned or "_"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="grist-backup",
        description="Back up Grist documents as SQLite (.grist) files.",
    )
    parser.add_argument(
        "-V", "--version", action="version", version=f"%(prog)s {__version__}"
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "-a",
        "--account",
        help="Name of the account in config",
    )
    target.add_argument(
        "--all",
        action="store_true",
        dest="all_accounts",
        help="Back up all documents of all accounts in config",
    )
    target.add_argument(
        "--example-config",
        action="store_true",
        help="Print an example config file to stdout and exit",
    )
    parser.add_argument(
        "-d",
        "--doc",
        help=(
            "Document ID or config doc name to download"
            " (requires -a, overrides config docs list)"
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output file path or directory (overrides config backup_dir)",
    )
    parser.add_argument(
        "-c", "--config", help="Path to config file (overrides default search)"
    )
    parser.add_argument(
        "--no-history",
        action="store_true",
        help="Exclude document edit history from backup",
    )
    parser.add_argument(
        "--no-compress",
        action="store_true",
        help="Disable xz/lzma compression (default: compress)",
    )
    parser.add_argument(
        "--discover",
        action="store_true",
        help="Auto-discover all accessible docs via the API (overrides config)",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Show what would be backed up, without writing anything",
    )
    return parser


def _default_filename(doc_name: str, *, compress: bool, timestamp_format: str) -> str:
    now = datetime.now(UTC).strftime(timestamp_format)
    suffix = ".grist.xz" if compress else ".grist"
    return f"{_sanitize(doc_name)}_{now}{suffix}"


def _as_name(value: object) -> str | None:
    """A metadata field fit for a filename, or None.

    The API is free to answer with a list where a name is expected. Such a
    value is treated as missing -- the fallbacks below already know what to
    do with that -- rather than reaching `_sanitize` and raising TypeError.
    """
    return value if isinstance(value, str) and value else None


def _resolve_doc_context(
    doc: DocRef,
    account_name: str,
    account: AccountConfig,
    subdirs: list[str],
    hint: DocMetadata,
) -> tuple[str, list[str]]:
    """Resolve the final doc name and subdir path components.

    Uses `hint` first (populated from discovery when available). Falls back
    to a per-doc metadata fetch only when required fields (name, or team /
    workspace when present in subdirs) are missing from both the config
    override and the hint.

    Returns (doc_name, subdir_parts) with already sanitized parts (missing
    metadata components are dropped silently).
    """
    hint_name = _as_name(hint.name)
    hint_team = _as_name(hint.team_name)
    hint_ws = _as_name(hint.workspace_name)

    need_name = doc.name is None and not hint_name
    need_team = "team" in subdirs and not hint_team
    need_workspace = "workspace" in subdirs and not hint_ws

    if need_name or need_team or need_workspace:
        fetched = fetch_doc_metadata(account.server, account.api_key, doc.id)
        name_src = hint_name or _as_name(fetched.name)
        team_src = hint_team or _as_name(fetched.team_name)
        ws_src = hint_ws or _as_name(fetched.workspace_name)
    else:
        name_src = hint_name
        team_src = hint_team
        ws_src = hint_ws

    if doc.name:
        name = doc.name
    elif name_src:
        name = name_src
    else:
        logger.warning(
            "No name available for doc %s (API metadata unavailable), using id as name",
            doc.id,
        )
        name = doc.id

    parts: list[str] = []
    for component in subdirs:
        if component == "account":
            parts.append(_sanitize(account_name))
        elif component == "team" and team_src:
            parts.append(_sanitize(team_src))
        elif component == "workspace" and ws_src:
            parts.append(_sanitize(ws_src))
    return name, parts


def _make_dirs(base: Path) -> None:
    """Create a destination directory, or fail the way a download does.

    `download_document` raises DownloadError for this exact failure, but it
    never gets the chance: the tree is built here first. Raising the same
    error keeps one unwritable destination to a single failed document
    instead of a traceback that aborts the whole run.
    """
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        msg = f"Cannot write to {base}: {exc}"
        raise DownloadError(msg) from exc


def _resolve_output_path(
    doc_name: str,
    subdir_parts: list[str],
    output_arg: str | None,
    backup_dir: Path | None,
    *,
    compress: bool,
    force_directory: bool,
    timestamp_format: str,
    create_dirs: bool = True,
) -> Path:
    """Build the final output path for a single document.

    `output_arg` is treated as a directory when `force_directory` is True
    (multi-doc run) or when the path exists and is a directory. Otherwise
    it's used as-is (single-doc explicit filename).

    When `create_dirs` is False, the target directories are not created;
    the path is computed exactly as it would be otherwise (dry run).
    """
    filename = _default_filename(
        doc_name, compress=compress, timestamp_format=timestamp_format
    )

    if output_arg is not None:
        out = Path(output_arg)
        if out.is_dir() or force_directory:
            base = out
            for part in subdir_parts:
                base = base / part
            if create_dirs:
                _make_dirs(base)
            return base / filename
        # Single-doc explicit filename — ignore subdirs to honor user's choice
        return out

    base = backup_dir if backup_dir is not None else Path.cwd()
    for part in subdir_parts:
        base = base / part
    if create_dirs:
        _make_dirs(base)
    return base / filename


def _describe_scope(scope: list[DiscoverEntry] | None) -> str:
    """Human-readable description of a discovery scope for logs."""
    if scope is None:
        return "all accessible teams"
    parts = []
    for entry in scope:
        if entry.workspaces is None:
            parts.append(f"team '{entry.team}' (all workspaces)")
        else:
            parts.append(f"team '{entry.team}' workspaces {entry.workspaces}")
    return "; ".join(parts)


def _print_dry_run_header() -> None:
    """Print the dry-run banner on stdout."""
    print("DRY RUN - no files will be written")
    print()


def _print_plan_entry(
    account_name: str, doc_name: str, doc_id: str, output_path: Path
) -> None:
    """Print one planned backup on stdout.

    Flags an existing target: a real run would overwrite it silently.
    """
    overwrite = "  [overwrites existing file]" if output_path.exists() else ""
    print(f"[{account_name}] {doc_name} ({doc_id})")
    print(f"  -> {output_path}{overwrite}")
    print()


def _print_dry_run_summary(planned: int, skipped_accounts: int) -> None:
    """Print the dry-run recap on stdout."""
    skipped = (
        f", {skipped_accounts} account(s) skipped on discovery"
        if skipped_accounts
        else ""
    )
    print(f"{planned} document(s) would be backed up{skipped}.")


def _resolve_account_docs(
    account_name: str,
    account: AccountConfig,
    *,
    cli_discover: bool,
) -> tuple[list[tuple[DocRef, DocMetadata]], bool]:
    """Return the effective docs list for an account, each paired with a
    metadata hint (empty for explicit docs, populated for discovered), and
    whether that list came from discovery.

    Applies the priority: CLI --discover > config discover > explicit docs.
    Raises DiscoveryError if the discovery API call fails.
    """
    if cli_discover:
        use_discover = True
        scope: list[DiscoverEntry] | None = None
    elif account.discover is True:
        use_discover = True
        scope = None
    elif isinstance(account.discover, list):
        use_discover = True
        scope = account.discover
    else:
        use_discover = False
        scope = None

    if not use_discover:
        return [(doc, DocMetadata()) for doc in account.docs], False

    if account.docs:
        logger.warning(
            "Account '%s': discover is enabled, ignoring %d explicit doc(s)",
            account_name,
            len(account.docs),
        )

    logger.info(
        "[%s] Discovering docs from %s...",
        account_name,
        _describe_scope(scope),
    )
    discovered = fetch_account_docs(account.server, account.api_key, scope)
    if not discovered:
        if scope is not None:
            logger.warning(
                "[%s] No docs found in scope: %s",
                account_name,
                _describe_scope(scope),
            )
        else:
            logger.warning("[%s] No docs found for this account", account_name)
    else:
        logger.info("[%s] Discovered %d doc(s)", account_name, len(discovered))
    return discovered, True


def _backup_account(
    account_name: str,
    account: AccountConfig,
    docs: list[tuple[DocRef, DocMetadata]],
    *,
    output_arg: str | None,
    backup_dir: Path | None,
    subdirs: list[str],
    compress: bool,
    no_history: bool,
    force_directory: bool,
    timestamp_format: str,
    discovered: bool = False,
    dry_run: bool = False,
) -> tuple[int, int, int]:
    """Download all given docs for one account.

    Returns (succeeded, failed, skipped). A skipped document is one discovery
    listed but the server refuses to hand over; see UNREACHABLE_DOC_STATUSES.

    In dry-run mode nothing is written: each planned backup is printed on
    stdout and counted as succeeded.
    """
    succeeded = 0
    failed = 0
    skipped = 0
    for doc, hint in docs:
        doc_name, subdir_parts = _resolve_doc_context(
            doc, account_name, account, subdirs, hint
        )
        try:
            output_path = _resolve_output_path(
                doc_name,
                subdir_parts,
                output_arg,
                backup_dir,
                compress=compress,
                force_directory=force_directory,
                timestamp_format=timestamp_format,
                create_dirs=not dry_run,
            )
            if dry_run:
                _print_plan_entry(account_name, doc_name, doc.id, output_path)
                succeeded += 1
                continue
            logger.info(
                "[%s] Downloading '%s' (id: %s)...", account_name, doc_name, doc.id
            )
            download_document(
                server=account.server,
                api_key=account.api_key,
                doc_id=doc.id,
                output_path=output_path,
                no_history=no_history,
                compress=compress,
            )
            succeeded += 1
        except DownloadError as exc:
            reason = UNREACHABLE_DOC_STATUSES.get(exc.status) if discovered else None
            if reason is None:
                logger.error(
                    "[%s] Failed to download '%s': %s", account_name, doc_name, exc
                )
                failed += 1
            else:
                # Discovery hands us every document the API lists, including
                # ones shared without the right to download them. Not having
                # those is expected, so it must not fail an otherwise complete
                # run -- unlike a document the config asked for by name.
                logger.warning(
                    "[%s] Skipping '%s' (id: %s): %s (HTTP %d)",
                    account_name,
                    doc_name,
                    doc.id,
                    reason,
                    exc.status,
                )
                skipped += 1
    return succeeded, failed, skipped


def main() -> int:
    """Main entry point. Returns exit code."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    parser = _build_parser()
    args = parser.parse_args()

    if args.example_config:
        print(files("grist_backup").joinpath("example_config.toml").read_text(), end="")
        return 0

    if args.all_accounts and args.doc:
        parser.error("--doc cannot be used with --all")

    compress = not args.no_compress

    try:
        config_path = find_config(args.config)
        logger.info("Using config: %s", config_path)
        config = load_config(config_path)
        subdirs = get_subdirs(config)
        timestamp_format = get_timestamp_format(config)
        backup_dir = get_backup_dir(config)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    try:
        account_plan: list[AccountPlan] = []
        discovery_failures: list[str] = []
        if args.all_accounts:
            names = list_account_names(config)
            if not names:
                logger.error("No accounts defined in config")
                return 2
            for name in names:
                acc = get_account_config(config, name)
                try:
                    docs, discovered = _resolve_account_docs(
                        name, acc, cli_discover=args.discover
                    )
                except DiscoveryError as exc:
                    logger.error(
                        "[%s] Discovery failed: %s (skipping account)", name, exc
                    )
                    discovery_failures.append(name)
                    continue
                if not docs:
                    logger.warning(
                        "Account '%s' has no docs to back up, skipping", name
                    )
                    continue
                account_plan.append(AccountPlan(name, acc, docs, discovered))
        else:
            acc = get_account_config(config, args.account)
            if args.doc:
                match = next((d for d in acc.docs if d.name == args.doc), None)
                if match:
                    docs = [(match, DocMetadata())]
                else:
                    docs = [(DocRef(id=args.doc, name=None), DocMetadata())]
                discovered = False
            else:
                try:
                    docs, discovered = _resolve_account_docs(
                        args.account, acc, cli_discover=args.discover
                    )
                except DiscoveryError as exc:
                    logger.error("[%s] Discovery failed: %s", args.account, exc)
                    return 2
                if not docs:
                    logger.error(
                        "No documents to download for account '%s'. "
                        "Use --doc, add explicit docs, or enable discover.",
                        args.account,
                    )
                    return 2
            account_plan.append(AccountPlan(args.account, acc, docs, discovered))
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    if not account_plan:
        if discovery_failures:
            logger.error(
                "Discovery failed for all accounts: %s",
                ", ".join(discovery_failures),
            )
            return 2
        logger.error("Nothing to do (no accounts with docs)")
        return 2

    total_docs = sum(len(plan.docs) for plan in account_plan)
    force_directory = total_docs > 1

    if args.dry_run:
        _print_dry_run_header()

    total_succeeded = 0
    total_failed = 0
    total_skipped = 0

    for plan in account_plan:
        s, f, k = _backup_account(
            account_name=plan.name,
            account=plan.account,
            docs=plan.docs,
            output_arg=args.output,
            backup_dir=backup_dir,
            subdirs=subdirs,
            compress=compress,
            no_history=args.no_history,
            force_directory=force_directory,
            timestamp_format=timestamp_format,
            discovered=plan.discovered,
            dry_run=args.dry_run,
        )
        total_succeeded += s
        total_failed += f
        total_skipped += k

    if args.dry_run:
        _print_dry_run_summary(total_succeeded, len(discovery_failures))
    elif total_docs > 1 or discovery_failures:
        logger.info(
            "Done: %d succeeded, %d failed%s%s",
            total_succeeded,
            total_failed,
            f", {total_skipped} skipped (no access)" if total_skipped else "",
            (
                f", {len(discovery_failures)} account(s) skipped on discovery"
                if discovery_failures
                else ""
            ),
        )

    if total_failed == 0 and not discovery_failures:
        return 0
    if total_succeeded > 0:
        return 1
    return 2
