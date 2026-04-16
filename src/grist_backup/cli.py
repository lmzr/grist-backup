"""CLI entry point for grist-backup."""

import argparse
import logging
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from grist_backup import __version__
from grist_backup.api import (
    DocMetadata,
    DownloadError,
    download_document,
    fetch_doc_metadata,
)
from grist_backup.config import (
    AccountConfig,
    ConfigError,
    DocRef,
    find_config,
    get_account_config,
    get_backup_dir,
    get_subdirs,
    list_account_names,
    load_config,
)

logger = logging.getLogger("grist_backup")

_UNSAFE_CHARS = re.compile(r"[\x00-\x1f/\\:*?\"<>|]+")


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
    parser.add_argument(
        "-d",
        "--doc",
        help="Single document ID to download (requires -a, overrides config docs list)",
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
    return parser


def _default_filename(doc_name: str, *, compress: bool) -> str:
    now = datetime.now(UTC).strftime("%Y-%m-%d_%H%M%S")
    suffix = ".grist.xz" if compress else ".grist"
    return f"{_sanitize(doc_name)}_{now}{suffix}"


def _needs_api_metadata(doc: DocRef, subdirs: list[str]) -> bool:
    """True if we need to call the metadata endpoint for this doc."""
    if doc.name is None:
        return True
    return any(s in ("team", "workspace") for s in subdirs)


def _resolve_doc_context(
    doc: DocRef,
    account_name: str,
    account: AccountConfig,
    subdirs: list[str],
) -> tuple[str, list[str]]:
    """Resolve the final doc name and subdir path components.

    Fetches API metadata only when needed. Returns (doc_name, subdir_parts)
    where subdir_parts is already sanitized and filtered (missing metadata
    components are dropped silently).
    """
    metadata = (
        fetch_doc_metadata(account.server, account.api_key, doc.id)
        if _needs_api_metadata(doc, subdirs)
        else DocMetadata()
    )

    # Name priority: config override > API > doc_id (with warning)
    if doc.name:
        name = doc.name
    elif metadata.name:
        name = metadata.name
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
        elif component == "team" and metadata.team_name:
            parts.append(_sanitize(metadata.team_name))
        elif component == "workspace" and metadata.workspace_name:
            parts.append(_sanitize(metadata.workspace_name))
    return name, parts


def _resolve_output_path(
    doc_name: str,
    subdir_parts: list[str],
    output_arg: str | None,
    backup_dir: Path | None,
    *,
    compress: bool,
    force_directory: bool,
) -> Path:
    """Build the final output path for a single document.

    `output_arg` is treated as a directory when `force_directory` is True
    (multi-doc run) or when the path exists and is a directory. Otherwise
    it's used as-is (single-doc explicit filename).
    """
    filename = _default_filename(doc_name, compress=compress)

    if output_arg is not None:
        out = Path(output_arg)
        if out.is_dir() or force_directory:
            base = out
            for part in subdir_parts:
                base = base / part
            base.mkdir(parents=True, exist_ok=True)
            return base / filename
        # Single-doc explicit filename — ignore subdirs to honor user's choice
        return out

    base = backup_dir if backup_dir is not None else Path.cwd()
    for part in subdir_parts:
        base = base / part
    base.mkdir(parents=True, exist_ok=True)
    return base / filename


def _backup_account(
    account_name: str,
    account: AccountConfig,
    docs: list[DocRef],
    *,
    output_arg: str | None,
    backup_dir: Path | None,
    subdirs: list[str],
    compress: bool,
    no_history: bool,
    force_directory: bool,
) -> tuple[int, int]:
    """Download all given docs for one account. Returns (succeeded, failed)."""
    succeeded = 0
    failed = 0
    for doc in docs:
        doc_name, subdir_parts = _resolve_doc_context(
            doc, account_name, account, subdirs
        )
        output_path = _resolve_output_path(
            doc_name,
            subdir_parts,
            output_arg,
            backup_dir,
            compress=compress,
            force_directory=force_directory,
        )
        logger.info("[%s] Downloading '%s' (id: %s)...", account_name, doc_name, doc.id)
        try:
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
            logger.error(
                "[%s] Failed to download '%s': %s", account_name, doc_name, exc
            )
            failed += 1
    return succeeded, failed


def main() -> int:
    """Main entry point. Returns exit code."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    parser = _build_parser()
    args = parser.parse_args()

    if args.all_accounts and args.doc:
        parser.error("--doc cannot be used with --all")

    compress = not args.no_compress

    try:
        config_path = find_config(args.config)
        logger.info("Using config: %s", config_path)
        config = load_config(config_path)
        subdirs = get_subdirs(config)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    backup_dir = get_backup_dir(config)

    try:
        account_plan: list[tuple[str, AccountConfig, list[DocRef]]] = []
        if args.all_accounts:
            names = list_account_names(config)
            if not names:
                logger.error("No accounts defined in config")
                return 2
            for name in names:
                acc = get_account_config(config, name)
                if not acc.docs:
                    logger.warning("Account '%s' has no docs listed, skipping", name)
                    continue
                account_plan.append((name, acc, acc.docs))
        else:
            acc = get_account_config(config, args.account)
            if args.doc:
                docs = [DocRef(id=args.doc, name=None)]
            elif acc.docs:
                docs = acc.docs
            else:
                logger.error(
                    "No documents to download. Use --doc or add docs to account '%s'.",
                    args.account,
                )
                return 2
            account_plan.append((args.account, acc, docs))
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    if not account_plan:
        logger.error("Nothing to do (no accounts with docs)")
        return 2

    total_docs = sum(len(docs) for _, _, docs in account_plan)
    force_directory = total_docs > 1

    total_succeeded = 0
    total_failed = 0

    for name, acc, docs in account_plan:
        s, f = _backup_account(
            account_name=name,
            account=acc,
            docs=docs,
            output_arg=args.output,
            backup_dir=backup_dir,
            subdirs=subdirs,
            compress=compress,
            no_history=args.no_history,
            force_directory=force_directory,
        )
        total_succeeded += s
        total_failed += f

    if total_docs > 1:
        logger.info("Done: %d succeeded, %d failed", total_succeeded, total_failed)

    if total_failed == 0:
        return 0
    if total_succeeded > 0:
        return 1
    return 2
